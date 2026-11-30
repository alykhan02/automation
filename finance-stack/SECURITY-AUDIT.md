# Security audit: real-time transaction capture

**Date:** 2026-11-28
**Scope:** the components needed to add transactions the moment you spend, and the stack they plug into:

- [jhonderson/actual-http-api](https://github.com/jhonderson/actual-http-api) @ `4821217d` (v26.11.0): new third-party code
- `@actual-app/api` 26.11.0 (Actual's official client library, pulled in by the above)
- `actualbudget/actual-server:26.11.0-alpine` and `ghostfolio/ghostfolio:3.100.0`: already deployed
- The planned data flow: iPhone (SMS alert or Apple Pay trigger) → Tailscale → Mac mini → Actual

**Method:** read every source file of actual-http-api (about 6.7k lines). Installed its production dependencies with install scripts disabled and ran `npm audit`. Grepped all runtime code for outbound hosts, `fetch`, `child_process`/`eval`, file writes and telemetry. Grepped the two server images for hardcoded outbound hosts. Nothing was executed against real data.

## Verdict

**No backdoor or phone-home found.** actual-http-api only talks to the Actual server URL you configure. With the mitigations below, it's safe to add. Findings are ranked by what they would cost you if ignored.

## Maintenance assessment (fork or not?)

| Signal | Observation |
|---|---|
| Last commit | 2026-11-24 (4 days before this audit) |
| Dependency hygiene | Dependabot active (28 merged bumps); `npm audit`: **0 vulnerabilities** |
| Release tracking | Version follows Actual's (26.11.0 ↔ 26.11.0) |
| Supply-chain surface | 5 runtime deps, 139 packages total, **0 with install scripts** |
| Bus factor | Low: a handful of human contributors |

**Recommendation:** it's actively maintained, so a divergent fork isn't needed. For control, **build the image ourselves from an audited, pinned commit** instead of pulling the prebuilt Docker Hub image, which can't be verified against the source. Optionally keep a **mirror fork** (`alykhan02/actual-http-api`) as the build source. That protects against the upstream repo disappearing or being taken over. Updates then follow: diff review, then `npm audit`, then bump the pinned SHA.

## Findings: actual-http-api

| # | Severity | Finding | Mitigation in the build |
|---|---|---|---|
| H1 | **High** | **One API key unlocks everything**: 89 routes, including reading all data (`run-query`), deleting accounts and transactions, and triggering bank sync. A leaked phone token would expose your whole budget. | Phone never gets that key. A **Caddy allowlist proxy** accepts *only* `POST /v1/budgets/<your-id>/accounts/<card-account>/transactions`, checks a separate phone-only token, and injects the real key server-side. Everything else returns 403. |
| H2 | **High** | **Auth is disabled unless `NODE_ENV=production`** (`api-key-authorization.js`). | Force `NODE_ENV=production` in compose; `verify.sh` checks it. |
| M1 | Medium | "Experimental" operations are **on by default** (arbitrary AQL reads, budget import, preference writes). | `EXPERIMENTAL_OPERATIONS_ENABLED=false`. |
| M2 | Medium | Any budget on the server is reachable. | `ALLOWED_BUDGET_SYNC_IDS=<your budget>`. |
| M3 | Medium | It keeps a **local, decrypted copy of the budget** in `/data` (even with Actual's end-to-end encryption, once unlocked). | Named volume on the server's encrypted disk; container on an internal-only network with no internet. |
| M4 | Medium | Prebuilt image not reproducible from source. | Build from the pinned commit; pin base image by digest. |
| L1 | Low | API key compared with `!=` (not constant-time). | Only Caddy talks to it, over an internal network. |
| L2 | Low | `/api-docs` (schema only, no data) is unauthenticated. | Not routed by Caddy. |
| L3 | Low | Error handler logs full error objects (may include transaction fields). | Logs stay local with size-limited rotation. |
| L5 | Low | `GET /v1/budgets` and `GET /v1/actualhttpapiversion` skip the API-key check (found 2026-11-30 while building the Mac mini ingest), leaking budget names and IDs to anything that can reach the API port. | **Patched in the vendored copy** (`authorizeRequest` added; recorded in `vendor/UPSTREAM.md`). Tested: 403 without the key, 200 with it. The port is loopback-only and the phone proxy never routes these paths. |
| L4 | Low | Needs the Actual server password. | Passed as a Docker secret file (`ACTUAL_SERVER_PASSWORD_PATH`), not an env var. |

## Findings: existing stack

| # | Severity | Finding | Action |
|---|---|---|---|
| S1 | **High** | **The hardened stack's LAN firewall and systemd units are Linux-only.** On the Mac mini, Docker runs inside Docker Desktop's VM, so `egress-firewall.sh` and `install-host-units.sh` do nothing. Containers *could* reach your LAN (TV, gateway). | Run the hardened stack inside a small **Linux VM on the Mac mini** (UTM or OrbStack), where the firewall works as designed and is verified by `verify.sh`. |
| S2 | **High** | The **trial** currently on the Mac mini uses dummy passwords and is reachable by **every device on your tailnet** (including `gateway` and `living-room-tv`). | Don't put real data in it. Remove it once the hardened stack is up. |
| S3 | Medium | Ghostfolio contains **optional** integrations that would send portfolio data off-box if configured: the Ghostfolio Premium data provider (`ghostfol.io/api`) and an AI feature (OpenRouter). | Never set their API keys; `verify.sh` will check they're unset. Default market data (Yahoo) sees only the tickers you hold. |
| S4 | Low | Actual server fetches a public plugin list from GitHub (no personal data). Bank-sync hosts are only contacted if you configure a provider. | Accept. |
| S5 | Info | Actual's library contains a `captureException` "telemetry" hook. | Verified: it only writes to the local log. No Sentry or analytics. |

## Data residency: does data stay on your phone and your hardware?

| Hop | What's there | Who else can see it |
|---|---|---|
| Bank → SMS/email alert → iPhone | Amount, merchant | Bank, SMS carrier, email provider (already true today) |
| iPhone Shortcut | Parses the alert locally | Nobody |
| iPhone → Mac mini | One transaction over WireGuard (Tailscale) | Nobody. Tailscale's coordination server and relays see only encrypted packets and metadata. |
| Mac mini (Actual, volumes, backups) | Everything | Only you; restic backups are encrypted with your key |

**Two places it could leak to Apple's cloud. Avoid both:**
1. **Shortcut definitions sync through iCloud**, including the embedded phone token. Turn on **Advanced Data Protection** (Settings → [your name] → iCloud) so iCloud data is end-to-end encrypted. Even if the token leaked, H1 limits it to adding transactions.
2. **Don't use an iCloud Drive folder for the QFX/OFX drop folder.** Without Advanced Data Protection, statements would sit on Apple's servers. Instead, a Share Sheet Shortcut uploads the file **directly to the Mac mini over Tailscale**, through the same allowlist proxy and an import-only route.

**Ownership:** all data lives in Docker volumes on your hardware. Actual exports to a zip (SQLite) and Ghostfolio to JSON, both open formats. Nothing is locked to a vendor.

## Status of mitigations (implemented 2026-11-28)

| Finding | Status | Verified by |
|---|---|---|
| H1 full-power key | ✅ Caddy allowlist (`ingest/Caddyfile`), phone token swapped for the real key server-side | 18/18 attack cases refused (reads, deletes, run-query, other accounts and budgets, path traversal, docs, wrong token, real key, oversized body, wrong content type); valid import accepted; replay with the same `imported_id` didn't duplicate |
| H2 auth off outside production | ✅ `NODE_ENV=production` pinned | `verify.sh` |
| M1 experimental ops | ✅ disabled | `verify.sh` |
| M2 any budget | ✅ `ALLOWED_BUDGET_SYNC_IDS` | `verify.sh` |
| M3 local decrypted cache | ✅ named volume; API only reachable over the internal `ingest-net` | not reachable from Ghostfolio's network (tested) |
| M4 unverifiable image | ✅ built from `vendor/actual-http-api` @ `4821217d`, base image digest-pinned, no install scripts, non-root, read-only | `verify.sh` |
| L4 password in env | ✅ secret file, mode 440 | `verify.sh` |
| S1 macOS firewall gap | 📄 documented: run in a Linux VM (README) | n/a |
| S3 Ghostfolio external keys | ✅ check added | `verify.sh` |

## Tailscale policy additions for the build

- New tag `tag:finance-ingest` for the ingest endpoint.
- Grant **only your iPhone's address** (not every device you own) → `tag:finance-ingest:443`.
- Keep the existing rule: no grants *from* finance tags, so the ingest node can't reach anything else.
