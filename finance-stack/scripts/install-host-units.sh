#!/usr/bin/env bash
# Installs the systemd units with this checkout's absolute path baked in.
#   sudo ./scripts/install-host-units.sh
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
STACK_DIR=$(cd "$(dirname "$0")/.." && pwd)

# Units run as root and execute these scripts, so they must not be writable by
# anyone else (otherwise a non-root user could escalate via the timer).
chown -R root:root "$STACK_DIR/scripts" "$STACK_DIR/systemd"
chmod 755 "$STACK_DIR/scripts" "$STACK_DIR"/scripts/*.sh

for f in "$STACK_DIR"/systemd/*; do
  sed "s|@STACK_DIR@|$STACK_DIR|g" "$f" > "/etc/systemd/system/$(basename "$f")"
done
systemctl daemon-reload
systemctl enable --now finance-egress-firewall.service finance-reconcile.timer
if [[ -f "$STACK_DIR/backup.env" ]]; then
  systemctl enable --now finance-backup.timer
else
  echo "backup.env not found: backup timer installed but NOT enabled."
  echo "Create backup.env, run 'restic init', then: systemctl enable --now finance-backup.timer"
fi
systemctl list-timers 'finance-*' --no-pager
