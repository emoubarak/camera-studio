#!/bin/bash
# Camera on this PC: engine, service, page on http://127.0.0.1:8728/. Run from the clone.
#   app/install.sh [--tailscale] [https://origin-allowed-to-frame-it]
# --tailscale also records this machine's tailnet name in camera.env and serves the page on it (https port 8727).
set -e
usage() { echo "usage: app/install.sh [--tailscale] [https://origin-allowed-to-frame-it]"; }
TS=""; FRAME=""
for a in "$@"; do
    case "$a" in
        -h|--help) usage; exit 0 ;;
        --tailscale) TS=1 ;;
        "") ;;
        *) [[ $a =~ ^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?$ ]] || { echo "not an origin: $a" >&2; usage >&2; exit 1; }
           FRAME=$a ;;
    esac
done
D=$(dirname "$(readlink -f "$0")"); U=$HOME/.config/systemd/user
/usr/bin/python3 -c "import aiohttp" 2>/dev/null || { echo "python3-aiohttp is missing: sudo dnf install python3-aiohttp" >&2; exit 1; }
/usr/bin/python3 -c "import sys; sys.path.insert(0, '$D'); import engine; engine.build()"
mkdir -p "$U" "$HOME/.local/bin"; ln -sfn "$D/server.py" "$HOME/.local/bin/camera-server"; ln -sfn "$D/../systemd/camera.service" "$U/camera.service"
E=$HOME/.config/camera.env
if [ -n "$TS$FRAME" ] || [ ! -e "$E" ]; then
    # only what was asked for is rewritten: your other lines, and the recorded address without --tailscale, stay
    ORIGINS=$(sed -n 's/^CAMERA_ORIGINS=//p' "$E" 2>/dev/null || true)
    [ -n "$FRAME" ] || FRAME=$(sed -n 's/^CAMERA_FRAMES=//p' "$E" 2>/dev/null || true)
    if [ -n "$TS" ]; then
        N=$(tailscale status --json 2>/dev/null | /usr/bin/python3 -c "import json,sys; print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))" || true)
        [ -z "$N" ] || ORIGINS="https://$N:8727"
    fi
    KEEP=$(grep -vE '^CAMERA_(ORIGINS|FRAMES)=' "$E" 2>/dev/null || true)
    printf 'CAMERA_ORIGINS=%s\nCAMERA_FRAMES=%s\n%s' "$ORIGINS" "$FRAME" "${KEEP:+$KEEP
}" > "$E"
fi
systemctl --user daemon-reload
systemctl --user enable camera.service
systemctl --user restart camera.service
if [ -n "$TS" ] && command -v tailscale >/dev/null; then
    tailscale serve --bg --https=8727 http://127.0.0.1:8728
else
    echo "Open http://127.0.0.1:8728/ (--tailscale also serves it on your tailnet)"
fi
