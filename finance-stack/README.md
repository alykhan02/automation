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

## Just want to try it first?

`trial/docker-compose.yml` runs both apps on your laptop with throwaway data. You need Docker Desktop and nothing else:

```bash
cd finance-stack/trial && docker compose up -d
# Actual:     http://localhost:5006
# Ghostfolio: http://localhost:3333
docker compose down -v   # wipe everything when done
```

The trial binds to `127.0.0.1` only and uses dummy secrets. Use fake or sample data, not your real accounts.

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
