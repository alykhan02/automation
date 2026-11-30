#!/usr/bin/env bash
# Run on the always-on machine (Mac mini). Starts Actual Budget bound to the
# machine's Tailscale IP and publishes it over HTTPS on your tailnet.
#   ./start-on-tailnet.sh                    Actual only
#   ./start-on-tailnet.sh --with-ghostfolio  also Ghostfolio (random secrets, see below)
set -euo pipefail
cd "$(dirname "$0")"

WITH_GF=false
for a in "$@"; do
  case $a in
    --with-ghostfolio) WITH_GF=true ;;
    *) echo "usage: $0 [--with-ghostfolio]" >&2; exit 2 ;;
  esac
done

TS=${TAILSCALE_BIN:-$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)}
export BIND_IP=${BIND_IP:-$("$TS" ip -4 | head -1)}
[[ -n $BIND_IP ]] || { echo "Could not read this machine's Tailscale IP. Is Tailscale connected?" >&2; exit 1; }
echo "Binding to tailnet IP $BIND_IP"

DC=(docker compose -f docker-compose.tailnet.yml)
ENVF=.env.tailnet
GF_SERVICES=(ghostfolio postgres redis)
gf_volume_exists() { docker volume inspect finance-trial_ghostfolio-db >/dev/null 2>&1; }
wait_healthy() {
  for _ in $(seq 1 40); do
    [[ $("${DC[@]}" ps --format '{{.Health}}' "$1" 2>/dev/null) == healthy ]] && return 0
    sleep 2
  done
  echo "$1 did not become healthy" >&2; return 1
}

# ---- Ghostfolio secrets (only when asked for) ----
if $WITH_GF; then
  command -v openssl >/dev/null || { echo "openssl required" >&2; exit 1; }
  if [[ ! -f $ENVF ]]; then
    ( umask 077
      rand() { openssl rand -hex 32; }
      # An existing install already hashed its users' access tokens with the old
      # public salt; changing it would lock them out, so keep it in that case
      # (a salt is not a secret; the JWT key and passwords below are).
      if gf_volume_exists; then SALT=trial-only-not-secret; else SALT=$(rand); fi
      cat > $ENVF <<EOT
ACCESS_TOKEN_SALT=$SALT
JWT_SECRET_KEY=$(rand)
POSTGRES_PASSWORD=$(rand)
REDIS_PASSWORD=$(rand)
EOT
    )
    chmod 600 $ENVF
    echo "Generated $ENVF with random secrets (mode 600; never commit it)."
    ROTATE_DB=false; gf_volume_exists && ROTATE_DB=true
  fi
fi

if [[ -f $ENVF ]]; then DC+=(--env-file "$ENVF"); fi

if $WITH_GF; then
  DC+=(--profile ghostfolio)
  if [[ ${ROTATE_DB:-false} == true ]]; then
    # Existing database still has the old password; change it before Ghostfolio restarts.
    echo "Existing Ghostfolio data found: rotating its database password (your data is kept)."
    "${DC[@]}" up -d postgres
    wait_healthy postgres
    set -a; . "./$ENVF"; set +a
    "${DC[@]}" exec -T postgres psql -U ghostfolio -d ghostfolio -v ON_ERROR_STOP=1 \
      -c "ALTER USER ghostfolio PASSWORD '$POSTGRES_PASSWORD'" >/dev/null
  fi
else
  # Not asked for: make sure no Ghostfolio is left running with old, publicly known
  # secrets. `stop` keeps the data volumes.
  for s in "${GF_SERVICES[@]}"; do
    docker stop "finance-trial-$s-1" >/dev/null 2>&1 && echo "Stopped $s (data kept; start it again with --with-ghostfolio)" || true
  done
fi

"${DC[@]}" up -d --remove-orphans

# Actual needs HTTPS (browsers block its engine on plain http), so front it with tailscale serve.
"$TS" serve --bg --https=443 "http://$BIND_IP:5006" >/dev/null || echo "(enable HTTPS certificates in the Tailscale admin console > DNS, then re-run)"
if $WITH_GF; then "$TS" serve --bg --https=8443 "http://$BIND_IP:3333" >/dev/null || true; fi

echo
echo "Actual Budget:"
"$TS" serve status | grep -E "^https://" | head -2
if $WITH_GF; then echo "Ghostfolio:   https://<same-name>:8443  (or http://$BIND_IP:3333)"; fi
echo
echo "Stop (keeps data):  ${DC[*]} stop"
echo "Stop and WIPE all:  $TS serve reset && ${DC[*]} down -v"
