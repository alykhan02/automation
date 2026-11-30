# Actual Budget admin tools

`actual_admin.py` helps you categorize transactions and read your spending in the
self-hosted Actual Budget on the Mac mini. It uses the local actual-http-api
(`http://127.0.0.1:5007`). It needs only `python3` from macOS, with no pip installs.

## Privacy

Everything stays on the Mac mini. The script talks only to the actual-http-api
on `127.0.0.1`, and that API talks only to your local Actual server. Nothing is
sent anywhere else: no telemetry, no external services, no cloud. The API key is
read from the environment or the env file and is never printed. A `--csv` export
is written only to the path you give.

## Setup

The script reads these settings. Environment variables win over the env file:

| Variable | Default | |
|---|---|---|
| `ACTUAL_API_URL` | `http://127.0.0.1:5007` | actual-http-api base URL |
| `ACTUAL_HTTP_API_KEY` | (required) | the API key of actual-http-api |
| `BUDGET_SYNC_ID` | `4b9046b1-7fbc-4624-bf17-87b7a524a6b4` ("My Finances") | Settings → Advanced → Sync ID |
| `BUDGET_ENCRYPTION_PASSWORD` | (none) | only if the budget uses end-to-end encryption |

By default the env file is `../trial/.env.tailnet`, relative to the script. You can
point at another one with `--env-file PATH`. It holds plain `KEY=VALUE` lines; `export`
and quotes are allowed. `--url` and `--sync-id` override the URL and sync id per run.

```sh
cd finance-stack/tools
python3 actual_admin.py accounts
```

## Commands

Every command accepts `--json` for machine-readable output (amounts in integer cents).

### `accounts`
```sh
python3 actual_admin.py accounts
```
Lists every account with its type (on-budget or off-budget), whether it is closed,
its balance and its id.

### `payees`
```sh
python3 actual_admin.py payees                          # top 30 by spend, last 365 days
python3 actual_admin.py payees --uncategorized --top 50 # what still needs a rule
python3 actual_admin.py payees --since 2026-01-01 --top 0
python3 actual_admin.py payees --uncategorized --rules rules.json   # which rule would catch each payee
```
Ranks payees by spend, then by number of transactions. For each payee it shows how many
transactions are still uncategorized and the raw imported bank text (`imported_payee`,
for example `Amzn Mktp Caty3x84j23 8662161072`). Rules match on that raw text. Transfers
and off-budget accounts are left out.

### `report`
```sh
python3 actual_admin.py report --period week
python3 actual_admin.py report --period month --since 2026-01-01 --by category
python3 actual_admin.py report --period day --by payee
python3 actual_admin.py report --period month --by account --csv ~/Desktop/spending.csv
```
The report shows spending, income and net per period: by day, by week (weeks start on
Monday) or by month. Below that is a breakdown by category, account or payee (the text
table shows the last 6 periods; `--csv` writes all of them), then an **Insights** section:

- top categories in the current period against the previous one, with the % change
  (if the current period is not over yet, it is marked as partial);
- the biggest single transactions in the range;
- recurring charges: the same payee at a similar amount (within 15%) about every
  25–35 days, found over the last 12 months, with the next expected date and a yearly cost;
- the uncategorized total.

Without `--since`, the report covers the last 14 days, 8 weeks or 6 months. Counting rules:

- Transfers between accounts (`transfer_id` set) are always left out.
- Off-budget accounts are left out unless you pass `--include-offbudget`.
- The `Transfers` category group is left out, so card payments that fall back to it are
  not counted. Use `--exclude-group NAME` to leave out other groups (repeatable), or
  `--exclude-group none` to count every group.
- Income means income categories plus uncategorized inflows. Refunds in expense categories
  reduce spending. Starting-balance entries are ignored.

### `apply-rules`
```sh
cp rules.example.json rules.json      # then edit it
python3 actual_admin.py apply-rules rules.json --dry-run
python3 actual_admin.py apply-rules rules.json
```
This command makes sure the category groups and categories in `categories` exist, then
creates one Actual rule per entry in `rules`. It is safe to run again: a rule that already
exists with the same conditions and actions is skipped. If a rule has the same conditions
but different actions, it is reported as `differs`; `--update` replaces its actions.
Payees used for renames are created if they are missing. In Actual, rules run when
transactions are imported or added; the rules created here apply to future imports.

The rule format (see `rules.example.json`):

```json
{"match": ["Amzn Mktp", "Amazon.ca*"], "payee": "Amazon", "category": "Shopping: Online & General"}
{"match": ["Interest"], "amount": "outflow", "category": "Fees & Interest: Interest"}
{"notes_is": "ALYKHAN VERSI-61008", "set_notes": ""}
{"match": ["Payment Received Thank You"], "transfer_from_account": "Chequing",
 "fallback_category": "Transfers: Card Payments"}
```

- `match`: substrings, case-insensitive, searched in `field`. `field` is `imported_payee`
  (the default: the raw bank text) or `payee_name` (the current payee name). Several
  substrings become a single Actual rule joined with OR. When you also give
  `amount: outflow|inflow` or `account: <name>`, the tool creates one rule per substring,
  each with AND conditions.
- `payee`: renames the payee (optional). `category` is written `Group: Category`, or just
  the category name if it is unique.
- `notes_is` / `notes_contains` + `set_notes`: cleans up junk notes.
- `transfer_from_account`: turns credit-card payments into real transfers by setting the
  payee to the named account's transfer payee, as the Actual UI does. This works only if
  an account with exactly that name exists in Actual. Otherwise the tool warns and uses
  `fallback_category` instead (`Transfers: Card Payments`, which the report leaves out).
  Change `"Chequing"` to the exact name of your bank account in Actual. If that account
  is in Actual, Actual creates the matching withdrawal in it. If you later import the same
  withdrawal from the bank, Actual's import matching normally pairs it with that entry;
  check once, and if you get duplicates, use the fallback category instead.

### `categorize-existing`
```sh
python3 actual_admin.py categorize-existing rules.json --dry-run
python3 actual_admin.py categorize-existing rules.json --since 2025-01-01
python3 actual_admin.py categorize-existing rules.json --no-rename   # categories only
```
Actual rules run only on import, so this command fills in transactions that are already
in the budget. It applies the same matching locally and updates each matching
**uncategorized** transaction one by one (`PATCH /transactions/{id}`): category,
payee rename, transfer. Notes cleanups apply to any transaction whose notes match.
Categorized transactions and transfers are never changed. When a transaction matches
several rules, the first rule in the file wins, and the summary says how many did.
Run `apply-rules` first, because the categories must exist. The default range is the
last 365 days.

## What it reads and writes

- **Reads:** accounts, category groups and categories, payees, rules and transactions,
  using `GET /v1/budgets/{syncId}/...`. `accounts`, `payees` and `report` only read.
- **Writes** (only `apply-rules` and `categorize-existing`, and never with `--dry-run`):
  - creates category groups, categories, payees and rules;
  - updates a rule's actions with `--update`;
  - updates the category, payee and notes of existing transactions.

  Nothing is ever deleted. Make a backup in Actual (Settings → Export) before the first
  real run.

The tool uses only the standard endpoints. The server runs with
`EXPERIMENTAL_OPERATIONS_ENABLED=false`, so the run-query endpoint is not available.
Transactions are fetched one account at a time with `since_date`/`until_date`.

## Tests

`./test_actual_admin.sh` starts a throwaway Actual server and actual-http-api in Docker
(compose project `agent3test`, ports 127.0.0.1:18006/18007). It seeds **fake** data:
5 accounts (3 credit cards, a chequing account and an off-budget RRSP) and about 45
transactions over Sep–Nov 2026. It then runs every subcommand, checks the results and
removes the containers (`KEEP=1` leaves them running). The test uses the local image
`finance/actual-http-api:4821217d` if it exists. Otherwise it builds
`agent3test/actual-http-api:test` from `../vendor/actual-http-api` (needs `npm` on the
host).
