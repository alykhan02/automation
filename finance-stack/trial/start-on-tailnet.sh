#!/usr/bin/env bash
# Run on the always-on machine (Mac mini). Starts Actual Budget on loopback and
# publishes it over HTTPS on your tailnet with `tailscale serve`.
#   ./start-on-tailnet.sh                    Actual only
#   ./start-on-tailnet.sh --with-ghostfolio  also Ghostfolio (random secrets, see below)
#   ./start-on-tailnet.sh --with-ingest      also the iPhone Apple Pay ingest endpoint
#   ./start-on-tailnet.sh --list-accounts    print budget sync IDs and account IDs, then exit
# --with-ghostfolio and --with-ingest can be combined.
set -euo pipefail
cd "$(dirname "$0")"

USAGE="usage: $0 [--with-ghostfolio] [--with-ingest] | --list-accounts"
WITH_GF=false WITH_INGEST=false LIST_ACCOUNTS=false
for a in "$@"; do
  case $a in
    --with-ghostfolio) WITH_GF=true ;;
    --with-ingest) WITH_INGEST=true ;;
    --list-accounts) LIST_ACCOUNTS=true ;;
    *) echo "$USAGE" >&2; exit 2 ;;
  esac
done
if $LIST_ACCOUNTS && { $WITH_GF || $WITH_INGEST; }; then echo "$USAGE" >&2; exit 2; fi

TS=${TAILSCALE_BIN:-$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)}
TS_IP=$("$TS" ip -4 2>/dev/null | head -1)
[[ -n $TS_IP ]] || { echo "Could not read this machine's Tailscale IP. Is Tailscale connected?" >&2; exit 1; }
echo "Tailscale is up ($TS_IP). Apps listen on 127.0.0.1 and are published over HTTPS."

# COMPOSE_PROJECT_NAME (if set) overrides `name:` in the compose file; container
# and volume names below follow it.
PROJECT=${COMPOSE_PROJECT_NAME:-finance-trial}
# A COMPOSE_FILE you set (e.g. with an override file) is honoured.
if [[ -n ${COMPOSE_FILE:-} ]]; then DC=(docker compose); else DC=(docker compose -f docker-compose.tailnet.yml); fi
ENVF=.env.tailnet
PWF=secrets/actual_password
SUGGESTED_SYNC_ID=4b9046b1-7fbc-4624-bf17-87b7a524a6b4
GF_SERVICES=(ghostfolio postgres redis)
INGEST_SERVICES=(ingest actual-api)
gf_volume_exists() { docker volume inspect "${PROJECT}_ghostfolio-db" >/dev/null 2>&1; }
wait_healthy() {
  for _ in $(seq 1 40); do
    [[ $("${DC[@]}" ps --format '{{.Health}}' "$1" 2>/dev/null) == healthy ]] && return 0
    sleep 2
  done
  echo "$1 did not become healthy" >&2; return 1
}
# Read KEY from .env.tailnet without sourcing it (values like a|b are not shell-safe).
envget() {
  [[ -f $ENVF ]] || return 0
  local v; v=$(grep -E "^$1=" "$ENVF" | tail -1 | cut -d= -f2-) || true
  v=${v%\"}; v=${v#\"}; v=${v%\'}; v=${v#\'}
  printf '%s' "$v"
}
has_key() { [[ -f $ENVF ]] && grep -qE "^$1=" "$ENVF"; }
# Append KEY=VALUE only if KEY isn't in .env.tailnet yet; existing values are never changed.
NEWKEYS=()
ensure_key() {
  has_key "$1" && return 0
  ( umask 077; printf '%s=%s\n' "$1" "$2" >> "$ENVF" )
  NEWKEYS+=("$1")
}
rand() { openssl rand -hex 32; }
need_openssl() { command -v openssl >/dev/null || { echo "openssl required" >&2; exit 1; }; }

pw_help() {
  cat <<EOT
  Create the Actual password file (the password you log in to Actual with):
    cd "$PWD"
    zsh (macOS default):
      mkdir -p secrets && chmod 700 secrets && read -rs "?Actual password: " P && printf %s "\$P" > secrets/actual_password && chmod 600 secrets/actual_password; unset P
    bash:
      mkdir -p secrets && chmod 700 secrets && read -rsp "Actual password: " P && printf %s "\$P" > secrets/actual_password && chmod 600 secrets/actual_password; unset P; echo
EOT
}

# ---- Ghostfolio secrets (only when asked for) ----
if $WITH_GF; then
  need_openssl
  # An existing install already hashed its users' access tokens with the old
  # public salt; changing it would lock them out, so keep it in that case
  # (a salt is not a secret; the JWT key and passwords below are).
  if gf_volume_exists; then SALT=trial-only-not-secret; else SALT=$(rand); fi
  ROTATE_DB=false
  if ! has_key POSTGRES_PASSWORD && gf_volume_exists; then ROTATE_DB=true; fi
  ensure_key ACCESS_TOKEN_SALT "$SALT"
  ensure_key JWT_SECRET_KEY "$(rand)"
  ensure_key POSTGRES_PASSWORD "$(rand)"
  ensure_key REDIS_PASSWORD "$(rand)"
fi

# ---- Ingest secrets and settings (only when asked for) ----
INGEST_READY=false
if $WITH_INGEST || $LIST_ACCOUNTS; then
  need_openssl
  ensure_key PHONE_TOKEN "$(rand)"
  ensure_key ACTUAL_HTTP_API_KEY "$(rand)"
fi
if [[ -f $ENVF ]]; then chmod 600 "$ENVF"; fi
if ((${#NEWKEYS[@]})); then
  echo "Added to $ENVF (mode 600; never commit it): ${NEWKEYS[*]}"
fi

if $WITH_INGEST || $LIST_ACCOUNTS; then
  MISSING=()
  if [[ ! -s $PWF ]]; then MISSING+=(password); fi
  if $WITH_INGEST; then
    [[ -n $(envget BUDGET_SYNC_ID) ]] || MISSING+=(sync)
    [[ -n $(envget ALLOWED_ACCOUNT_IDS) ]] || MISSING+=(accounts)
  fi
  if ((${#MISSING[@]})); then
    echo
    echo "Ingest is not configured yet, so it is not started. To do:"
    for m in "${MISSING[@]}"; do
      case $m in
        password) pw_help ;;
        sync) echo "  Add your budget's Sync ID (Actual: Settings > Show advanced settings) to $PWD/$ENVF, e.g.:"
              echo "    echo 'BUDGET_SYNC_ID=$SUGGESTED_SYNC_ID' >> \"$PWD/$ENVF\"" ;;
        accounts) echo "  Add the card account IDs the phone may import into (|-separated) to $PWD/$ENVF, e.g.:"
                  echo "    echo 'ALLOWED_ACCOUNT_IDS=<amex-account-id>|<visa-account-id>' >> \"$PWD/$ENVF\""
                  echo "  (./start-on-tailnet.sh --list-accounts prints the IDs; it needs only the password file)" ;;
      esac
    done
    echo "  If the budget uses end-to-end encryption, also add BUDGET_ENCRYPTION_PASSWORD=... to $ENVF."
    echo "  Then re-run: $0 $*"
    echo
    if $LIST_ACCOUNTS; then exit 1; fi
  else
    INGEST_READY=true
  fi
  if [[ -s $PWF && $(uname -s) == Linux ]]; then
    # Docker Desktop (macOS) lets the container read a mode-600 file; Linux needs
    # the container's group (1000) to be able to read it.
    chgrp 1000 "$PWF" 2>/dev/null && chmod 440 "$PWF" || echo "(make $PWF readable by gid 1000: sudo chgrp 1000 $PWF && sudo chmod 440 $PWF)"
  fi
fi

if [[ -f $ENVF ]]; then DC+=(--env-file "$ENVF"); fi
DC0=("${DC[@]}")

# ---- --list-accounts: start Actual + actual-api only, print IDs, exit ----
if $LIST_ACCOUNTS; then
  command -v curl >/dev/null || { echo "curl required" >&2; exit 1; }
  "${DC[@]}" up -d actual actual-api
  KEY=$(envget ACTUAL_HTTP_API_KEY)
  hdrs() {
    printf 'X-Api-Key: %s\n' "$KEY"
    local e; e=$(envget BUDGET_ENCRYPTION_PASSWORD)
    if [[ -n $e ]]; then printf 'Budget-Encryption-Password: %s\n' "$e"; fi
  }
  APIADDR=$("${DC[@]}" port actual-api 5007 2>/dev/null | head -1); APIADDR=${APIADDR:-127.0.0.1:5007}
  api() { curl -sS --max-time 120 -H @<(hdrs) "http://$APIADDR/v1$1"; }
  for _ in $(seq 1 60); do
    curl -s -o /dev/null --max-time 2 "http://$APIADDR/" && break
    sleep 1
  done
  BUDGETS=$(api /budgets) || { echo "actual-api did not answer on $APIADDR" >&2; exit 1; }
  SYNC=$(envget BUDGET_SYNC_ID)
  # Format with node inside the actual-api image, so the host needs no jq/python.
  fmt() { "${DC[@]}" exec -T actual-api node -e "$1"; }
  IDS=$(printf '%s' "$BUDGETS" | fmt '
    let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{
      let j; try{j=JSON.parse(s)}catch(e){console.error("Unexpected answer: "+s);process.exit(1)}
      if(!Array.isArray(j.data)){console.error("Error: "+s);process.exit(1)}
      const seen=new Set();
      for(const b of j.data){ if(b.groupId&&!seen.has(b.groupId)){seen.add(b.groupId);console.log(b.groupId+"\t"+(b.name||""))} }
    })') || exit 1
  [[ -n $IDS ]] || { echo "No budgets found on the Actual server." >&2; exit 1; }
  echo
  while IFS=$'\t' read -r gid name; do
    if [[ -n $SYNC && $gid != "$SYNC" ]]; then
      echo "Budget \"$name\"  sync id: $gid  (not BUDGET_SYNC_ID in $ENVF; skipped)"; continue
    fi
    echo "Budget \"$name\"  sync id: $gid"
    api "/budgets/$gid/accounts" | fmt '
      let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{
        let j; try{j=JSON.parse(s)}catch(e){console.log("  (could not read accounts: "+s+")");return}
        if(!Array.isArray(j.data)){console.log("  (could not read accounts: "+s+")");return}
        for(const a of j.data){
          const f=[a.closed?"closed":"",a.offbudget?"offbudget":""].filter(Boolean).join(",");
          console.log("  "+(a.name||"").padEnd(30)+" "+a.id+(f?"  ["+f+"]":""));
        }
      })' || true
  done <<<"$IDS"
  echo
  echo "Next: put BUDGET_SYNC_ID=<sync id> and ALLOWED_ACCOUNT_IDS=<id>|<id> (card accounts only)"
  echo "in $PWD/$ENVF, then run: $0 --with-ingest"
  exit 0
fi

if $WITH_GF; then
  DC+=(--profile ghostfolio)
  if [[ ${ROTATE_DB:-false} == true ]]; then
    # Existing database still has the old password; change it before Ghostfolio restarts.
    echo "Existing Ghostfolio data found: rotating its database password (your data is kept)."
    "${DC[@]}" up -d postgres
    wait_healthy postgres
    PGPW=$(envget POSTGRES_PASSWORD)
    "${DC[@]}" exec -T postgres psql -U ghostfolio -d ghostfolio -v ON_ERROR_STOP=1 \
      -c "ALTER USER ghostfolio PASSWORD '$PGPW'" >/dev/null
  fi
else
  # Not asked for: make sure no Ghostfolio is left running with old, publicly known
  # secrets. `stop` keeps the data volumes.
  for s in "${GF_SERVICES[@]}"; do
    docker stop "$PROJECT-$s-1" >/dev/null 2>&1 && echo "Stopped $s (data kept; start it again with --with-ghostfolio)" || true
  done
fi

if $INGEST_READY; then
  DC+=(--profile ingest)
else
  # Not asked for (or not configured): stop any ingest left running. Data kept.
  for s in "${INGEST_SERVICES[@]}"; do
    docker stop "$PROJECT-$s-1" >/dev/null 2>&1 && echo "Stopped $s (data kept; start it again with --with-ingest)" || true
  done
fi

"${DC[@]}" up -d --remove-orphans

# Actual needs HTTPS (browsers block its engine on plain http), so front it with tailscale serve.
# Only ports 443, 8443 and 8445 are set; any other `tailscale serve` routes are left alone.
"$TS" serve --bg --https=443 "http://127.0.0.1:5006" >/dev/null || echo "(enable HTTPS certificates in the Tailscale admin console > DNS, then re-run)"
if $WITH_GF; then "$TS" serve --bg --https=8443 "http://127.0.0.1:3333" >/dev/null || true; fi
if $INGEST_READY; then "$TS" serve --bg --https=8445 "http://127.0.0.1:8088" >/dev/null || true; fi

echo
BASE=$("$TS" serve status 2>/dev/null | grep -oE "^https://[^ :]+" | head -1)
BASE=${BASE:-https://<this-machine>.<tailnet>.ts.net}
echo "Actual Budget:  $BASE"
if $WITH_GF; then echo "Ghostfolio:     $BASE:8443"; fi
if $INGEST_READY; then
  echo "Apple Pay ingest (POST, header X-Phone-Token: <PHONE_TOKEN from $ENVF>, Content-Type: application/json):"
  echo "  $BASE:8445/v1/budgets/$(envget BUDGET_SYNC_ID)/accounts/<account-id>/transactions/import"
  echo "  <account-id> must be one of ALLOWED_ACCOUNT_IDS. Show the token with: grep ^PHONE_TOKEN= $PWD/$ENVF"
fi
echo
echo "Stop (keeps data):  ${DC[*]} stop"
# Turn off only our routes (443/8443/8445); `serve reset` would also drop unrelated ones.
echo "Stop and WIPE all:  $TS serve --https=443 off; $TS serve --https=8443 off; $TS serve --https=8445 off; ${DC0[*]} --profile ghostfolio --profile ingest down -v"
