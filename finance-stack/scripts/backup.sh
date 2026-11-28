#!/usr/bin/env bash
# Encrypted, versioned backups with restic (https://restic.net).
#
# Config lives in backup.env (gitignored, mode 600), e.g.:
#   RESTIC_REPOSITORY=/mnt/usb-backup/finance          # or sftp:/s3:/b2:/rest: URL
#   RESTIC_PASSWORD_FILE=/root/.config/finance-restic-password
#   # plus any provider credentials restic needs (AWS_ACCESS_KEY_ID, B2_ACCOUNT_ID, ...)
#
# One-time: restic init   (with the same env loaded)
# Keep a copy of the restic password OFF this server (password manager) —
# without it the backups are unrecoverable, by design.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077

[[ -f backup.env ]] || { echo "create backup.env first (see header of this script)" >&2; exit 1; }
set -a; . ./backup.env; set +a
command -v restic >/dev/null || { echo "install restic" >&2; exit 1; }

STAGE=$(pwd)/backup-staging
rm -rf "$STAGE"; mkdir -m 700 "$STAGE"
cleanup() { docker compose start actual >/dev/null 2>&1 || true; rm -rf "$STAGE"; }
trap cleanup EXIT

# 1. Ghostfolio: logical dump (consistent while running)
docker compose exec -T postgres pg_dump -U ghostfolio -d ghostfolio --format=custom > "$STAGE/ghostfolio.pgdump"

# 2. Actual: stop for a few seconds so the SQLite files are consistent
ACTUAL_IMAGE=$(docker compose config --images | grep actual-server)
docker compose stop actual >/dev/null
docker run --rm --network none --read-only --cap-drop ALL --user 1001:1001 \
  -v finance_actual-data:/data:ro "$ACTUAL_IMAGE" tar -C /data -cf - . > "$STAGE/actual-data.tar"
docker compose start actual >/dev/null

# 3. Encrypt + upload, then apply retention
restic backup --host finance --tag finance "$STAGE"
restic forget --host finance --tag finance --keep-daily 7 --keep-weekly 5 --keep-monthly 12 --prune
# Verify a sample of the actual data each run
restic check --read-data-subset=5%

echo "backup ok"

# Restore (outline):
#   restic restore latest --target /tmp/restore
#   docker compose exec -T postgres pg_restore -U ghostfolio -d ghostfolio --clean < .../ghostfolio.pgdump
#   docker compose stop actual
#   docker run --rm -i -v finance_actual-data:/data --user 1001:1001 <actual image> tar -C /data -xf - < .../actual-data.tar
#   docker compose start actual
