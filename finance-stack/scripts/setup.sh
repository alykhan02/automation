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
  [[ $K1 == tskey-* && $K2 == tskey-* ]] || { echo "Those don't look like Tailscale auth keys." >&2; exit 1; }
  sed -e "s|^TS_AUTHKEY_ACTUAL=.*|TS_AUTHKEY_ACTUAL=$K1|" \
      -e "s|^TS_AUTHKEY_GHOSTFOLIO=.*|TS_AUTHKEY_GHOSTFOLIO=$K2|" \
      -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(rand)|" \
      -e "s|^REDIS_PASSWORD=.*|REDIS_PASSWORD=$(rand)|" \
      -e "s|^GHOSTFOLIO_ACCESS_TOKEN_SALT=.*|GHOSTFOLIO_ACCESS_TOKEN_SALT=$(rand)|" \
      -e "s|^GHOSTFOLIO_JWT_SECRET_KEY=.*|GHOSTFOLIO_JWT_SECRET_KEY=$(rand)|" \
      .env.example > .env
  unset K1 K2
fi
chmod 600 .env

if [[ $EUID -eq 0 ]]; then
  ./scripts/egress-firewall.sh
else
  echo "Applying egress firewall (needs sudo)..."
  sudo ./scripts/egress-firewall.sh
fi

docker compose pull
docker compose up -d

cat <<'EOF'

Stack started. Next steps:
  1. Admin console > Machines: confirm "budget" and "portfolio" appear with tag:finance.
  2. Open https://budget.<your-tailnet>.ts.net    -> set a strong server password,
     then Settings > Encryption > enable end-to-end encryption.
  3. Open https://portfolio.<your-tailnet>.ts.net -> "Get Started" creates your
     (admin) account. Save the security token in your password manager, then
     Admin Control > Settings > turn OFF "User Signup".
  4. Remove the TS_AUTHKEY_* values from .env (no longer needed; node state persists).
  5. sudo ./scripts/install-host-units.sh   (firewall at boot, self-heal, backups)
  6. sudo ./scripts/verify.sh
EOF
