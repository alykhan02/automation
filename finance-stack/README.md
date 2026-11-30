# Private finance stack

Self-hosted **[Actual Budget](https://github.com/actualbudget/actual)** (spending by day/week/month across all cards) and **[Ghostfolio](https://github.com/ghostfolio/ghostfolio)** (investments). Both are reachable **only over your Tailscale tailnet**. Nothing is reachable from your home LAN, and the containers can't reach your LAN either.

```
 your phone/laptop ──(WireGuard, tailnet ACL: only you, tcp/443)──┐
                                                                  ▼
 ┌──────────────── home server (Docker) ─────────────────────────────────────┐
 │  actual-net 172.30.10.0/24            ghostfolio-net 172.30.11.0/24       │
 │  ┌─ ts-actual (tailscale serve) ─┐    ┌─ ts-ghostfolio (tailscale serve) ┐│
 │  │  actual  → 127.0.0.1:5006     │    │  ghostfolio → 127.0.0.1:3333     ││
 │  └───────────────────────────────┘    └──────────────┬───────────────────┘│
 │                                       ghostfolio-db (internal: no internet)
 │                                             postgres ── redis (cache only)│
 │  FINANCE-EGRESS / FINANCE-HOST iptables: stack ✗→ LAN, ✗→ host, ✗→ other nets
 └───────────────────────────────────────────────────────────────────────────┘
 LAN devices ✗→ stack (no published ports, apps bound to loopback)
```

## Quick start (one machine, no firewall hardening)

For trying things out, or for an always-on Mac or Linux box before you set up the full stack below. **One machine is the single home for your data**; every other device just opens its address (Actual syncs to it; Ghostfolio keeps everything server-side).

```bash
cd finance-stack/trial
./start-on-tailnet.sh                    # Actual Budget only
./start-on-tailnet.sh --with-ghostfolio  # add Ghostfolio later (random secrets generated)
```

The apps listen on the machine's **loopback (127.0.0.1) only**, and `tailscale serve` publishes them over HTTPS to your tailnet: Actual on `https://<machine>.<tailnet>.ts.net`, Ghostfolio on the same name at `:8443`. Your LAN and plain HTTP can't reach them, and the same address works on every device.

- **Actual** has no shipped secrets: set its password in the browser on first visit, then enable end-to-end encryption (*Settings → Encryption*).
- **Ghostfolio's** secrets are generated into `trial/.env.tailnet` (mode 600, gitignored). If you already ran an older trial, the script keeps your Ghostfolio users working (it keeps the access-token salt) while replacing the JWT key and the database and Redis passwords. If you start without `--with-ghostfolio`, any old Ghostfolio is **stopped, with its data kept**.
- Anyone on your tailnet can reach these apps until you apply `tailscale/policy.hujson`.
- This setup has no LAN-egress firewall, backups or container hardening. Use the full stack below for real long-term data.
- `trial/docker-compose.yml` is a localhost-only throwaway for a laptop: `docker compose up -d` there, then `down -v` to wipe.

## Security model

| Threat | Control |
|---|---|
| Someone/something on your LAN (IoT, guest Wi-Fi, a compromised laptop) reaches the apps | **No `ports:` published.** Apps bind to `127.0.0.1` inside their sidecar's namespace. Even other containers on the same Docker network can't connect (tested). |
| Other tailnet devices or users reach the apps | Tailscale policy: only `group:finance-users` → `tag:finance` on `tcp:443` (`tailscale/policy.hujson`). |
| A compromised app container pivots into your home network | `scripts/egress-firewall.sh` drops new connections from the stack's subnets to RFC1918, CGNAT/Tailscale, link-local/metadata and the Docker host. The policy also has no grant *from* `tag:finance`, so the nodes can't open connections into your tailnet, and `--accept-routes=false` keeps subnet routes off them. The firewall loads **before** Docker at boot. |
| Accidental public exposure | Funnel disabled in the serve config, and `verify.sh` checks it. No reverse proxy, no port forwarding. |
| Container escape / privilege escalation | Non-root users, `cap_drop: ALL` (Tailscale runs in userspace mode, so no `NET_ADMIN` or `/dev/net/tun`), read-only root filesystems, `no-new-privileges`, memory/PID limits, no Docker socket mounted anywhere. |
| Supply chain (a malicious "latest" image) | Every image is pinned by **tag + sha256 digest**. You update deliberately (see below). |
| Database exposure | Postgres and Redis sit on an `internal: true` network (no internet, no LAN) and are password-protected with SCRAM. Redis is cache-only and never writes to disk. Actual and Ghostfolio can't reach each other. |
| Data at rest / loss | Actual's end-to-end encryption, full-disk encryption on the host (do this), and nightly **restic** backups (encrypted, versioned, integrity-checked). |
| Telemetry | Tailscale client log upload disabled (`TS_NO_LOGS_NO_SUPPORT`). DNS goes to Quad9, not your LAN router. |

**What still leaves the box (by design):**
- Tailscale's coordination server sees node metadata, not your traffic.
- Ghostfolio asks Yahoo Finance (default provider) for prices of the tickers you hold.
- If you enable SimpleFIN bank sync in Actual, SimpleFIN sees your transactions. CSV/OFX import avoids that entirely.
- HTTPS certificates for `budget.<tailnet>.ts.net` and `portfolio.<tailnet>.ts.net` show up in public Certificate Transparency logs. That reveals the hostnames, not the content, so keep the names boring.

## Prerequisites (host)

> **On a Mac (e.g. the Mac mini), run this stack inside a Linux VM.** Docker Desktop runs containers in its own hidden VM, so the LAN firewall (`egress-firewall.sh`) and the systemd units can't protect anything there (audit S1). An open-source option is [Lima](https://lima-vm.io):
> ```bash
> brew install lima
> limactl start --name=finance --cpus=2 --memory=4 template://ubuntu-lts
> limactl shell finance      # then follow the Linux steps below inside the VM
> ```
> The VM gets its own encrypted disk image under `~/.lima/finance`. Keep FileVault on.

A Linux box you control (mini PC, NAS, old laptop): Ubuntu Server or Debian, ideally with **full-disk encryption (LUKS)** enabled at install time.

```bash
# Docker Engine from docker.com (not the snap), plus tools the scripts use
sudo apt install -y openssl restic iproute2
# Basic host hardening
sudo apt install -y unattended-upgrades && sudo dpkg-reconfigure -plow unattended-upgrades
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow in on tailscale0 to any port 22 proto tcp   # SSH only over Tailscale (if the host itself is on the tailnet)
sudo ufw enable
# /etc/ssh/sshd_config: PasswordAuthentication no, PermitRootLogin no
```

Don't add your user to the `docker` group, because that's root-equivalent. Use `sudo docker ...`.

## Tailscale setup (once)

1. **Access controls**: merge `tailscale/policy.hujson` into your policy. Replace the email, and **remove the default allow-all rule** if it's still there.
2. **DNS**: enable MagicDNS and **HTTPS certificates**.
3. **Keys**: create two auth keys with *Reusable: off, Ephemeral: off, Pre-approved: on, Tags: `tag:finance`, Expiry: 1 day*.
4. Recommended: turn on **Tailnet Lock** (Settings → Device management), so a stolen coordination server can't add nodes to your tailnet, and **Device approval** for new user devices.

## Install

```bash
sudo git clone <this repo> /opt/automation && cd /opt/automation/finance-stack
sudo ./scripts/setup.sh              # generates secrets, asks for the 2 auth keys, starts the stack
sudo ./scripts/install-host-units.sh # firewall at boot + 5-min self-heal (+ backups once configured)
sudo ./scripts/verify.sh             # should end with "All checks passed."
```

Then open:
- `https://budget.<tailnet>.ts.net`: set a strong server password, then **Settings → Encryption → enable end-to-end encryption**. Keep that key in your password manager.
- `https://portfolio.<tailnet>.ts.net`: "Get Started" makes the first user (admin). Store the security token in your password manager, then **Admin Control → Settings → disable User Signup**.

Finally, delete the `TS_AUTHKEY_*` values from `.env`. Node state persists, so they aren't needed again.

## Backups

```bash
sudo tee backup.env >/dev/null <<'EOF'
RESTIC_REPOSITORY=/mnt/usb-backup/finance
RESTIC_PASSWORD_FILE=/root/.config/finance-restic-password
EOF
sudo chmod 600 backup.env
sudo sh -c 'umask 077; mkdir -p /root/.config; openssl rand -base64 32 > /root/.config/finance-restic-password'
sudo sh -c 'set -a; . ./backup.env; restic init'
sudo systemctl enable --now finance-backup.timer
sudo ./scripts/backup.sh   # test now
```

Keep the restic password in your password manager too. Ideally use two repositories: a local USB disk and an off-site one (a B2 or S3 bucket works: restic encrypts client-side, so the provider only sees ciphertext). Test a restore once; the steps are at the bottom of `scripts/backup.sh`.

## Real-time capture (iPhone Apple Pay)

Every Apple Pay tap is added to Actual within seconds as an **uncleared** transaction. Your Actual rules categorize it. The weekly QFX/OFX import later matches it (same amount and date) and clears it, so there are no duplicates. Purchases that never touch Apple Pay (online, swipe, subscriptions) arrive with that import.

```
iPhone tap ─▶ Shortcut ─(Tailscale/WireGuard, only your iPhone allowed)─▶ ingest (Caddy allowlist)
            ─(internal network)─▶ actual-api ─(loopback)─▶ Actual
```

### One-time server setup

1. In Actual, note the budget's **Sync ID** (*Settings → Show advanced settings*), and each card account's **ID**: open the account, and the ID is the last part of the URL (`…/accounts/<id>`).
2. In `.env`, set `BUDGET_SYNC_ID=<sync id>` and `ALLOWED_ACCOUNT_IDS=<amex id>|<cibc id>`.
3. Create a third auth key tagged `tag:finance-ingest`, and apply the updated `tailscale/policy.hujson` (it allows only your iPhone).
4. Re-run `sudo ./scripts/setup.sh` and `sudo ./scripts/verify.sh`.
5. Note `PHONE_TOKEN` from `.env`; it goes into the Shortcut. It can only add transactions to the listed accounts. It can't read, change or delete anything.

### The entry point

| | |
|---|---|
| **URL** | `https://ingest.<your-tailnet>.ts.net/v1/budgets/<BUDGET_SYNC_ID>/accounts/<ACCOUNT_ID>/transactions/import` |
| **Method** | `POST` |
| **Headers** | `X-Phone-Token: <PHONE_TOKEN>` and `Content-Type: application/json` |
| **Body** | see below |

```json
{
  "defaultCleared": false,
  "transactions": [
    {
      "date": "2026-11-28",
      "amount": -1234,
      "payee_name": "Tim Hortons",
      "notes": "Apple Pay",
      "imported_id": "applepay-20261128143005"
    }
  ]
}
```

- `amount` is in **cents** and **negative** for spending (`-1234` = $12.34 spent).
- `imported_id` must be unique per tap. A timestamp works, and if the Shortcut retries, it won't create a duplicate.

### The Shortcut (build it on the iPhone)

Shortcuts → **Automation** → **+** → **Wallet** → *When I tap*: choose **one card** → **Run Immediately**. Make one automation per card, because each card posts to its own account ID.

1. **Get Numbers from Input**: input *Shortcut Input → Amount*
2. **Calculate**: *Numbers* × `-100`, then **Round Number** (normal)
3. **Format Date**: *Current Date*, custom format `yyyy-MM-dd`, saved as *Date*
4. **Format Date**: *Current Date*, custom format `yyyyMMddHHmmss`, saved as *Stamp*
5. **Get Contents of URL**: the URL above, Method **POST**, the two headers, Request Body **JSON**:
   - `defaultCleared` → Boolean **false**
   - `transactions` → **Array** containing one **Dictionary**:
     - `date` → *Date*
     - `amount` → *Rounded Number* (Number)
     - `payee_name` → *Shortcut Input → Merchant*
     - `notes` → `Apple Pay`
     - `imported_id` → `applepay-` + *Stamp*

In the Tailscale iOS app, turn on **VPN On Demand** so the tunnel is always up. If a tap happens while it's off, nothing is lost: the weekly import picks the purchase up.

**Test it**: tap the play button on the automation, then check that the transaction appears in Actual. A `403` means the token, URL or account ID is wrong. The proxy deliberately says nothing more.

## Getting data in

- **Cards → Actual**, most private: export CSV/OFX/QFX from each card's website, then *Account → Import*. Set up rules once, and categorization becomes automatic.
- **Cards → Actual**, automatic: *Settings → Bank Sync → SimpleFIN* (about $1.50/month, read-only). That's a trade-off: SimpleFIN sees your transactions.
- **Brokerages → Ghostfolio**: *Portfolio → Activities → Import* (CSV/JSON). [Export-To-Ghostfolio](https://github.com/dickwolff/Export-To-Ghostfolio) converts many brokers' export formats. Run it locally.
- **Daily/weekly/monthly spending views**: in Actual, open *Reports → Create new custom report*, set the interval to Daily, Weekly or Monthly, and group by account, category or payee.

## Operations

```bash
sudo docker compose ps
sudo docker compose logs -f ghostfolio
sudo ./scripts/verify.sh
```

**Updating** (deliberately, e.g. monthly). Read the release notes, then for each image:

```bash
sudo docker pull ghostfolio/ghostfolio:<new-version>
sudo docker inspect --format '{{index .RepoDigests 0}}' ghostfolio/ghostfolio:<new-version>
# put "<new-version>@sha256:..." in docker-compose.yml, back up first, then:
sudo ./scripts/backup.sh && sudo docker compose up -d && sudo ./scripts/verify.sh
```

Postgres major-version bumps (17 → 18) need a dump and restore. Don't just change the tag.

**Sidecar note:** if a Tailscale container restarts, its app loses network until it's recreated. It fails closed: unreachable, not exposed. The reconcile timer runs `docker compose up -d` every 5 minutes to fix this. Run it yourself for an immediate fix.

## What was tested

In a scratch Docker environment (with stubbed Tailscale sidecars, since there was no real tailnet to join):

- all services start under the hardening (non-root, read-only, no capabilities)
- the apps answer only on loopback
- the host and peer containers can't reach the app or database ports
- Actual can't reach Postgres
- the internal network has no egress
- firewall counters confirm drops to 192.168/16, 169.254/16 and the Docker host
- pg_dump/pg_restore and the Actual data archive work

The real Tailscale sidecar was checked to start in userspace mode under the same hardening. Tailnet login, ACLs and HTTPS serve need your tailnet, so `verify.sh` covers them on your server.
