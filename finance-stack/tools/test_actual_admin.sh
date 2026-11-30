#!/usr/bin/env bash
# End-to-end test for actual_admin.py against a throwaway Actual + actual-http-api in Docker.
# FAKE data only. Everything listens on 127.0.0.1 and is removed afterwards (KEEP=1 keeps it).
#
#   ./test_actual_admin.sh
#
# Env overrides: TEST_PROJECT (agent3test), TEST_ACTUAL_PORT (18006), TEST_API_PORT (18007),
# TEST_API_IMAGE (default finance/actual-http-api:4821217d if present, else built from
# ../vendor/actual-http-api as agent3test/actual-http-api:test; FORCE_BUILD=1 forces that).
set -euo pipefail
cd "$(dirname "$0")"
HERE=$PWD

export TEST_PROJECT=${TEST_PROJECT:-agent3test}
export TEST_ACTUAL_PORT=${TEST_ACTUAL_PORT:-18006}
export TEST_API_PORT=${TEST_API_PORT:-18007}
export TEST_API_KEY=test-api-key-not-secret
export TEST_ACTUAL_PASSWORD=test-password-not-secret
DC=(docker compose -p "$TEST_PROJECT" -f "$HERE/test/docker-compose.yml")

docker info >/dev/null 2>&1 || { echo "Docker daemon not reachable" >&2; exit 1; }

if [[ -z ${TEST_API_IMAGE:-} ]]; then
  if [[ ${FORCE_BUILD:-0} != 1 ]] && docker image inspect finance/actual-http-api:4821217d >/dev/null 2>&1; then
    TEST_API_IMAGE=finance/actual-http-api:4821217d
  else
    TEST_API_IMAGE=agent3test/actual-http-api:test
    if ! docker image inspect "$TEST_API_IMAGE" >/dev/null 2>&1; then
      echo "Building $TEST_API_IMAGE from ../vendor/actual-http-api (npm ci runs on the host)"
      BUILD=$(mktemp -d)
      V=$HERE/../vendor/actual-http-api
      cp -r "$V/src" "$V/package.json" "$V/package-lock.json" "$V/server.js" "$V/entrypoint.sh" "$BUILD/"
      (cd "$BUILD" && npm ci --omit=dev --ignore-scripts --no-audit --no-fund >/dev/null)
      # Runtime stage of Dockerfile.pinned (everything after its 2nd FROM), node_modules from the host.
      awk '/^FROM /{n++} n==2' "$V/Dockerfile.pinned" \
        | sed 's|^COPY --from=build /usr/src/app/node_modules ./node_modules|COPY node_modules ./node_modules|' > "$BUILD/Dockerfile"
      docker build -q -t "$TEST_API_IMAGE" "$BUILD" >/dev/null
      rm -rf "$BUILD"
    fi
  fi
fi
export TEST_API_IMAGE
echo "Using API image $TEST_API_IMAGE"

cleanup() {
  if [[ ${KEEP:-0} == 1 ]]; then echo "KEEP=1: leaving project $TEST_PROJECT running"; return; fi
  "${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT
"${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
"${DC[@]}" up -d >/dev/null 2>&1

wait_for() { for _ in $(seq 1 60); do curl -s -o /dev/null "$1" && return 0; sleep 1; done; echo "timeout waiting for $1" >&2; return 1; }
wait_for "http://127.0.0.1:$TEST_ACTUAL_PORT/info"
curl -sf -X POST -H 'Content-Type: application/json' -d "{\"password\":\"$TEST_ACTUAL_PASSWORD\"}" \
  "http://127.0.0.1:$TEST_ACTUAL_PORT/account/bootstrap" >/dev/null
wait_for "http://127.0.0.1:$TEST_API_PORT/v1/budgets/none/accounts"

SYNC_ID=$("${DC[@]}" exec -T api node seed.js 2>/dev/null | tail -1 | python3 -c 'import json,sys; print(json.load(sys.stdin)["syncId"])')
echo "Seeded fake budget, sync id $SYNC_ID"

export ACTUAL_API_URL="http://127.0.0.1:$TEST_API_PORT" ACTUAL_HTTP_API_KEY=$TEST_API_KEY BUDGET_SYNC_ID=$SYNC_ID
python3 "$HERE/test/check.py"
