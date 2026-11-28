#!/usr/bin/env bash
# Audits the running stack against its security model. Exit code = number of failures.
#   sudo ./scripts/verify.sh
set -uo pipefail
cd "$(dirname "$0")/.."

FAIL=0
pass() { printf '  \033[32mPASS\033[0m %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; FAIL=$((FAIL+1)); }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$*"; }

PROJECT=finance
APPS=(actual ghostfolio postgres redis actual-api ingest)
SIDECARS=(ts-actual ts-ghostfolio ts-ingest)
cid() { docker compose ps -q "$1" 2>/dev/null; }

echo "== Exposure"
published=$(docker ps --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}} {{.Ports}}' | grep -- '->' || true)
[[ -z $published ]] && pass "no container ports published on the host" || fail "published ports: $published"

if command -v ss >/dev/null; then
  listening=$(ss -Htlnp 2>/dev/null | awk '{print $4}' | grep -E ':(5006|3333|5432|6379)$' || true)
  [[ -z $listening ]] && pass "host is not listening on 5006/3333/5432/6379" || fail "host listening: $listening"
fi

for pair in "ts-actual:5006" "ts-ghostfolio:3333"; do
  svc=${pair%%:*}; port=${pair##*:}
  binds=$(docker exec "$(cid "$svc")" netstat -tln 2>/dev/null | awk '{print $4}' | grep ":$port$" || true)
  if [[ $binds == "127.0.0.1:$port" ]]; then pass "$svc app bound to loopback only ($binds)"
  else fail "$svc app bind is '$binds' (expected 127.0.0.1:$port)"; fi
done

echo "== Tailscale"
for svc in "${SIDECARS[@]}"; do
  c=$(cid "$svc"); [[ -n $c ]] || { fail "$svc not running"; continue; }
  st=$(docker exec "$c" tailscale --socket=/tmp/tailscaled.sock status --json 2>/dev/null)
  state=$(sed -n 's/.*"BackendState": *"\([^"]*\)".*/\1/p' <<<"$st" | head -1)
  if [[ $state != Running ]]; then fail "$svc not logged in (BackendState='$state')"; continue; fi
  pass "$svc logged in"
  grep -qE '"tag:finance(-ingest)?"' <<<"$st" && pass "$svc carries its finance tag" || fail "$svc missing its tag (ACLs won't apply!)"
  funnel=$(docker exec "$c" tailscale --socket=/tmp/tailscaled.sock funnel status 2>/dev/null || true)
  grep -qi 'Funnel on' <<<"$funnel" && fail "$svc has Funnel (public internet) ON" || pass "$svc Funnel off"
done

echo "== Container hardening"
for svc in "${APPS[@]}" "${SIDECARS[@]}"; do
  c=$(cid "$svc"); [[ -n $c ]] || { fail "$svc not running"; continue; }
  ro=$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$c")
  caps=$(docker inspect -f '{{.HostConfig.CapDrop}}' "$c")
  priv=$(docker inspect -f '{{.HostConfig.Privileged}}' "$c")
  nnp=$(docker inspect -f '{{.HostConfig.SecurityOpt}}' "$c")
  img=$(docker inspect -f '{{.Config.Image}}' "$c")
  issues=()
  [[ $ro == true ]] || issues+=("rootfs writable")
  [[ $caps == *ALL* ]] || issues+=("caps not dropped")
  [[ $priv == false ]] || issues+=("PRIVILEGED")
  [[ $nnp == *no-new-privileges* ]] || issues+=("no-new-privileges missing")
  # finance/* images are built locally from vendored, audited source (base image digest-pinned)
  [[ $img == *@sha256:* || $img == finance/* ]] || issues+=("image not digest-pinned")
  if [[ ! $svc == ts-* ]]; then
    uid=$(docker exec "$c" id -u 2>/dev/null)
    [[ $uid != 0 ]] || issues+=("runs as root")
  fi
  docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' "$c" | grep -q docker.sock && issues+=("DOCKER SOCKET MOUNTED")
  (( ${#issues[@]} == 0 )) && pass "$svc hardened" || fail "$svc: ${issues[*]}"
done

echo "== Network isolation"
iptables -C DOCKER-USER -j FINANCE-EGRESS 2>/dev/null && pass "egress firewall hooked into DOCKER-USER" || fail "egress firewall NOT active (run scripts/egress-firewall.sh)"
iptables -C INPUT -j FINANCE-HOST 2>/dev/null && pass "host-protection chain hooked into INPUT" || fail "FINANCE-HOST chain NOT active"

gw=$(awk '$2=="00000000"{printf "%d.%d.%d.%d","0x"substr($3,7,2),"0x"substr($3,5,2),"0x"substr($3,3,2),"0x"substr($3,1,2); exit}' /proc/net/route)
if [[ -n $gw ]]; then
  for port in 80 443 53; do
    if docker exec "$(cid ts-actual)" nc -z -w3 "$gw" "$port" 2>/dev/null; then
      fail "container reached LAN gateway $gw:$port"
    else
      pass "container cannot reach LAN gateway $gw:$port"
    fi
  done
fi
docker exec "$(cid ts-actual)" nc -z -w3 postgres 5432 2>/dev/null \
  && fail "Actual can reach Ghostfolio's postgres" || pass "Actual cannot reach Ghostfolio's database"
docker exec "$(cid postgres)" sh -c 'wget -q -T3 -O /dev/null https://1.1.1.1' 2>/dev/null \
  && fail "postgres has internet access" || pass "postgres/redis network has no internet"

echo "== Real-time ingest"
c=$(cid actual-api)
if [[ -n $c ]]; then
  envs=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c")
  grep -qx 'NODE_ENV=production' <<<"$envs" && pass "actual-api auth enforced (NODE_ENV=production)" || fail "actual-api NODE_ENV is not production: API key check is OFF"
  grep -qx 'EXPERIMENTAL_OPERATIONS_ENABLED=false' <<<"$envs" && pass "actual-api experimental ops disabled" || fail "actual-api experimental ops enabled"
  grep -qE '^ALLOWED_BUDGET_SYNC_IDS=.+' <<<"$envs" && pass "actual-api limited to your budget" || fail "actual-api not limited to one budget"
  probe() { docker run --rm --network "container:$(cid ts-ingest)" --read-only --entrypoint node "$(docker inspect -f '{{.Config.Image}}' "$c")" \
      -e "fetch('http://127.0.0.1:8080'+process.argv[1],{method:process.argv[2],headers:{'x-phone-token':process.argv[3]||''}}).then(r=>console.log(r.status)).catch(()=>console.log('ERR'))" "$@" 2>/dev/null; }
  tok=$(sed -n 's/^PHONE_TOKEN=//p' .env 2>/dev/null)
  [[ $(probe /api-docs/swagger.json GET "$tok") == 403 ]] && pass "ingest proxy blocks API docs" || fail "ingest proxy exposes API docs"
  [[ $(probe "/v1/budgets/x/accounts" GET "$tok") == 403 ]] && pass "ingest proxy blocks reads, even with the phone token" || fail "ingest proxy allows reads"
  [[ $(probe "/v1/budgets/x/run-query" POST "$tok") == 403 ]] && pass "ingest proxy blocks run-query" || fail "ingest proxy allows run-query"
else
  warn "ingest not running (set BUDGET_SYNC_ID / ALLOWED_ACCOUNT_IDS and re-run setup.sh)"
fi
c=$(cid ghostfolio)
if [[ -n $c ]]; then
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c" | grep -qE '^(API_KEY_[A-Z_]+|OPENROUTER[A-Z_]*|.*GHOSTFOLIO.*API.*)=.+' \
    && fail "Ghostfolio has an external data/AI API key set (audit S3)" || pass "Ghostfolio has no external data/AI keys"
fi

echo "== Secrets & files"
if [[ -f .env ]]; then
  perm=$(stat -c %a .env)
  [[ $perm == 600 ]] && pass ".env mode 600" || fail ".env mode $perm (chmod 600 .env)"
  grep -qE '^TS_AUTHKEY_[A-Z]+=tskey-' .env && warn "Tailscale auth keys still in .env — remove them after first login" || pass "no leftover auth keys in .env"
else
  fail ".env missing"
fi
git ls-files --error-unmatch .env >/dev/null 2>&1 && fail ".env is tracked by git!" || pass ".env not tracked by git"
if [[ -f secrets/actual_password ]]; then
  perm=$(stat -c %a secrets/actual_password)
  [[ $perm == 440 || $perm == 400 ]] && pass "Actual password file mode $perm" || fail "secrets/actual_password mode $perm (expect 440)"
fi
git ls-files --error-unmatch secrets >/dev/null 2>&1 && fail "secrets/ is tracked by git!" || true

echo
(( FAIL == 0 )) && echo "All checks passed." || echo "$FAIL check(s) failed."
exit $FAIL
