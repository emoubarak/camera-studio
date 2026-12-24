#!/bin/bash
# Camera on this PC: engine, service, page on the tailnet (https port 8727). Run from the clone.
#   app/install.sh [https://origin-allowed-to-frame-it]
set -e
usage() { echo "usage: app/install.sh [https://origin-allowed-to-frame-it]"; }
case "${1:-}" in
    -h|--help) usage; exit 0 ;;
    "") ;;
    *) [[ $1 =~ ^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?$ ]] || { echo "not an origin: $1" >&2; usage >&2; exit 1; } ;;
esac
D=$(dirname "$(readlink -f "$0")"); U=$HOME/.config/systemd/user
/usr/bin/python3 -c "import aiohttp" 2>/dev/null || { echo "python3-aiohttp is missing: sudo dnf install python3-aiohttp" >&2; exit 1; }
/usr/bin/python3 -c "import sys; sys.path.insert(0, '$D'); import engine; engine.build()"
mkdir -p "$U" "$HOME/.local/bin"; ln -sfn "$D/server.py" "$HOME/.local/bin/camera-server"; ln -sfn "$D/../systemd/camera.service" "$U/camera.service"
E=$HOME/.config/camera.env
if [ -n "$1" ] || [ ! -e "$E" ]; then
    N=$(tailscale status --json 2>/dev/null | /usr/bin/python3 -c "import json,sys; print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))" || true)
    KEEP=$(grep -vE '^CAMERA_(ORIGINS|FRAMES)=' "$E" 2>/dev/null || true)   # your other settings stay
    printf 'CAMERA_ORIGINS=%s\nCAMERA_FRAMES=%s\n%s' "${N:+https://$N:8727}" "$1" "${KEEP:+$KEEP
}" > "$E"
fi
systemctl --user daemon-reload
systemctl --user enable camera.service
systemctl --user restart camera.service
if command -v tailscale >/dev/null; then tailscale serve --bg --https=8727 http://127.0.0.1:8728; else echo "Open http://127.0.0.1:8728/"; fi
