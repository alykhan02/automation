#!/usr/bin/env python3
"""Admin helper for a self-hosted Actual Budget, via actual-http-api.

Standard library only (no pip installs). Talks to the local actual-http-api;
nothing is sent anywhere else.

    python3 actual_admin.py accounts
    python3 actual_admin.py payees --uncategorized --top 40
    python3 actual_admin.py report --period week
    python3 actual_admin.py apply-rules rules.json --dry-run
    python3 actual_admin.py categorize-existing rules.json --dry-run

Config (environment variables override the --env-file values):
    ACTUAL_API_URL       default http://127.0.0.1:5007
    ACTUAL_HTTP_API_KEY  the actual-http-api API_KEY (never printed)
    BUDGET_SYNC_ID       the budget's sync id
    BUDGET_ENCRYPTION_PASSWORD  only if the budget is end-to-end encrypted
Amounts in Actual are integer cents; negative = outflow.
"""

import argparse
import csv
import datetime as dt
import json
import os
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

DEFAULT_URL = "http://127.0.0.1:5007"
DEFAULT_SYNC_ID = "4b9046b1-7fbc-4624-bf17-87b7a524a6b4"  # "My Finances"
DEFAULT_ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "trial", ".env.tailnet")
DEFAULT_EXCLUDED_GROUPS = ["Transfers"]
RULE_FIELDS = ("imported_payee", "payee_name")


class ApiError(Exception):
    pass


class ConfigError(Exception):
    pass


# --------------------------------------------------------------------------- config

def read_env_file(path):
    values = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            key, _, val = line.partition("=")
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
                val = val[1:-1]
            values[key.strip()] = val
    return values


def load_config(args):
    file_vals = {}
    path = args.env_file or DEFAULT_ENV_FILE
    if os.path.isfile(path):
        try:
            file_vals = read_env_file(path)
        except OSError as e:
            raise ConfigError(f"cannot read env file {path}: {e}")
    elif args.env_file:
        raise ConfigError(f"env file not found: {path}")

    def get(name, default=None):
        return os.environ.get(name) or file_vals.get(name) or default

    url = (args.url or get("ACTUAL_API_URL", DEFAULT_URL)).rstrip("/")
    key = get("ACTUAL_HTTP_API_KEY")
    sync_id = args.sync_id or get("BUDGET_SYNC_ID", DEFAULT_SYNC_ID)
    if not key:
        raise ConfigError("ACTUAL_HTTP_API_KEY is not set (environment or --env-file)")
    return url, key, sync_id, get("BUDGET_ENCRYPTION_PASSWORD")


# --------------------------------------------------------------------------- API client

class Client:
    def __init__(self, base_url, api_key, sync_id, encryption_password=None, timeout=120):
        self.base = f"{base_url}/v1/budgets/{urllib.parse.quote(sync_id)}"
        self.headers = {"x-api-key": api_key, "Accept": "application/json"}
        if encryption_password:
            self.headers["budget-encryption-password"] = encryption_password
        self.timeout = timeout

    def call(self, method, path, body=None, query=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = None
        headers = dict(self.headers)
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(msg).get("error", msg)
            except ValueError:
                pass
            raise ApiError(f"{method} {path} failed: HTTP {e.code}: {msg}")
        except urllib.error.URLError as e:
            raise ApiError(f"cannot reach actual-http-api at {self.base.split('/v1/')[0]}: {e.reason}")
        payload = json.loads(raw) if raw else {}
        return payload.get("data", payload)

    def accounts(self, balances=False):
        return self.call("GET", "/accounts", query={"include_balances": "true" if balances else None})

    def category_groups(self):
        return self.call("GET", "/categorygroups")

    def payees(self):
        return self.call("GET", "/payees")

    def rules(self):
        return self.call("GET", "/rules")

    def transactions(self, account_id, since, until):
        return self.call("GET", f"/accounts/{account_id}/transactions",
                         query={"since_date": since, "until_date": until})


# --------------------------------------------------------------------------- budget model

class Budget:
    """Accounts, categories and payees, with lookups by id and name."""

    def __init__(self, client):
        self.client = client
        self.accounts = client.accounts()
        self.acct = {a["id"]: a for a in self.accounts}
        self.groups = client.category_groups()
        self.cat = {}
        for g in self.groups:
            for c in g.get("categories") or []:
                self.cat[c["id"]] = {**c, "group_name": g["name"], "is_income": bool(g.get("is_income") or c.get("is_income"))}
        self.payees = client.payees()
        self.payee = {p["id"]: p for p in self.payees}

    def account_by_name(self, name):
        hits = [a for a in self.accounts if a["name"].lower() == name.lower()]
        return hits[0] if hits else None

    def transfer_payee_for(self, account_id):
        for p in self.payees:
            if p.get("transfer_acct") == account_id:
                return p
        return None

    def payee_by_name(self, name):
        for p in self.payees:
            if not p.get("transfer_acct") and p["name"].lower() == name.lower():
                return p
        return None

    def find_category(self, ref):
        """ref is 'Group: Category' or a category name that is unique."""
        group = None
        name = ref
        if ":" in ref:
            group, name = [s.strip() for s in ref.split(":", 1)]
        hits = [c for c in self.cat.values() if c["name"].lower() == name.lower()
                and (group is None or c["group_name"].lower() == group.lower())]
        if len(hits) > 1:
            raise ConfigError(f"category '{ref}' is ambiguous; write it as 'Group: Category'")
        return hits[0] if hits else None

    def iter_transactions(self, since, until):
        """Flattened transactions (split parents replaced by their children)."""
        out = []
        for a in self.accounts:
            for t in self.client.transactions(a["id"], since, until) or []:
                subs = t.get("subtransactions") or []
                for x in (subs if subs else [t]):
                    if x.get("tombstone"):
                        continue
                    out.append(self._norm(x, t))
        out.sort(key=lambda t: (t["date"], t["account_name"], t["amount"]))
        return out

    def _norm(self, t, parent):
        a = self.acct.get(t.get("account") or parent.get("account"), {})
        c = self.cat.get(t.get("category")) if t.get("category") else None
        p = self.payee.get(t.get("payee") or parent.get("payee")) or {}
        return {
            "id": t["id"],
            "date": t.get("date") or parent.get("date"),
            "account": a.get("id"),
            "account_name": a.get("name", "?"),
            "offbudget": bool(a.get("offbudget")),
            "amount": int(t.get("amount") or 0),
            "payee_id": p.get("id"),
            "payee_name": p.get("name") or "",
            "imported_payee": t.get("imported_payee") or parent.get("imported_payee") or "",
            "notes": t.get("notes"),
            "category": c["id"] if c else None,
            "category_name": c["name"] if c else None,
            "group_name": c["group_name"] if c else None,
            "is_income": bool(c and c["is_income"]),
            "transfer": bool(t.get("transfer_id")),
            "starting_balance": bool(t.get("starting_balance_flag")),
        }


def classify(t, excluded_groups=(), include_offbudget=False):
    if t["transfer"]:
        return "transfer"
    if t["starting_balance"]:
        return "starting"
    if t["offbudget"] and not include_offbudget:
        return "offbudget"
    if t["group_name"] and t["group_name"].lower() in {g.lower() for g in excluded_groups}:
        return "excluded"
    if t["is_income"] or (t["category"] is None and t["amount"] > 0):
        return "income"
    return "spending"


def is_uncategorized(t):
    return t["category"] is None and not t["transfer"] and not t["offbudget"] and not t["starting_balance"]


# --------------------------------------------------------------------------- formatting

def money(cents):
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) / 100:,.2f}"


def table(headers, rows, aligns=None):
    rows = [[("" if v is None else str(v)) for v in r] for r in rows]
    widths = [len(h) for h in headers]
    for r in rows:
        for i, v in enumerate(r):
            widths[i] = max(widths[i], len(v))
    aligns = aligns or ["<"] * len(headers)

    def fmt(r):
        return "  ".join(f"{v:{aligns[i]}{widths[i]}}" for i, v in enumerate(r)).rstrip()

    lines = [fmt(headers), "  ".join("-" * w for w in widths)]
    lines += [fmt(r) for r in rows]
    return "\n".join(lines)


def trunc(s, n):
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "~"


def parse_date(s):
    try:
        return dt.date.fromisoformat(s)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"bad date '{s}', use YYYY-MM-DD")


def emit_json(obj):
    print(json.dumps(obj, indent=2, default=str))


# --------------------------------------------------------------------------- rules file

def load_rules_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            spec = json.load(fh)
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read rules file {path}: {e}")
    spec.setdefault("categories", {})
    spec.setdefault("rules", [])
    for i, r in enumerate(spec["rules"]):
        r["_index"] = i
        has_match = bool(r.get("match"))
        has_notes = "notes_is" in r or "notes_contains" in r
        if has_match == has_notes:
            raise ConfigError(f"rule #{i + 1}: needs exactly one of 'match' or 'notes_is'/'notes_contains'")
        if has_match:
            if isinstance(r["match"], str):
                r["match"] = [r["match"]]
            r.setdefault("field", "imported_payee")
            if r["field"] not in RULE_FIELDS:
                raise ConfigError(f"rule #{i + 1}: field must be one of {RULE_FIELDS}")
            if not (r.get("category") or r.get("payee") or r.get("transfer_from_account") or "set_notes" in r):
                raise ConfigError(f"rule #{i + 1}: no action (category / payee / transfer_from_account / set_notes)")
            if r.get("amount") not in (None, "outflow", "inflow"):
                raise ConfigError(f"rule #{i + 1}: amount must be 'outflow' or 'inflow'")
        else:
            r.setdefault("set_notes", "")
    return spec


def rule_label(r):
    if r.get("match"):
        return " | ".join(r["match"])
    return f"notes {'is' if 'notes_is' in r else 'contains'} '{r.get('notes_is', r.get('notes_contains'))}'"


def local_match(r, t):
    """Mirror of the Actual rule conditions, evaluated client-side."""
    if r.get("match"):
        hay = (t["imported_payee"] if r["field"] == "imported_payee" else t["payee_name"]) or ""
        if r["field"] == "imported_payee" and not hay:
            hay = t["payee_name"]  # manual entries have no imported payee
        hay = hay.lower()
        if not any(m.lower() in hay for m in r["match"]):
            return False
        if r.get("amount") == "outflow" and t["amount"] >= 0:
            return False
        if r.get("amount") == "inflow" and t["amount"] <= 0:
            return False
        if r.get("account") and t["account_name"].lower() != r["account"].lower():
            return False
        return True
    notes = (t["notes"] or "").lower()
    if "notes_is" in r:
        return notes == r["notes_is"].lower() and notes != ""
    return r["notes_contains"].lower() in notes


class Resolver:
    """Turns rule specs into concrete ids, creating what is missing unless dry-run."""

    def __init__(self, budget, dry_run, log):
        self.b = budget
        self.dry = dry_run
        self.log = log
        self.new_payees = {}

    def category(self, ref):
        c = self.b.find_category(ref)
        if c:
            return c["id"]
        if self.dry:
            return f"<new category {ref}>"
        raise ConfigError(f"category '{ref}' does not exist (list it under 'categories' and run apply-rules)")

    def payee(self, name):
        p = self.b.payee_by_name(name)
        if p:
            return p["id"]
        if name.lower() in self.new_payees:
            return self.new_payees[name.lower()]
        if self.dry:
            pid = f"<new payee {name}>"
            self.log("create", "payee", name)
        else:
            pid = self.b.client.call("POST", "/payees", {"payee": {"name": name}})
            self.b.payees.append({"id": pid, "name": name, "transfer_acct": None})
            self.log("created", "payee", name)
        self.new_payees[name.lower()] = pid
        return pid

    def transfer(self, r):
        """(payee_id, None) for a real transfer, or (None, category_id) as fallback."""
        acct = self.b.account_by_name(r["transfer_from_account"])
        tp = self.b.transfer_payee_for(acct["id"]) if acct else None
        if tp:
            return tp["id"], None
        fb = r.get("fallback_category")
        if not fb:
            raise ConfigError(f"rule '{rule_label(r)}': account '{r['transfer_from_account']}' not found and no fallback_category")
        self.log("warn", "transfer", f"account '{r['transfer_from_account']}' not in budget; using category '{fb}' instead")
        return None, self.category(fb)

    def changes(self, r, rename=True):
        """Field changes for a transaction matched by rule r: dict field -> value."""
        out = {}
        if r.get("transfer_from_account"):
            pid, cid = self.transfer(r)
            if pid:
                out["payee"] = pid
            else:
                out["category"] = cid
        if r.get("category") and "payee" not in out:
            out["category"] = self.category(r["category"])
        if r.get("payee") and rename and "payee" not in out:
            out["payee"] = self.payee(r["payee"])
        if "set_notes" in r:
            out["notes"] = r["set_notes"]
        return out

    def actual_rules(self, r):
        """Actual rule payloads for spec r (one, or one per match when extra conditions apply)."""
        actions = [{"op": "set", "field": f, "value": v} for f, v in self.changes(r).items()]
        if not r.get("match"):
            op = "is" if "notes_is" in r else "contains"
            val = r.get("notes_is", r.get("notes_contains"))
            return [{"stage": None, "conditionsOp": "and",
                     "conditions": [{"field": "notes", "op": op, "value": val}], "actions": actions}]
        extra = []
        if r.get("amount") == "outflow":
            extra.append({"field": "amount", "op": "lt", "value": 0})
        elif r.get("amount") == "inflow":
            extra.append({"field": "amount", "op": "gt", "value": 0})
        if r.get("account"):
            a = self.b.account_by_name(r["account"])
            if not a:
                raise ConfigError(f"rule '{rule_label(r)}': account '{r['account']}' not found")
            extra.append({"field": "account", "op": "is", "value": a["id"]})
        conds = [{"field": r["field"], "op": "contains", "value": m} for m in r["match"]]
        if not extra:
            return [{"stage": None, "conditionsOp": "or" if len(conds) > 1 else "and",
                     "conditions": conds, "actions": actions}]
        return [{"stage": None, "conditionsOp": "and", "conditions": [c] + extra, "actions": actions}
                for c in conds]


def _norm_val(v):
    if isinstance(v, str):
        return v.strip().lower()
    return json.dumps(v, sort_keys=True)


def cond_key(rule):
    conds = rule.get("conditions") or []
    op = rule.get("conditionsOp") or "and"
    if len(conds) <= 1:
        op = "and"
    return (op, tuple(sorted((c.get("field"), c.get("op"), _norm_val(c.get("value"))) for c in conds)))


def action_key(rule):
    return tuple(sorted((a.get("field") or "", a.get("op"), _norm_val(a.get("value"))) for a in rule.get("actions") or []))


# --------------------------------------------------------------------------- commands

def cmd_accounts(client, args):
    accts = client.accounts(balances=True)
    if args.json:
        return emit_json(accts)
    rows = []
    for a in sorted(accts, key=lambda a: (a["closed"], a["offbudget"], a["name"].lower())):
        bal = a.get("workingBalance")
        rows.append([a["name"], "off-budget" if a["offbudget"] else "on-budget", "closed" if a["closed"] else "",
                     money(bal) if bal is not None else "", a["id"]])
    print(table(["Account", "Type", "Closed", "Balance", "Id"], rows, ["<", "<", "<", ">", "<"]))
    total = sum(a.get("workingBalance") or 0 for a in accts if not a["offbudget"] and not a["closed"])
    print(f"\nOn-budget open balance: {money(total)}")


def cmd_payees(client, args):
    until = args.until or dt.date.today()
    since = args.since or (until - dt.timedelta(days=365))
    b = Budget(client)
    spec = load_rules_file(args.rules) if args.rules else None
    stats = {}
    for t in b.iter_transactions(since.isoformat(), until.isoformat()):
        kind = classify(t)
        if kind in ("transfer", "offbudget", "starting"):
            continue
        key = t["payee_id"] or ("raw:" + t["imported_payee"].lower())
        s = stats.setdefault(key, {"payee": t["payee_name"] or t["imported_payee"] or "(no payee)", "count": 0,
                                   "spend": 0, "inflow": 0, "uncategorized": 0, "uncategorized_spend": 0,
                                   "raw": defaultdict(int), "categories": defaultdict(int), "rule": None})
        s["count"] += 1
        if t["amount"] < 0:
            s["spend"] += -t["amount"]
        else:
            s["inflow"] += t["amount"]
        if is_uncategorized(t):
            s["uncategorized"] += 1
            s["uncategorized_spend"] += max(0, -t["amount"])
        else:
            s["categories"][t["category_name"] or ""] += 1
        if t["imported_payee"]:
            s["raw"][t["imported_payee"]] += 1
        if spec and s["rule"] is None:
            for r in spec["rules"]:
                if r.get("match") and local_match(r, t):
                    s["rule"] = r.get("category") or (f"transfer from {r['transfer_from_account']}"
                                                      if r.get("transfer_from_account") else r.get("payee"))
                    break
    items = list(stats.values())
    if args.uncategorized:
        items = [s for s in items if s["uncategorized"]]
    items.sort(key=lambda s: (-(s["uncategorized_spend"] if args.uncategorized else s["spend"]), -s["count"], s["payee"].lower()))
    total_n = len(items)
    items = items[: args.top] if args.top else items
    for s in items:
        s["raw_variants"] = sorted(s.pop("raw").items(), key=lambda kv: -kv[1])
        s["categories"] = dict(s["categories"])
    if args.json:
        return emit_json({"since": since, "until": until, "payees": items})
    headers = ["Payee", "Txns", "Spend", "Inflow", "Uncat", "Uncat spend", "Raw imported payee (variants)"]
    if spec:
        headers.append("Rule match")
    rows = []
    for s in items:
        raw = s["raw_variants"][0][0] if s["raw_variants"] else ""
        if len(s["raw_variants"]) > 1:
            raw += f"  (+{len(s['raw_variants']) - 1} more)"
        row = [trunc(s["payee"], 34), s["count"], money(s["spend"]), money(s["inflow"]),
               f"{s['uncategorized']}/{s['count']}", money(s["uncategorized_spend"]), trunc(raw, 48)]
        if spec:
            row.append(s["rule"] or "-")
        rows.append(row)
    print(f"Payees {since} .. {until}  (transfers and off-budget accounts excluded)")
    print(table(headers, rows, ["<", ">", ">", ">", ">", ">", "<", "<"]))
    shown = f"top {len(items)} of {total_n}" if len(items) < total_n else f"{total_n}"
    print(f"\n{shown} payees; {sum(s['uncategorized'] for s in stats.values())} uncategorized transactions, "
          f"{money(sum(s['uncategorized_spend'] for s in stats.values()))} uncategorized spend")


# ---- report

def period_start(d, period):
    if period == "day":
        return d
    if period == "week":
        return d - dt.timedelta(days=d.weekday())
    return d.replace(day=1)


def next_period(d, period):
    if period == "day":
        return d + dt.timedelta(days=1)
    if period == "week":
        return d + dt.timedelta(days=7)
    return (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)


def period_label(d, period):
    if period == "month":
        return d.strftime("%Y-%m")
    if period == "week":
        return "wk " + d.isoformat()
    return d.isoformat()


def default_since(until, period):
    if period == "day":
        return until - dt.timedelta(days=13)
    if period == "week":
        return period_start(until, "week") - dt.timedelta(weeks=7)
    d = period_start(until, "month")
    for _ in range(5):
        d = period_start(d - dt.timedelta(days=1), "month")
    return d


def find_recurring(txns, until):
    """Same payee, similar amount (within 15%), roughly monthly (25-35 days apart)."""
    by_payee = defaultdict(list)
    for t in txns:
        if t["_kind"] == "spending" and t["amount"] < 0:
            by_payee[t["payee_name"] or t["imported_payee"]].append(t)
    found = []
    for payee, ts in by_payee.items():
        ts.sort(key=lambda t: t["date"])
        best = []
        for i, start in enumerate(ts):
            chain = [start]
            for t in ts[i + 1:]:
                gap = (dt.date.fromisoformat(t["date"]) - dt.date.fromisoformat(chain[-1]["date"])).days
                ref = abs(start["amount"])
                if 25 <= gap <= 35 and abs(abs(t["amount"]) - ref) <= max(100, 0.15 * ref):
                    chain.append(t)
            if len(chain) > len(best):
                best = chain
        amounts = [-t["amount"] for t in best]
        if len(best) >= 3 or (len(best) == 2 and amounts[0] == amounts[1]):
            last = dt.date.fromisoformat(best[-1]["date"])
            if (until - last).days > 45:
                continue  # stopped
            gaps = [(dt.date.fromisoformat(b["date"]) - dt.date.fromisoformat(a["date"])).days
                    for a, b in zip(best, best[1:])]
            typical = int(statistics.median(amounts))
            found.append({"payee": payee, "typical_cents": typical, "occurrences": len(best),
                          "last_date": last.isoformat(),
                          "next_expected": (last + dt.timedelta(days=int(statistics.median(gaps)))).isoformat(),
                          "category": best[-1]["category_name"], "yearly_cents": typical * 12})
    found.sort(key=lambda r: -r["typical_cents"])
    return found


def pct_change(cur, prev):
    if prev == 0:
        return None if cur == 0 else "new"
    return round((cur - prev) * 100.0 / prev, 1)


def cmd_report(client, args):
    period = args.period
    until = args.until or dt.date.today()
    since = args.since or default_since(until, period)
    if since > until:
        raise ConfigError("--since is after --until")
    excluded = [] if [g.lower() for g in args.exclude_group] == ["none"] else (args.exclude_group or DEFAULT_EXCLUDED_GROUPS)
    b = Budget(client)
    fetch_since = min(since, until - dt.timedelta(days=365))
    all_txns = b.iter_transactions(fetch_since.isoformat(), until.isoformat())
    for t in all_txns:
        t["_kind"] = classify(t, excluded, args.include_offbudget)
    txns = [t for t in all_txns if since.isoformat() <= t["date"] <= until.isoformat()]

    # period skeleton
    periods = []
    p = period_start(since, period)
    while p <= until:
        periods.append(p)
        p = next_period(p, period)
    pkey = lambda t: period_start(dt.date.fromisoformat(t["date"]), period)

    def bykey(t):
        if args.by == "account":
            return t["account_name"]
        if args.by == "payee":
            return t["payee_name"] or t["imported_payee"] or "(no payee)"
        return f"{t['group_name']}: {t['category_name']}" if t["category"] else "(uncategorized)"

    summary = {p: {"spending": 0, "income": 0, "count": 0} for p in periods}
    breakdown = defaultdict(lambda: defaultdict(int))
    cat_by_period = defaultdict(lambda: defaultdict(int))
    income_by = defaultdict(lambda: defaultdict(int))
    skipped = defaultdict(int)
    for t in txns:
        k = t["_kind"]
        if k not in ("spending", "income"):
            skipped[k] += 1
            continue
        s = summary[pkey(t)]
        s["count"] += 1
        if k == "income":
            s["income"] += t["amount"]
            income_by[bykey(t)][pkey(t)] += t["amount"]
        else:
            s["spending"] += -t["amount"]
            breakdown[bykey(t)][pkey(t)] += -t["amount"]
            cat_by_period[f"{t['group_name']}: {t['category_name']}" if t["category"] else "(uncategorized)"][pkey(t)] += -t["amount"]

    cur = periods[-1]
    prev = periods[-2] if len(periods) > 1 else None
    partial = next_period(cur, period) - dt.timedelta(days=1) > until
    top_cats = sorted(((c, v.get(cur, 0), v.get(prev, 0) if prev else 0) for c, v in cat_by_period.items()),
                      key=lambda x: -x[1])
    top_cats = [x for x in top_cats if x[1] or x[2]][:args.top_insights]
    spending_txns = [t for t in txns if t["_kind"] == "spending" and t["amount"] < 0]
    biggest = sorted(spending_txns, key=lambda t: t["amount"])[:args.top_insights]
    recurring = find_recurring(all_txns, until)
    uncat = [t for t in txns if t["_kind"] == "spending" and t["category"] is None]
    uncat_cur = [t for t in uncat if pkey(t) == cur]

    result = {
        "period": period, "since": since.isoformat(), "until": until.isoformat(), "by": args.by,
        "excluded": {"transfers": True, "offbudget": not args.include_offbudget, "groups": excluded,
                     "skipped_counts": dict(skipped)},
        "periods": [{"start": p.isoformat(), "label": period_label(p, period), "spending_cents": summary[p]["spending"],
                     "income_cents": summary[p]["income"], "net_cents": summary[p]["income"] - summary[p]["spending"],
                     "count": summary[p]["count"]} for p in periods],
        "totals": {"spending_cents": sum(s["spending"] for s in summary.values()),
                   "income_cents": sum(s["income"] for s in summary.values())},
        "breakdown": {k: {p.isoformat(): v for p, v in d.items()} for k, d in breakdown.items()},
        "income_breakdown": {k: {p.isoformat(): v for p, v in d.items()} for k, d in income_by.items()},
        "insights": {
            "current_period": period_label(cur, period), "current_partial": partial,
            "previous_period": period_label(prev, period) if prev else None,
            "top_categories": [{"category": c, "current_cents": a, "previous_cents": bb, "change_pct": pct_change(a, bb)}
                               for c, a, bb in top_cats],
            "biggest_transactions": [{"date": t["date"], "payee": t["payee_name"] or t["imported_payee"],
                                      "account": t["account_name"], "category": t["category_name"],
                                      "amount_cents": -t["amount"]} for t in biggest],
            "recurring": recurring,
            "uncategorized": {"range_cents": -sum(t["amount"] for t in uncat), "range_count": len(uncat),
                              "current_cents": -sum(t["amount"] for t in uncat_cur), "current_count": len(uncat_cur)},
        },
    }

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["period_start", "period", "kind", args.by, "amount", "transactions"])
            counts = defaultdict(int)
            for t in txns:
                if t["_kind"] in ("spending", "income"):
                    counts[(pkey(t), t["_kind"], bykey(t))] += 1
            out = []
            for kind, src in (("spending", breakdown), ("income", income_by)):
                for k, per in src.items():
                    for p, v in per.items():
                        out.append((p, kind, k, v))
            for p, kind, k, v in sorted(out, key=lambda r: (r[0], r[1] != "spending", r[2].lower())):
                w.writerow([p.isoformat(), period_label(p, period), kind, k, f"{v / 100:.2f}", counts[(p, kind, k)]])
        if not args.json:
            print(f"Wrote {args.csv}")

    if args.json:
        return emit_json(result)

    excl = ["transfers"] + (["off-budget accounts"] if not args.include_offbudget else []) + \
           ([f"groups {', '.join(excluded)}"] if excluded else [])
    print(f"Spending by {period}, {since} .. {until}   (excludes {'; '.join(excl)})")
    rows = [[period_label(p, period), money(summary[p]["spending"]), money(summary[p]["income"]),
             money(summary[p]["income"] - summary[p]["spending"]), summary[p]["count"]] for p in periods]
    rows.append(["TOTAL", money(result["totals"]["spending_cents"]), money(result["totals"]["income_cents"]),
                 money(result["totals"]["income_cents"] - result["totals"]["spending_cents"]),
                 sum(s["count"] for s in summary.values())])
    print(table(["Period", "Spending", "Income", "Net", "Txns"], rows, ["<", ">", ">", ">", ">"]))

    shown = periods[-6:]
    keys = sorted(breakdown, key=lambda k: -sum(breakdown[k].values()))
    if keys:
        print(f"\nSpending by {args.by}" + (f" (last {len(shown)} of {len(periods)} periods; --csv for all)"
                                            if len(shown) < len(periods) else ""))
        limit = args.top or len(keys)
        rows = []
        for k in keys[:limit]:
            rows.append([trunc(k, 40)] + [money(breakdown[k].get(p, 0)) if breakdown[k].get(p) else "." for p in shown]
                        + [money(sum(breakdown[k].values()))])
        rest = keys[limit:]
        if rest:
            rows.append([f"({len(rest)} more)"] + [money(sum(breakdown[k].get(p, 0) for k in rest)) for p in shown]
                        + [money(sum(sum(breakdown[k].values()) for k in rest))])
        print(table([args.by.capitalize()] + [period_label(p, period) for p in shown] + ["Range total"], rows,
                    ["<"] + [">"] * (len(shown) + 1)))
    if income_by:
        print("\nIncome by " + args.by)
        rows = [[trunc(k, 40), money(sum(v.values()))] for k, v in sorted(income_by.items(), key=lambda kv: -sum(kv[1].values()))]
        print(table([args.by.capitalize(), "Range total"], rows, ["<", ">"]))

    ins = result["insights"]
    print("\n== Insights ==")
    label_cur = ins["current_period"] + (f" (to {until})" if partial else "")
    print(f"Top categories, {label_cur} vs {ins['previous_period'] or '-'}:")
    for c in ins["top_categories"]:
        ch = c["change_pct"]
        ch = "-" if ch is None else ("new" if ch == "new" else f"{ch:+.1f}%")
        print(f"  {trunc(c['category'], 40):40} {money(c['current_cents']):>11}  prev {money(c['previous_cents']):>11}  {ch}")
    if not ins["top_categories"]:
        print("  (no spending)")
    print(f"Biggest transactions, {since} .. {until}:")
    for t in ins["biggest_transactions"]:
        print(f"  {t['date']}  {money(t['amount_cents']):>11}  {trunc(t['payee'], 34):34} {t['category'] or '(uncategorized)'}  [{t['account']}]")
    print("Recurring charges (same payee, similar amount, ~monthly; last 12 months):")
    for r in ins["recurring"]:
        print(f"  {trunc(r['payee'], 34):34} {money(r['typical_cents']):>9}/mo  x{r['occurrences']}  last {r['last_date']}"
              f"  next ~{r['next_expected']}  ~{money(r['yearly_cents'])}/yr")
    if not ins["recurring"]:
        print("  (none detected)")
    u = ins["uncategorized"]
    print(f"Uncategorized spending: {money(u['current_cents'])} in {ins['current_period']} ({u['current_count']} txns); "
          f"{money(u['range_cents'])} over the range ({u['range_count']} txns)")
    if u["range_count"]:
        print("  -> see: python3 actual_admin.py payees --uncategorized")


# ---- rules

def plan_categories(client, b, spec, dry, log):
    groups = {g["name"].lower(): g for g in b.groups if not g.get("is_income")}
    for gname, cats in spec["categories"].items():
        g = groups.get(gname.lower())
        if g:
            gid = g["id"]
            log("exists", "group", gname)
        elif dry:
            gid = None
            log("create", "group", gname)
        else:
            gid = client.call("POST", "/categorygroups", {"category_group": {"name": gname}})
            log("created", "group", gname)
        existing = {c["name"].lower() for c in (g.get("categories") or [])} if g else set()
        for cname in cats:
            if cname.lower() in existing:
                log("exists", "category", f"{gname}: {cname}")
                continue
            if dry:
                log("create", "category", f"{gname}: {cname}")
                b.cat[f"<new {gname}:{cname}>"] = {"id": f"<new category {gname}: {cname}>", "name": cname,
                                                    "group_name": gname, "is_income": False}
            else:
                cid = client.call("POST", "/categories", {"category": {"name": cname, "group_id": gid}})
                b.cat[cid] = {"id": cid, "name": cname, "group_name": gname, "is_income": False}
                log("created", "category", f"{gname}: {cname}")
            existing.add(cname.lower())


def make_logger(entries, quiet):
    def log(status, kind, what, detail=None):
        entries.append({"status": status, "kind": kind, "item": what, **({"detail": detail} if detail else {})})
        if not quiet:
            print(f"  {status:8} {kind:9} {what}" + (f"  ({detail})" if detail else ""))
    return log


def describe_actions(b, actions):
    out = []
    for a in actions:
        v = a["value"]
        if a["field"] == "category":
            c = b.cat.get(v)
            v = f"{c['group_name']}: {c['name']}" if c else v
        elif a["field"] == "payee":
            p = next((p for p in b.payees if p["id"] == v), None)
            if p and p.get("transfer_acct"):
                v = f"transfer <-> {b.acct.get(p['transfer_acct'], {}).get('name', '?')}"
            else:
                v = p["name"] if p else v
        out.append(f"{a['field']}={v!r}" if a["field"] == "notes" else f"{a['field']}={v}")
    return ", ".join(out)


def cmd_apply_rules(client, args):
    spec = load_rules_file(args.rules_file)
    b = Budget(client)
    entries = []
    log = make_logger(entries, args.json)
    if not args.json:
        print(("DRY RUN - nothing will be changed\n" if args.dry_run else "") + "Categories:")
    plan_categories(client, b, spec, args.dry_run, log)
    if not args.json:
        print("Rules:")
    existing = client.rules() or []
    by_cond = {}
    for er in existing:
        by_cond.setdefault(cond_key(er), er)
    res = Resolver(b, args.dry_run, log)
    for r in spec["rules"]:
        for payload in res.actual_rules(r):
            label = " OR ".join(f"{c['field']} {c['op']} '{c['value']}'" for c in payload["conditions"]
                                if c["field"] not in ("amount", "account"))
            extra = [c for c in payload["conditions"] if c["field"] in ("amount", "account")]
            if extra:
                label += " AND " + " AND ".join(f"{c['field']} {c['op']} {c['value']}" for c in extra)
            desc = describe_actions(b, payload["actions"])
            ck = cond_key(payload)
            found = by_cond.get(ck)
            if found and action_key(found) == action_key(payload):
                log("exists", "rule", label, desc)
            elif found:
                if args.update:
                    if not args.dry_run:
                        client.call("PATCH", f"/rules/{found['id']}", {"rule": {**found, "actions": payload["actions"]}})
                    log("update" if args.dry_run else "updated", "rule", label,
                        f"{describe_actions(b, found['actions'])} -> {desc}")
                else:
                    log("differs", "rule", label, f"existing: {describe_actions(b, found['actions'])}; "
                                                  f"wanted: {desc}; re-run with --update to replace")
            else:
                if not args.dry_run:
                    created = client.call("POST", "/rules", {"rule": payload})
                    by_cond[ck] = created if isinstance(created, dict) else payload
                log("create" if args.dry_run else "created", "rule", label, desc)
    counts = defaultdict(int)
    for e in entries:
        counts[f"{e['status']} {e['kind']}"] += 1
    if args.json:
        return emit_json({"dry_run": args.dry_run, "entries": entries, "counts": dict(counts)})
    print("\nSummary: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))


def cmd_categorize_existing(client, args):
    spec = load_rules_file(args.rules_file)
    until = args.until or dt.date.today()
    since = args.since or (until - dt.timedelta(days=365))
    b = Budget(client)
    entries = []
    log = make_logger(entries, args.json)
    res = Resolver(b, args.dry_run, log)
    changes = []
    ambiguous = 0
    for t in b.iter_transactions(since.isoformat(), until.isoformat()):
        if t["transfer"] or t["starting_balance"]:
            continue
        fields = {}
        hit_rules = []
        # notes cleanups apply to any transaction
        for r in spec["rules"]:
            if not r.get("match") and local_match(r, t) and (t["notes"] or "") != r["set_notes"]:
                fields["notes"] = r["set_notes"]
                hit_rules.append(r)
        if is_uncategorized(t):
            matches = [r for r in spec["rules"] if r.get("match") and local_match(r, t)]
            if len(matches) > 1:
                ambiguous += 1
            if matches:
                r = matches[0]  # first match in file order wins
                ch = res.changes(r, rename=not args.no_rename)
                if ch.get("payee") == t["payee_id"]:
                    ch.pop("payee")
                if "notes" in ch and (t["notes"] or "") == ch["notes"]:
                    ch.pop("notes")
                fields.update(ch)
                hit_rules.append(r)
        if not fields:
            continue
        changes.append({"transaction": t, "fields": fields, "rules": [rule_label(r) for r in hit_rules]})
    applied = 0
    for c in changes:
        if not args.dry_run:
            client.call("PATCH", f"/transactions/{c['transaction']['id']}", {"transaction": c["fields"]})
            applied += 1
    remaining = None
    if not args.dry_run:
        b2 = Budget(client)
        remaining = sum(1 for t in b2.iter_transactions(since.isoformat(), until.isoformat()) if is_uncategorized(t))
    if args.json:
        return emit_json({"dry_run": args.dry_run, "since": since, "until": until, "applied": applied,
                          "remaining_uncategorized": remaining, "ambiguous_matches": ambiguous,
                          "changes": [{"id": c["transaction"]["id"], "date": c["transaction"]["date"],
                                       "account": c["transaction"]["account_name"],
                                       "amount_cents": c["transaction"]["amount"],
                                       "imported_payee": c["transaction"]["imported_payee"],
                                       "set": {k: v for k, v in c["fields"].items()},
                                       "set_readable": describe_actions(b, [{"field": k, "value": v} for k, v in c["fields"].items()]),
                                       "rules": c["rules"]} for c in changes], "log": entries})
    print(("DRY RUN - nothing will be changed\n" if args.dry_run else "") +
          f"Existing transactions {since} .. {until}: {len(changes)} to update")
    rows = [[c["transaction"]["date"], trunc(c["transaction"]["account_name"], 16), money(c["transaction"]["amount"]),
             trunc(c["transaction"]["imported_payee"] or c["transaction"]["payee_name"], 36),
             trunc(describe_actions(b, [{"field": k, "value": v} for k, v in c["fields"].items()]), 70)]
            for c in changes]
    if rows:
        print(table(["Date", "Account", "Amount", "Raw payee", "Set"], rows, ["<", "<", ">", "<", "<"]))
    if ambiguous:
        print(f"\nNote: {ambiguous} transactions matched more than one rule; the first rule in the file was used.")
    if args.dry_run:
        print("\nRe-run without --dry-run to apply.")
    else:
        print(f"\nUpdated {applied} transactions; {remaining} uncategorized transactions remain in range.")


# --------------------------------------------------------------------------- main

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--env-file", help=f"dotenv file with ACTUAL_HTTP_API_KEY etc. (default {os.path.relpath(DEFAULT_ENV_FILE)})")
    common.add_argument("--url", help="actual-http-api base URL (default $ACTUAL_API_URL or %s)" % DEFAULT_URL)
    common.add_argument("--sync-id", help="budget sync id (default $BUDGET_SYNC_ID)")
    common.add_argument("--json", action="store_true", help="machine-readable output")

    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("accounts", parents=[common], help="list accounts with balances")

    sp = sub.add_parser("payees", parents=[common], help="payees ranked by spend, with uncategorized counts")
    sp.add_argument("--uncategorized", action="store_true", help="only payees with uncategorized transactions")
    sp.add_argument("--since", type=parse_date, help="YYYY-MM-DD (default: 365 days ago)")
    sp.add_argument("--until", type=parse_date, help="YYYY-MM-DD (default: today)")
    sp.add_argument("--top", type=int, default=30, help="show N payees (0 = all; default 30)")
    sp.add_argument("--rules", help="RULES.json: show which rule would match each payee")

    sp = sub.add_parser("report", parents=[common], help="spending per day/week/month plus insights")
    sp.add_argument("--period", choices=["day", "week", "month"], default="month")
    sp.add_argument("--since", type=parse_date, help="YYYY-MM-DD (default: 14 days / 8 weeks / 6 months back)")
    sp.add_argument("--until", type=parse_date, help="YYYY-MM-DD (default: today)")
    sp.add_argument("--by", choices=["category", "account", "payee"], default="category")
    sp.add_argument("--csv", metavar="FILE", help="also write the breakdown as CSV")
    sp.add_argument("--top", type=int, default=15, help="rows in the breakdown table (0 = all)")
    sp.add_argument("--top-insights", type=int, default=5, help="rows per insight list")
    sp.add_argument("--include-offbudget", action="store_true", help="count off-budget accounts too")
    sp.add_argument("--exclude-group", action="append", default=[],
                    help="category group to leave out of spending (repeatable; default 'Transfers'; 'none' to disable)")

    for name, helptext in (("apply-rules", "create categories and Actual rules from RULES.json (idempotent)"),
                           ("categorize-existing", "backfill categories on existing uncategorized transactions")):
        sp = sub.add_parser(name, parents=[common], help=helptext)
        sp.add_argument("rules_file", metavar="RULES.json")
        sp.add_argument("--dry-run", action="store_true", help="print the plan only")
        if name == "apply-rules":
            sp.add_argument("--update", action="store_true", help="replace actions of rules with the same conditions")
        else:
            sp.add_argument("--since", type=parse_date, help="YYYY-MM-DD (default: 365 days ago)")
            sp.add_argument("--until", type=parse_date, help="YYYY-MM-DD (default: today)")
            sp.add_argument("--no-rename", action="store_true", help="set categories only; keep payees as they are")
    return p


COMMANDS = {"accounts": cmd_accounts, "payees": cmd_payees, "report": cmd_report,
            "apply-rules": cmd_apply_rules, "categorize-existing": cmd_categorize_existing}


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.cmd in ("apply-rules", "categorize-existing"):
            load_rules_file(args.rules_file)  # fail fast on a bad file, before any API call
        client = Client(*load_config(args))
        COMMANDS[args.cmd](client, args)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except ApiError as e:
        print(f"API error: {e}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
