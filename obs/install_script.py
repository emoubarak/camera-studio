#!/usr/bin/env python3
"""Adds pixel-constant-latency.lua to the scripts of the OBS scene collections that have the "Pixel" source.

OBS must be closed: it rewrites its collections on exit. A .before-script copy is kept."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

LUA = str(Path(__file__).resolve().parent / "pixel-constant-latency.lua")
NAMES = ("pixel-constant-latency.lua", "pixel-sans-file.lua")   # current and former file name
# native OBS and Flatpak OBS keep their collections in two places
SCENES = [Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "obs-studio/basic/scenes",
          Path.home() / ".var/app/com.obsproject.Studio/config/obs-studio/basic/scenes"]


def added_one(collection):
    """True if the collection was modified ("Pixel" media source present, script absent)."""
    if not any(s.get("name") == "Pixel" and s.get("id") == "ffmpeg_source" for s in collection.get("sources", [])):
        return False
    scripts = collection.setdefault("modules", {}).setdefault("scripts-tool", [])
    ours = [s for s in scripts if Path(s.get("path", "")).name in NAMES]
    if len(ours) == 1 and ours[0]["path"] == LUA:
        return False
    # an entry left from another clone or from the former file name is replaced, never doubled
    scripts[:] = [s for s in scripts if s not in ours] + [{"path": LUA, "settings": {}}]
    return True


if __name__ == "__main__":
    file_list = []
    for f in sorted(f for folder in SCENES for f in folder.glob("*.json")):
        d = json.loads(f.read_text())
        if added_one(d):
            file_list.append((f, d))
    if file_list and subprocess.run(["pgrep", "-x", "obs"], capture_output=True).returncode == 0:
        sys.exit("OBS is open: close it, then run obs/install_script.py again (constant Wi-Fi camera latency).")
    for f, d in file_list:
        shutil.copy2(f, f.with_suffix(".json.before-script"))
        tmp = f.with_suffix(".json.tmp-script")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=4))
        os.replace(tmp, f)
        print("script added:", f.name)
    if not file_list:
        print("OBS script: nothing to add")
