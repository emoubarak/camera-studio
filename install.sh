#!/usr/bin/env bash
# Installs Pixel camera on this machine (idempotent, run again after a change).
#
#   ./install.sh                                 # first install: the panel offers the setup steps on first run
#   ./install.sh --relays <ip-of-wired-machine>:5555     # machine running OBS: adb relay to prefer
#   ./install.sh --relay-to <ip-of-phone>             # wired machine: relays adb 5555 to the phone
#   ./install.sh --no-obs                        # do not set up pixel-obs.service (no OBS here)
#   ./install.sh --obs                           # set it up even if OBS is not running now
#   ./install.sh --panel-port 8726 --obs-port 4455
#   ./install.sh --expose-https 8727             # panel over tailnet HTTPS on this port (tailscale serve), optional
#
# The Camera app: app/install.sh. The programs are linked into ~/.local/bin, the systemd units into
# ~/.config/systemd/user (they run ~/.local/bin/pixel-obs: the repository can be cloned anywhere).
# Without OBS on the machine only the relay is useful. Tests: python3 -m unittest discover -s tests
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
D="$HOME/.config/systemd/user"
CFG="$HOME/.config/pixel-camera"
RELAYS=""; RELAY_TO=""; RELAY_BIND=""; NO_OBS=0; OBS_FORCED=0; PANEL_PORT=""; OBS_PORT=""; EXPOSE_HTTPS=""
while [ $# -gt 0 ]; do
    case "$1" in
        --relays) RELAYS="$2"; shift 2 ;;
        --relay-to) RELAY_TO="$2"; shift 2 ;;
        --relay-bind) RELAY_BIND="$2"; shift 2 ;;
        --no-obs) NO_OBS=1; shift ;;
        --obs) OBS_FORCED=1; shift ;;
        --panel-port) PANEL_PORT="$2"; shift 2 ;;
        --obs-port) OBS_PORT="$2"; shift 2 ;;
        --expose-https) EXPOSE_HTTPS="$2"; shift 2 ;;
        *) echo "unknown option: $1" >&2; exit 1 ;;
    esac
done

have() { command -v "$1" >/dev/null 2>&1; }
obs_installed() { have obs || { have flatpak && flatpak info com.obsproject.Studio >/dev/null 2>&1; }; }

# ---- dependencies: checked, never installed automatically (needs sudo) ----
if have dnf; then PM="dnf"; INSTALL="sudo dnf install"; PKG_ADB="android-tools"; PKG_QT="python3-pyqt6-webengine"; PKG_WS="python3-websockets"; PKG_NP="python3-numpy"
elif have apt-get; then PM="apt"; INSTALL="sudo apt install"; PKG_ADB="adb"; PKG_QT="python3-pyqt6.qtwebengine"; PKG_WS="python3-websockets"; PKG_NP="python3-numpy"
else PM=""; INSTALL=""; PKG_ADB="adb"; PKG_QT="PyQt6-WebEngine"; PKG_WS="websockets"; PKG_NP="numpy"; fi
MISSING=""
missing() { MISSING="$MISSING $1"; echo "missing : $2" >&2; }
have python3 || { echo "python3 is required." >&2; exit 1; }
have adb || missing "$PKG_ADB" "adb (talk to the phone)"
have ffmpeg || missing "ffmpeg" "ffmpeg (cable-free stream, offset measurement)"
python3 -c "import websockets" 2>/dev/null || missing "$PKG_WS" "python3-websockets (drives OBS)"
python3 -c "import numpy" 2>/dev/null || missing "$PKG_NP" "numpy (sound/picture offset measurement)"
python3 -c "import PyQt6.QtWebEngineWidgets" 2>/dev/null || missing "$PKG_QT" "PyQt6 WebEngine (panel window; the panel also works in a browser at http://127.0.0.1:8726/)"
[ -z "$RELAY_TO" ] || have socat || missing "socat" "socat (adb relay)"
obs_installed || echo "OBS is not installed: only the adb relay and pixel-cam are useful here." >&2
if [ -n "$MISSING" ]; then
    echo >&2
    [ -n "$PM" ] && echo "To install them: $INSTALL$MISSING" >&2
fi

mkdir -p "$HOME/.local/bin" "$D" "$CFG"
for b in bin/pixel-cam bin/pixel-obs; do
    ln -sfn "$HERE/$b" "$HOME/.local/bin/$(basename "$b")"
    echo "linked: $HOME/.local/bin/$(basename "$b") -> $HERE/$b"
done
chmod +x "$HERE/bin/pixel-cam" "$HERE/bin/pixel-obs"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "WARNING: $HOME/.local/bin is not in your PATH." >&2 ;; esac

if [ -n "$RELAY_TO" ]; then
    # listen address: this machine's address on the phone's network, never all interfaces
    [ -n "$RELAY_BIND" ] || RELAY_BIND=$(ip -4 route get "$RELAY_TO" 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')
    printf 'PHONE_ADB_HOST=%s\nPHONE_ADB_PORT=5555\nRELAY_BIND=%s\n' "$RELAY_TO" "${RELAY_BIND:-127.0.0.1}" > "$CFG/relay.env"
    ln -sfn "$HERE/systemd/adb-relay.service" "$D/adb-relay.service"
    systemctl --user daemon-reload
    systemctl --user enable --now adb-relay.service
    echo "adb relay set up: ${RELAY_BIND:-127.0.0.1}:5555 -> $RELAY_TO:5555 ($(have socat && echo socat present || echo 'socat missing'))"
fi

# ---- renamed config keys and state file of an earlier version ----
"$HERE/bin/pixel-obs" migrate || echo "WARNING: config migration failed (see above)." >&2

# ---- config.json: created on first run (with its version), never rewritten entirely ----
CONFIG_OUT="$CFG/config.json" EXAMPLE="$HERE/config/example-config.json" RELAYS="$RELAYS" EXPOSE_HTTPS="$EXPOSE_HTTPS" \
PANEL_PORT="$PANEL_PORT" OBS_PORT="$OBS_PORT" python3 - <<'PY'
import json, os
from pathlib import Path
p = Path(os.environ["CONFIG_OUT"])
fresh = not p.exists()
try:
    cfg = json.loads(p.read_text())
except (OSError, ValueError):
    cfg = {}
if fresh:
    cfg = json.loads(Path(os.environ["EXAMPLE"]).read_text())
changed = fresh
relays = os.environ.get("RELAYS", "")
if relays:
    cfg["relays"] = [r.strip() for r in relays.split(",") if r.strip()]; changed = True
for env, key in (("EXPOSE_HTTPS", "expose_https"), ("PANEL_PORT", "panel_port"), ("OBS_PORT", "obs_port")):
    if os.environ.get(env):
        cfg[key] = int(os.environ[env]); changed = True
if changed:
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    print("config " + ("created: " if fresh else "updated: ") + str(p))
    if fresh:
        print("  choose the phone, camera and microphone in the panel (gear icon), or in this file.")
PY

OBS_PORT_NOW=$(python3 -c "import json,sys; print(json.load(open('$CFG/config.json')).get('obs_port', 4455))" 2>/dev/null || echo 4455)
obs_running() { timeout 3 bash -c "echo > /dev/tcp/127.0.0.1/$OBS_PORT_NOW" 2>/dev/null; }

if [ "$NO_OBS" = 1 ]; then
    echo "OBS: unit left out (--no-obs)."
elif obs_installed && (obs_running || [ "$OBS_FORCED" = 1 ]); then
    ln -sfn "$HERE/systemd/pixel-obs.service" "$D/pixel-obs.service"
    systemctl --user daemon-reload
    systemctl --user enable --now pixel-obs.service
    PANEL_PORT_NOW=$(python3 -c "import json; print(json.load(open('$CFG/config.json')).get('panel_port', 8726))" 2>/dev/null || echo 8726)
    echo "driver set up: pixel-obs.service, panel http://127.0.0.1:$PANEL_PORT_NOW/"
    # the constant latency Lua script: OBS must be closed (it rewrites its collections on exit), else it waits
    python3 "$HERE/obs/install_script.py" || true
    "$HOME/.local/bin/pixel-cam" doctor || true
else
    echo "OBS missing or closed (or websocket off on port $OBS_PORT_NOW: Tools > WebSocket Server Settings): the driver is not enabled." >&2
    echo "Run install.sh again with OBS open, or with --obs." >&2
fi

if [ -n "$EXPOSE_HTTPS" ]; then
    if have tailscale; then
        "$HOME/.local/bin/pixel-obs" expose || echo "WARNING: expose failed (pixel-obs service stopped?)." >&2
    else
        echo "tailscale is not installed: the panel stays on http://127.0.0.1 (the tailnet is optional)." >&2
    fi
fi
