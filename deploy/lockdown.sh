#!/usr/bin/env bash
# Close public SSH once you have confirmed that SSH over Tailscale works. Run as root.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Run as root." >&2; exit 1; }
tailscale status >/dev/null || { echo "Tailscale is not up; not closing public SSH." >&2; exit 1; }
read -rp "Have you logged in over Tailscale (ssh agent@portfolio) from another device? [y/N] " ok
[ "${ok:-}" = "y" ] || { echo "Aborted: nothing changed."; exit 1; }
ufw delete allow 22/tcp || true
ufw status verbose
echo "Public SSH closed. Also remove any inbound rules in the Hetzner Cloud firewall."
