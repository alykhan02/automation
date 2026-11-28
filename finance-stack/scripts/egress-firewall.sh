#!/usr/bin/env bash
# Blocks the finance stack's containers from opening connections to your LAN,
# other private ranges, cloud metadata endpoints and the Docker host itself.
# They can still reach the public internet (Tailscale coordination/DERP,
# market data for Ghostfolio, SimpleFIN for Actual if you use it).
#
# Idempotent: safe to run repeatedly. Run as root. Installed as a systemd unit
# by scripts/install-host-units.sh so it is re-applied after reboots and
# Docker restarts.
#
#   sudo ./scripts/egress-firewall.sh          # apply
#   sudo ./scripts/egress-firewall.sh --remove # remove
set -euo pipefail

# Must match the subnets in docker-compose.yml
STACK_SUBNETS=(172.30.10.0/24 172.30.11.0/24 172.30.12.0/24 172.30.13.0/24 172.30.14.0/24)

# Everything that is "not the public internet"
BLOCKED_DSTS=(
  10.0.0.0/8 172.16.0.0/12 192.168.0.0/16   # RFC1918 LANs (incl. other Docker nets)
  100.64.0.0/10                             # CGNAT / Tailscale IP space
  169.254.0.0/16                            # link-local / cloud metadata
  127.0.0.0/8 0.0.0.0/8                     # loopback / "this network"
  192.0.0.0/24 198.18.0.0/15                # IETF special / benchmarking
  224.0.0.0/4 240.0.0.0/4                   # multicast / reserved
)

FWD_CHAIN=FINANCE-EGRESS
IN_CHAIN=FINANCE-HOST

IPT=${IPTABLES:-iptables}
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
command -v "$IPT" >/dev/null || { echo "$IPT not found" >&2; exit 1; }

remove() {
  while $IPT -D DOCKER-USER -j "$FWD_CHAIN" 2>/dev/null; do :; done
  while $IPT -D INPUT -j "$IN_CHAIN" 2>/dev/null; do :; done
  for c in "$FWD_CHAIN" "$IN_CHAIN"; do
    $IPT -F "$c" 2>/dev/null || true
    $IPT -X "$c" 2>/dev/null || true
  done
}

if [[ ${1:-} == "--remove" ]]; then remove; echo "removed"; exit 0; fi

# At boot this runs *before* docker.service so no container ever starts
# unfiltered. Docker keeps a pre-existing DOCKER-USER chain and hooks it into
# FORWARD itself when it starts.
$IPT -nL DOCKER-USER >/dev/null 2>&1 || $IPT -N DOCKER-USER

# (Re)build our chains from scratch
$IPT -N "$FWD_CHAIN" 2>/dev/null || $IPT -F "$FWD_CHAIN"
$IPT -N "$IN_CHAIN" 2>/dev/null || $IPT -F "$IN_CHAIN"

# --- Forwarded traffic (container -> elsewhere) ---
# Replies to connections that something else opened are fine.
$IPT -A "$FWD_CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
for src in "${STACK_SUBNETS[@]}"; do
  # Containers on the same stack network may talk (ghostfolio -> postgres).
  $IPT -A "$FWD_CHAIN" -s "$src" -d "$src" -j RETURN
  for dst in "${BLOCKED_DSTS[@]}"; do
    $IPT -A "$FWD_CHAIN" -s "$src" -d "$dst" -m limit --limit 6/min \
      -j LOG --log-prefix "finance-egress-drop: " --log-level 4
    $IPT -A "$FWD_CHAIN" -s "$src" -d "$dst" -j DROP
  done
  # Anything coming *into* stack subnets from the LAN/other nets (no ports are
  # published, but be explicit).
  $IPT -A "$FWD_CHAIN" -d "$src" -m conntrack --ctstate NEW -j DROP
done
$IPT -A "$FWD_CHAIN" -j RETURN

# --- Traffic to the Docker host itself (container -> host services) ---
$IPT -A "$IN_CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
for src in "${STACK_SUBNETS[@]}"; do
  $IPT -A "$IN_CHAIN" -s "$src" -j DROP
done
$IPT -A "$IN_CHAIN" -j RETURN

# Hook in at the top (exactly once)
$IPT -C DOCKER-USER -j "$FWD_CHAIN" 2>/dev/null || $IPT -I DOCKER-USER 1 -j "$FWD_CHAIN"
$IPT -C INPUT -j "$IN_CHAIN" 2>/dev/null || $IPT -I INPUT 1 -j "$IN_CHAIN"

echo "finance egress firewall applied for: ${STACK_SUBNETS[*]}"
