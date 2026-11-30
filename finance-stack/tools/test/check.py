#!/usr/bin/env python3
"""Assertions for test_actual_admin.sh. Expects ACTUAL_API_URL, ACTUAL_HTTP_API_KEY and
BUDGET_SYNC_ID pointing at a budget freshly seeded by seed.js (fake data)."""
import csv
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "actual_admin.py")
RULES = os.path.join(HERE, "..", "rules.example.json")
sys.path.insert(0, os.path.join(HERE, ".."))
import actual_admin as aa  # noqa: E402

client = aa.Client(os.environ["ACTUAL_API_URL"], os.environ["ACTUAL_HTTP_API_KEY"], os.environ["BUDGET_SYNC_ID"])
RANGE = ["--since", "2026-09-01", "--until", "2026-11-30"]
# Hand-computed from seed.js: on-budget outflows per month, no transfers, no off-budget.
# Sep: Visa 45.99+65+23.47+142.50+4.25+18.34 | MC 89+110+25 | Amex 28+16.99
# Oct: Visa 89.99+65+129.99+142.50+15.99+5.75+15.20 | MC 79.99+95+25 | Amex 42.50+28+16.99
# Nov: Visa 9.99+65+34.56+142.50+12 | MC 32+145.32+10+45 | Amex 65.12+28+16.99
EXPECTED_SPEND = [56854, 75190, 60648]

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + ("" if cond else f"   -- {detail}"))


def run(*args, expect=0):
    p = subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True)
    if p.returncode != expect:
        print(p.stdout[-3000:], p.stderr[-3000:], sep="\n")
    return p


def run_json(*args):
    p = run(*args, "--json")
    try:
        return json.loads(p.stdout)
    except ValueError:
        return {}


def n_rules():
    return len(client.rules() or [])


def all_txns():
    return aa.Budget(client).iter_transactions("2026-01-01", "2026-12-31")


def expected_rule_count(path):
    spec = aa.load_rules_file(path)
    n = 0
    for r in spec["rules"]:
        extra = r.get("match") and (r.get("amount") or r.get("account"))
        n += len(r["match"]) if extra else 1
    return n


# ---------------------------------------------------------------- read-only commands
accts = run_json("accounts")
names = {a["name"]: a for a in accts} if isinstance(accts, list) else {}
check("accounts: lists 5 seeded accounts", set(names) == {"Visa Infinite", "Mastercard", "Amex Cobalt", "Chequing", "RRSP Brokerage"}, names.keys())
check("accounts: RRSP is off-budget, balances included", names.get("RRSP Brokerage", {}).get("offbudget") is True
      and names.get("RRSP Brokerage", {}).get("workingBalance") == -995)
check("accounts: text table renders", "Visa Infinite" in run("accounts").stdout)

pay = run_json("payees", "--uncategorized", "--top", "0", *RANGE)
raws = {v[0] for p in pay.get("payees", []) for v in p["raw_variants"]}
check("payees --uncategorized: raw imported text kept", "Amzn Mktp Caty3x84j23 8662161072" in raws and "Shoppers Drug Mart 132 Toronto" in raws)
check("payees --uncategorized: 39 uncategorized txns (payroll categorized; transfer & off-budget excluded)",
      sum(p["uncategorized"] for p in pay.get("payees", [])) == 39, sum(p["uncategorized"] for p in pay.get("payees", [])))
top = run_json("payees", "--top", "1", *RANGE).get("payees", [{}])
check("payees: ranked by spend (Security National 427.50 first)", top and top[0].get("spend") == 42750, top)
check("payees --rules: shows rule coverage column", "Rule match" in run("payees", "--rules", RULES, *RANGE).stdout)

rep = run_json("report", "--period", "month", *RANGE)
check("report (before rules): monthly spending matches hand-computed totals",
      [p["spending_cents"] for p in rep.get("periods", [])] == EXPECTED_SPEND, [p["spending_cents"] for p in rep.get("periods", [])])
check("report: transfer pair and off-budget txn excluded", rep.get("excluded", {}).get("skipped_counts") == {"transfer": 2, "offbudget": 1},
      rep.get("excluded"))
check("report (before rules): uncategorized card payments counted as income",
      [p["income_cents"] for p in rep.get("periods", [])] == [500000, 510000, 490000])
rep_off = run_json("report", "--period", "month", "--include-offbudget", *RANGE)
check("report --include-offbudget adds the 9.95 brokerage fee to October",
      [p["spending_cents"] for p in rep_off.get("periods", [])] == [56854, 75190 + 995, 60648])

# ---------------------------------------------------------------- apply-rules
dry = run_json("apply-rules", RULES, "--dry-run")
check("apply-rules --dry-run: plans creations", dry.get("counts", {}).get("create rule", 0) == expected_rule_count(RULES), dry.get("counts"))
check("apply-rules --dry-run: changes nothing", n_rules() == 0 and not any(g["name"] == "Housing" for g in client.category_groups()))
first = run_json("apply-rules", RULES)
want = expected_rule_count(RULES)
check(f"apply-rules: creates {want} rules once", first.get("counts", {}).get("created rule") == want and n_rules() == want,
      (first.get("counts"), n_rules()))
groups = {g["name"]: {c["name"] for c in g["categories"]} for g in client.category_groups()}
check("apply-rules: category groups/categories created", "Groceries" in groups.get("Food", set()) and "Card Payments" in groups.get("Transfers", set()))
second = run_json("apply-rules", RULES)
st = {e["status"] for e in second.get("entries", [])}
check("apply-rules again: no-op (everything 'exists')", st == {"exists"} and n_rules() == want, (second.get("counts"), n_rules()))
rules = client.rules()
notes_rule = [r for r in rules if r["conditions"][0]["field"] == "notes"]
check("apply-rules: notes cleanup rule (notes is ... -> set notes '')", len(notes_rule) == 1 and notes_rule[0]["actions"][0]["value"] == "")
chq_payee = next(p["id"] for p in client.payees() if p.get("transfer_acct") == names["Chequing"]["id"])
pay_rule = [r for r in rules if any("Payment Received" in str(c["value"]) for c in r["conditions"])]
check("apply-rules: card payment rule sets the Chequing transfer payee",
      len(pay_rule) == 1 and pay_rule[0]["actions"] == [{"op": "set", "field": "payee", "value": chq_payee, "type": "id"}], pay_rule)

with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
    spec = json.load(open(RULES))
    for r in spec["rules"]:
        if r.get("transfer_from_account"):
            r["transfer_from_account"] = "No Such Bank"
    json.dump(spec, fh)
fb = run_json("apply-rules", fh.name, "--dry-run")
fb_entries = fb.get("entries", [])
check("apply-rules: missing transfer account falls back to excluded category",
      any(e["status"] == "warn" for e in fb_entries)
      and any(e["status"] == "differs" and "Transfers: Card Payments" in e.get("detail", "") for e in fb_entries))
os.unlink(fh.name)

# ---------------------------------------------------------------- categorize-existing
cdry = run_json("categorize-existing", RULES, *RANGE, "--dry-run")
check("categorize-existing --dry-run: 38 planned updates", len(cdry.get("changes", [])) == 38, len(cdry.get("changes", [])))
check("categorize-existing --dry-run: changes nothing",
      sum(1 for t in all_txns() if aa.is_uncategorized(t)) == 39)
cat = run_json("categorize-existing", RULES, *RANGE)
check("categorize-existing: applies 38, leaves only 'Mystery Merchant' uncategorized",
      cat.get("applied") == 38 and cat.get("remaining_uncategorized") == 1, (cat.get("applied"), cat.get("remaining_uncategorized")))
again = run_json("categorize-existing", RULES, *RANGE)
check("categorize-existing again: no-op", again.get("applied") == 0 and not again.get("changes"))

tx = all_txns()
check("notes 'ALYKHAN VERSI-61008' cleared", not any((t["notes"] or "") == "ALYKHAN VERSI-61008" for t in tx)
      and sum(1 for t in tx if t["imported_payee"].startswith(("Shoppers Drug Mart", "Abercrombie")) and t["notes"] == "") >= 2)
payments = [t for t in tx if t["imported_payee"] == "Payment Received Thank You"]
counter = [t for t in tx if t["account_name"] == "Chequing" and t["transfer"] and t["amount"] in (-50000, -60000, -40000)]
check("card payments became transfers from Chequing", len(payments) == 3 and all(t["transfer"] for t in payments) and len(counter) == 3)
amazon = [t for t in tx if t["payee_name"] == "Amazon"]
check("payee rename: Amazon (2 txns), Shoppers Drug Mart, Amazon Prime",
      len(amazon) == 2 and any(t["payee_name"] == "Shoppers Drug Mart" for t in tx)
      and any(t["payee_name"] == "Amazon Prime" and t["category_name"] == "Amazon Prime" for t in tx))

# ---------------------------------------------------------------- report after
rep = run_json("report", "--period", "month", *RANGE)
per = [p["spending_cents"] for p in rep.get("periods", [])]
check("report (after): spending unchanged by categorization", per == EXPECTED_SPEND, per)
check("report (after): income = payroll only (card payments now transfers)",
      [p["income_cents"] for p in rep.get("periods", [])] == [450000] * 3)
check("report (after): 8 transfer rows excluded", rep.get("excluded", {}).get("skipped_counts", {}).get("transfer") == 8, rep.get("excluded"))
bd = rep.get("breakdown", {})
check("report: Housing: Insurance = 142.50 every month", bd.get("Housing: Insurance") == {"2026-09-01": 14250, "2026-10-01": 14250, "2026-11-01": 14250}, bd.get("Housing: Insurance"))
check("report: Shopping: Online & General = 45.99 Sep / 89.99 Oct", bd.get("Shopping: Online & General") == {"2026-09-01": 4599, "2026-10-01": 8999})
check("report: Fees & Interest: Interest = 18.34 + 15.20", sum(bd.get("Fees & Interest: Interest", {}).values()) == 3354)
ins = rep.get("insights", {})
check("insights: uncategorized total = 12.00", ins.get("uncategorized", {}).get("range_cents") == 1200)
rec = {r["payee"] for r in ins.get("recurring", [])}
check("insights: recurring detects Beanfield, Security National, Anthropic, Netflix",
      {"Beanfield", "Security National Insurance", "Anthropic", "Netflix"} <= rec, rec)
check("insights: recurring ignores one-off / varying payees", not ({"Amazon", "Interest", "Shoppers Drug Mart"} & rec), rec)
tc = {c["category"]: c for c in ins.get("top_categories", [])}
check("insights: Nov vs Oct with % change", ins.get("current_period") == "2026-11" and ins.get("previous_period") == "2026-10"
      and tc.get("Housing: Insurance", {}).get("change_pct") == 0.0
      and tc.get("Entertainment & Sport: Sport & Fitness", {}).get("change_pct") == -62.5, tc)
big = ins.get("biggest_transactions", [{}])
check("insights: biggest transaction = Loblaws 145.32", big and big[0].get("payee") == "Loblaws" and big[0].get("amount_cents") == 14532)

wk = run_json("report", "--period", "week", *RANGE)
import datetime as dt  # noqa: E402
check("report --period week: weeks start Monday; total matches",
      all(dt.date.fromisoformat(p["start"]).weekday() == 0 for p in wk.get("periods", []))
      and wk.get("totals", {}).get("spending_cents") == sum(EXPECTED_SPEND))
day = run_json("report", "--period", "day", "--since", "2026-11-09", "--until", "2026-11-09")
check("report --period day: 2026-11-09 = 145.32", [p["spending_cents"] for p in day.get("periods", [])] == [14532])
acc = run_json("report", "--by", "account", *RANGE)
check("report --by account: Visa total 1,026.66 (Sep 299.55 + Oct 464.42 + Nov 264.05)",
      sum(acc.get("breakdown", {}).get("Visa Infinite", {}).values()) == 29955 + 46442 + 26405)

csv_path = os.path.join(tempfile.mkdtemp(), "r.csv")
p = run("report", "--by", "payee", "--csv", csv_path, *RANGE)
with open(csv_path) as fh:
    rows = list(csv.DictReader(fh))
check("report --csv: spending rows sum to total", round(sum(float(r["amount"]) for r in rows if r["kind"] == "spending") * 100) == sum(EXPECTED_SPEND))
check("report text output has insights section", "== Insights ==" in run("report", *RANGE).stdout)

# ---------------------------------------------------------------- the Actual rules really run on import
visa = names["Visa Infinite"]["id"]
client.call("POST", f"/accounts/{visa}/transactions/import", {"transactions": [
    {"date": "2026-11-30", "amount": -2599, "payee_name": "AMZN Mktp CA*ZZ1 WWW.AMAZON.CA", "imported_id": "t-1"},
    {"date": "2026-11-30", "amount": 30000, "payee_name": "PAYMENT RECEIVED THANK YOU", "imported_id": "t-2"},
    {"date": "2026-11-30", "amount": -700, "payee_name": "SHOPPERS DRUG MART 132", "imported_id": "t-3", "notes": "ALYKHAN VERSI-61008"},
]})
new = {t["amount"]: t for t in aa.Budget(client).iter_transactions("2026-11-30", "2026-11-30") if t["account_name"] == "Visa Infinite"}
check("import: Actual rule matches imported_payee case-insensitively (Amazon / Online & General)",
      new.get(-2599, {}).get("payee_name") == "Amazon" and new.get(-2599, {}).get("category_name") == "Online & General", new.get(-2599))
check("import: card payment imported as transfer", new.get(30000, {}).get("transfer") is True, new.get(30000))
check("import: junk notes cleared, Shoppers categorized", new.get(-700, {}).get("notes") in ("", None)
      and new.get(-700, {}).get("category_name") == "Pharmacy", new.get(-700))

# ---------------------------------------------------------------- errors
bad = subprocess.run([sys.executable, TOOL, "accounts"], capture_output=True, text=True,
                     env={**os.environ, "ACTUAL_HTTP_API_KEY": "wrong-key"})
check("wrong API key -> exit 2, key not echoed", bad.returncode == 2 and "wrong-key" not in bad.stderr + bad.stdout, bad.stderr)
check("bad rules file -> exit 1", run("apply-rules", "/nonexistent.json", expect=1).returncode == 1)
secret = os.environ["ACTUAL_HTTP_API_KEY"]
outs = run("report", *RANGE).stdout + run("apply-rules", RULES, "--dry-run").stdout
check("API key never printed", secret not in outs)

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
