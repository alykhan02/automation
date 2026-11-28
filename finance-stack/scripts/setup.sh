#!/usr/bin/env bash
# First-time setup: generates secrets into .env (mode 600), asks for the two
# one-time Tailscale auth keys without echoing them, then starts the stack.
set -euo pipefail
cd "$(dirname "$0")/.."

umask 077
command -v docker >/dev/null || { echo "Install Docker Engine first." >&2; exit 1; }
docker compose version >/dev/null || { echo "Docker Compose v2 plugin required." >&2; exit 1; }
command -v openssl >/dev/null || { echo "openssl required." >&2; exit 1; }

if [[ -f .env ]]; then
  echo ".env already exists; leaving it alone. Delete it to regenerate secrets."
else
  rand() { openssl rand -hex 32; }
  read -rsp "Tailscale auth key for Actual (tskey-auth-...): " K1; echo
  read -rsp "Tailscale auth key for Ghostfolio (tskey-auth-...): " K2; echo
  read -rsp "Tailscale auth key for ingest (tag:finance-ingest, tskey-auth-...): " K3; echo
  [[ $K1 == tskey-* && $K2 == tskey-* && $K3 == tskey-* ]] || { echo "Those don't look like Tailscale auth keys." >&2; exit 1; }
  sed -e "s|^TS_AUTHKEY_ACTUAL=.*|TS_AUTHKEY_ACTUAL=$K1|" \
      -e "s|^TS_AUTHKEY_GHOSTFOLIO=.*|TS_AUTHKEY_GHOSTFOLIO=$K2|" \
      -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(rand)|" \
      -e "s|^REDIS_PASSWORD=.*|REDIS_PASSWORD=$(rand)|" \
      -e "s|^GHOSTFOLIO_ACCESS_TOKEN_SALT=.*|GHOSTFOLIO_ACCESS_TOKEN_SALT=$(rand)|" \
      -e "s|^GHOSTFOLIO_JWT_SECRET_KEY=.*|GHOSTFOLIO_JWT_SECRET_KEY=$(rand)|" \
      -e "s|^TS_AUTHKEY_INGEST=.*|TS_AUTHKEY_INGEST=$K3|" \
      -e "s|^PHONE_TOKEN=.*|PHONE_TOKEN=$(rand)|" \
      -e "s|^ACTUAL_HTTP_API_KEY=.*|ACTUAL_HTTP_API_KEY=$(rand)|" \
      .env.example > .env
  unset K1 K2 K3
fi
chmod 600 .env

# Actual server password for the ingest API (read from a file, not an env var).
mkdir -p secrets && chmod 700 secrets
if [[ ! -s secrets/actual_password ]]; then
  read -rsp "Actual server password (leave blank on the very first run, before you've set one in the UI): " AP; echo
  [[ -n $AP ]] && printf '%s' "$AP" > secrets/actual_password
  unset AP
fi
if [[ -s secrets/actual_password ]]; then
  # readable by the actual-api container user (uid 1000) only
  chown 0:1000 secrets/actual_password 2>/dev/null || true
  chmod 440 secrets/actual_password
fi

if ! grep -qE '^BUDGET_SYNC_ID=.+' .env || ! grep -qE '^ALLOWED_ACCOUNT_IDS=.+' .env || [[ ! -s secrets/actual_password ]]; then
  echo
  echo "BUDGET_SYNC_ID / ALLOWED_ACCOUNT_IDS / the Actual password aren't set yet. Ingest stays down until they are."
  echo "  Starting Actual + Ghostfolio only; fill them in .env after creating your budget, then re-run."
  ONLY="ts-actual actual ts-ghostfolio ghostfolio postgres redis"
fi

if [[ $EUID -eq 0 ]]; then
  ./scripts/egress-firewall.sh
else
  echo "Applying egress firewall (needs sudo)..."
  sudo ./scripts/egress-firewall.sh
fi

if [[ -n ${ONLY:-} ]]; then
  # placeholders so compose can parse the file; ingest services are not started
  export BUDGET_SYNC_ID=${BUDGET_SYNC_ID:-unset} ALLOWED_ACCOUNT_IDS=${ALLOWED_ACCOUNT_IDS:-unset}
  docker compose pull --ignore-buildable $ONLY
  docker compose up -d $ONLY
else
  docker compose pull --ignore-buildable
  docker compose build actual-api
  docker compose up -d
fi

cat <<'EOF'

Stack started. Next steps:
  1. Admin console > Machines: confirm "budget" and "portfolio" appear with tag:finance.
  2. Open https://budget.<your-tailnet>.ts.net    -> set a strong server password,
     then Settings > Encryption > enable end-to-end encryption.
  3. Open https://portfolio.<your-tailnet>.ts.net -> "Get Started" creates your
     (admin) account. Save the security token in your password manager, then
     Admin Control > Settings > turn OFF "User Signup".
  4. Real-time ingest: put BUDGET_SYNC_ID and ALLOWED_ACCOUNT_IDS in .env, re-run this
     script, then build the iPhone Shortcut (README > "Real-time capture").
  5. Remove the TS_AUTHKEY_* values from .env (no longer needed; node state persists).
  6. sudo ./scripts/install-host-units.sh   (firewall at boot, self-heal, backups)
  7. sudo ./scripts/verify.sh
EOF
