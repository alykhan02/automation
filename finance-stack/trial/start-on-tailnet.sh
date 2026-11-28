#!/usr/bin/env bash
# Run on the Mac mini. Starts the trial bound to its Tailscale IP and prints the links.
set -euo pipefail
cd "$(dirname "$0")"
TS=${TAILSCALE_BIN:-$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)}
export BIND_IP=${BIND_IP:-$("$TS" ip -4 | head -1)}
echo "Binding to tailnet IP $BIND_IP"
docker compose -f docker-compose.tailnet.yml up -d
# Actual needs HTTPS (browsers block its engine on plain http), so front it with tailscale serve.
"$TS" serve --bg --https=443 "http://$BIND_IP:5006" >/dev/null || echo "(enable HTTPS certificates in the Tailscale admin console > DNS, then re-run)"
echo
echo "Ghostfolio:  http://$BIND_IP:3333"
echo "Actual:      see the https:// URL below"
"$TS" serve status
echo
echo "Stop and wipe:  \"$TS\" serve reset && docker compose -f docker-compose.tailnet.yml down -v"
