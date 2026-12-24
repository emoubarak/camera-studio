"""Shared by pixel-cam and pixel-obs: the configuration file (defaults, validation, saving) and the
choice of the phone among the adb devices. Nothing here talks to OBS.

Rule of the project: the tracked code is generic, everything personal lives in ~/.config/pixel-camera/config.json.
Every key has a default, so a config written by an older version keeps working after `git pull`; a renamed key or
state file is read under its old name and rewritten by migrate_config() and migrate_state()."""
import json
import os
import re
import subprocess
from pathlib import Path

CONFIG_VERSION = 1
DEFAULT_GLOB = "/dev/v4l/by-id/usb-Google_Pixel*-video-index0"   # a Pixel in USB webcam mode

# Every key the program reads, with its default. A key missing from the file takes the default.
DEFAULTS = {
    "relays": [],                      # adb addresses to try before the tailnet ("host:5555")
    "udp": "",                         # where pixel-cam sends and OBS reads the stream ("" = udp://127.0.0.1:23001)
    "panel_port": 8726,
    "obs_port": 4455,                  # obs-websocket
    "scene_usb": "Pixel USB",
    "source_usb": "Webcam Pixel",
    "scene_wifi": "Pixel Wi-Fi",
    "source_wifi": "Pixel",
    "source_second_webcam": "",       # a second webcam whose picture is delayed with the microphone ("" = none)
    "phone_serial": "",                # ro.serialno of the phone to use ("" = the one adb shows)
    "phone_match": "",                 # only adb devices whose `adb devices -l` line contains this text
    "camera_glob": DEFAULT_GLOB,       # the USB camera: a /dev path or glob, the first match is used
    "mic": "",                         # name of the OBS microphone source ("" = the only one OBS has)
    "mic_device": "",                  # PipeWire/Pulse device of the microphone ("" = leave OBS alone)
    "facing": "back",                  # phone camera over Wi-Fi: back | front
    "format": "vertical",              # first mode shown before any choice is saved: vertical | horizontal
    "size": "1920x1080",               # camera resolution (USB webcam and Wi-Fi)
    "fps": 30,
    "wifi_rotation": 270,              # gap between the scrcpy stream and the USB webcam picture
    "audio_delay_wifi": 310,           # ms, microphone delay that matches the Wi-Fi picture (pixel-obs mesure refines it)
    "audio_delay_usb": 20,
    "buffering_mb": 1,                 # buffer of the OBS media source, whole MB
    "mic_gain_db": None,               # None = leave the OBS filters alone
    "mic_noise_suppression": False,
    "mic_limiter": False,
    "mic_presets": {},                 # {mic_device: {"gain_db", "noise_suppression", "limiter"}} remembered per microphone
    "canvas": "profile",               # profile: Vertical works in its own OBS profile and never touches yours | current
    "expose_https": None,              # tailscale serve --https port (None = not exposed)
    "auto_on": "plug",                 # plug: the camera turns on when it appears after the service started | always | never
    "allowed_hosts": [],               # extra host names the panel answers to (besides localhost, IP addresses, this machine, tailscale)
    "setup_done": False,               # True once the Settings page saved (hides the welcome message)
    "frame_ancestors": [],             # origins allowed to frame the panel (for example a dashboard on your network)
}

# Old name -> current name, in config.json and in the state file of pixel-obs.
RENAMED_KEYS = {"source_c920": "source_second_webcam"}
RENAMED_STATE_KEYS = {"retourne": "flipped", "quart": "quarter", "miroir": "mirror", "profil_avant": "previous_profile"}
OLD_STATE_FILE = "etat.json"


def renamed(data, table=RENAMED_KEYS):
    """A copy of `data` with old key names replaced. The current name wins when both are there."""
    out = dict(data)
    for old, new in table.items():
        if old in out:
            value = out.pop(old)
            out.setdefault(new, value)
    return out


def _write_json(path, data, indent=2):
    """Atomic write that goes through a symlink (a config kept in another folder stays linked)."""
    p = Path(os.path.realpath(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=indent, ensure_ascii=False) + "\n")
    os.replace(tmp, p)


def migrate_config(path=None):
    """Rewrites renamed keys in config.json, the previous file kept as config.json.before-rename.
    True if the file changed."""
    p = Path(path) if path else config_path()
    raw, exists = read_raw(p)
    if not exists or renamed(raw) == raw:
        return False
    backup = p.with_name(p.name + ".before-rename")
    if not backup.exists():
        backup.write_text(p.read_text())
    _write_json(p, renamed(raw))
    return True


def migrate_state(state_path):
    """etat.json (old name) -> `state_path`, keys renamed. Does nothing once `state_path` exists. True if migrated."""
    new = Path(state_path)
    old = new.with_name(OLD_STATE_FILE)
    if new.exists():
        return False
    raw, exists = read_raw(old)
    if not exists:
        return False
    _write_json(new, renamed(raw, RENAMED_STATE_KEYS), indent=None)
    return True


# Keys the settings page may change, with their check. A check returns the cleaned value or raises ValueError.
def _text(pattern, limit=200):
    rx = re.compile(pattern)
    def check(v):
        if not isinstance(v, str) or len(v) > limit or not rx.fullmatch(v):
            raise ValueError("invalid text")
        return v
    return check


def _choice(*values):
    def check(v):
        if v not in values:
            raise ValueError("must be one of " + ", ".join(map(str, values)))
        return v
    return check


def _bool(v):
    if not isinstance(v, bool):
        raise ValueError("must be true or false")
    return v


def _gain(v):
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not -30 <= v <= 30:
        raise ValueError("must be between -30 and 30 dB")
    return float(v)


def _presets(v):
    if not isinstance(v, dict) or len(v) > 50:
        raise ValueError("must be an object of at most 50 microphones")
    check_dev = _text(r"[A-Za-z0-9_.:+@=,\-]{1,200}")
    out = {}
    for dev, p in v.items():   # an entry written by hand that makes no sense is dropped, it must not block every Save
        try:
            check_dev(dev)
        except ValueError:
            continue
        if not isinstance(p, dict):
            continue
        try:
            gain = _gain(p.get("gain_db"))
        except ValueError:
            gain = None
        out[dev] = {"gain_db": gain, "noise_suppression": p.get("noise_suppression") is True, "limiter": p.get("limiter") is True}
    return out


EDITABLE = {
    "phone_serial": _text(r"[A-Za-z0-9._:\-]{0,64}", 64),
    "camera_glob": _text(r"(/dev/[A-Za-z0-9_.*?\[\]/:\-+@]{1,190})?", 200),
    "mic_device": _text(r"[A-Za-z0-9_.:+@=,\-]{0,200}"),
    "facing": _choice("back", "front"),
    "format": _choice("vertical", "horizontal"),
    "size": _text(r"\d{3,4}x\d{3,4}", 9),
    "fps": _choice(15, 24, 30, 60),
    "wifi_rotation": _choice(0, 90, 180, 270),
    "mic_gain_db": _gain,
    "mic_noise_suppression": _bool,
    "mic_limiter": _bool,
    "canvas": _choice("current", "profile"),
    "auto_on": _choice("plug", "always", "never"),
    "mic_presets": lambda v: _presets(v),
}


def config_path():
    return Path(os.environ.get("PIXEL_CAMERA_CONFIG") or Path.home() / ".config/pixel-camera/config.json")


def read_raw(path=None):
    """The file as written, {} if it does not exist or is not valid JSON. Second value: does the file exist."""
    p = Path(path) if path else config_path()
    try:
        raw = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}, False
    return (raw, True) if isinstance(raw, dict) else ({}, False)


class Settings:
    """The configuration as the program uses it: file + migration (in memory) + defaults, with the right types.
    A value of the wrong type falls back to the default instead of stopping the service."""

    def __init__(self, raw=None, exists=True):
        self.raw = dict(raw or {})
        self.exists = exists
        merged = renamed(self.raw)
        self._v = {}
        for key, default in DEFAULTS.items():
            self._v[key] = self._coerce(key, merged.get(key, default), default)
        for key, allowed in (("auto_on", ("plug", "always", "never")), ("canvas", ("profile", "current")),
                             ("facing", ("back", "front")), ("format", ("vertical", "horizontal"))):
            v = str(self._v.get(key, "")).strip().lower()   # "Never" written by hand means never
            self._v[key] = v if v in allowed else DEFAULTS[key]

    @property
    def first_run(self):
        """No file, or a fresh one (made by install.sh) that the Settings page never saved."""
        return not self.exists or not self.raw.get("setup_done")

    @staticmethod
    def _coerce(key, value, default):
        try:
            if isinstance(default, bool):
                return bool(value)
            if isinstance(default, int):
                return int(value)
            if isinstance(default, str):
                return str(value) if value is not None else default
            if isinstance(default, list):
                if isinstance(value, str):
                    value = [x.strip() for x in value.split(",") if x.strip()]
                return [str(x) for x in value] if isinstance(value, list) else list(default)
            if isinstance(default, dict):
                return dict(value) if isinstance(value, dict) else {}
            if default is None:   # optional number
                return None if value in (None, "") else (float(value) if key == "mic_gain_db" else int(value))
        except (TypeError, ValueError):
            pass
        return default

    def __getattr__(self, name):
        try:
            return self._v[name]
        except KeyError:
            raise AttributeError(name) from None

    def as_dict(self):
        return dict(self._v)

    @property
    def mic_enabled(self):
        """The microphone is handled only if the config names one: a device to pin or a source to watch."""
        return bool(self.mic or self.mic_device)

    @property
    def mic_filters(self):
        """(gain dB or None, noise suppression, limiter) for the microphone in use: its own preset when one was saved
        for this device, else the general settings."""
        preset = self.mic_presets.get(self.mic_device) if self.mic_device else None
        if isinstance(preset, dict):
            try:
                gain = _gain(preset.get("gain_db"))
            except ValueError:
                gain = None
            return gain, preset.get("noise_suppression") is True, preset.get("limiter") is True
        return self.mic_gain_db, self.mic_noise_suppression, self.mic_limiter

    @property
    def delays(self):
        return {"wifi": self.audio_delay_wifi, "usb": self.audio_delay_usb}

    @property
    def size_wh(self):
        w, h = self.size.split("x") if re.fullmatch(r"\d{3,4}x\d{3,4}", self.size) else ("1920", "1080")
        return int(w), int(h)


def load(path=None):
    raw, exists = read_raw(path)
    return Settings(raw, exists)


def relays_from_env(cfg_relays):
    raw = os.environ.get("PIXEL_CAM_RELAYS") or ",".join(cfg_relays)
    return [x.strip() for x in raw.split(",") if x.strip()]


def validate_updates(updates):
    """Cleaned {key: value} of what the settings page sends; ValueError names the first bad key."""
    if not isinstance(updates, dict):
        raise ValueError("expected an object")
    clean = {}
    for key, value in updates.items():
        if key not in EDITABLE:
            raise ValueError(f"{key}: not a setting you can change here")
        try:
            clean[key] = EDITABLE[key](value)
        except ValueError as e:
            raise ValueError(f"{key}: {e}") from None
    return clean


def save(updates, path=None):
    """Writes `updates` into the config file (atomically). Returns the new Settings."""
    p = Path(path) if path else config_path()
    clean = validate_updates(updates)
    raw, exists = read_raw(p)
    if not exists and p.exists():   # a file that is not valid JSON: keep it, it is about to be replaced
        broken = p.with_name(p.name + ".broken")
        if not broken.exists():
            broken.write_text(p.read_text(errors="replace"))
    cfg = renamed(raw)
    cfg.update(clean)
    cfg.setdefault("config_version", CONFIG_VERSION)
    cfg["setup_done"] = True
    _write_json(p, cfg)
    return load(p)


# ---------- phones (adb) ----------

def parse_adb_devices(text):
    """`adb devices -l` -> [{"adb": serial, "state", "usb": bool, "model", "product", "line"}], header skipped."""
    out = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        info = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        out.append({"adb": parts[0], "state": parts[1], "usb": any(p.startswith("usb:") for p in parts[2:]),
                    "model": info.get("model", ""), "product": info.get("product", ""), "line": line})
    return out


def pick_phone(devices, phone_serial="", phone_match="", serial_of=None, usb=False):
    """The adb device to use, or (None, reason).

    devices: parse_adb_devices(). usb False: devices reached without a cable (Wi-Fi, relay, tailnet); True: the
    cable. serial_of(adb) -> ro.serialno ('' if unknown), only called when phone_serial is set.
    - phone_serial set: the device whose ro.serialno matches, nothing else.
    - else: ready devices passing phone_match; one phone (same model) -> it; several different phones -> ambiguous."""
    ready = [d for d in devices if d["state"] == "device" and d["usb"] == usb]
    if phone_serial:
        for d in ready:
            if serial_of and serial_of(d["adb"]) == phone_serial:
                return d["adb"], ""
        return None, f"the phone {phone_serial} is not reachable"
    if phone_match:
        ready = [d for d in ready if phone_match in d["line"]]
    if not ready:
        return None, "no phone reachable"
    if len({(d["model"], d["product"]) for d in ready}) > 1:
        return None, "several phones are reachable: choose one in Settings"
    return ready[0]["adb"], ""


def filter_ready(serials, devices, phone_serial="", phone_match="", serial_of=None):
    """`serials` (adb serials, order kept) reduced to the wanted phone: pixel-cam's list of ready devices."""
    by = {d["adb"]: d for d in devices}
    out = []
    for serial in serials:
        if phone_match and (serial not in by or phone_match not in by[serial]["line"]):
            continue
        if phone_serial and (not serial_of or serial_of(serial) != phone_serial):
            continue
        out.append(serial)
    return out


_SERIALS = {}      # adb serial -> ro.serialno, kept when found
_FAILED = {}       # adb serial -> time of the last failure: a dead relay is not asked again for 30 s
RETRY_AFTER = 30


def ro_serialno(adb_serial, timeout=5, now=None, use_negative_cache=True):
    """The phone's own serial number (the same over USB, Wi-Fi and tailnet). The panel polls every second and keeps a
    dead relay out for 30 s; pixel-cam's retry loop passes use_negative_cache=False so that one failed answer does not
    cancel its next attempts."""
    import time
    if adb_serial in _SERIALS:
        return _SERIALS[adb_serial]
    now = time.monotonic() if now is None else now
    if use_negative_cache and now - _FAILED.get(adb_serial, -RETRY_AFTER - 1) < RETRY_AFTER:
        return ""
    try:
        r = subprocess.run(["adb", "-s", adb_serial, "shell", "getprop", "ro.serialno"], capture_output=True,
                           text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        _FAILED[adb_serial] = now
        return ""
    value = r.stdout.strip()
    if r.returncode == 0 and value and " " not in value:
        _SERIALS[adb_serial] = value
        return value
    _FAILED[adb_serial] = now
    return ""


def list_phones(devices, serial_of):
    """The phones adb can reach, one entry per physical phone (a phone shows up once per way to reach it):
    [{"serial": ro.serialno, "label", "via": ["usb", "wifi"]}]. A device that does not answer is skipped."""
    out = {}
    for d in devices:
        if d["state"] != "device":
            continue
        serial = serial_of(d["adb"])
        if not serial:
            continue
        entry = out.setdefault(serial, {"serial": serial, "label": d["model"].replace("_", " ") or d["product"] or serial, "via": []})
        way = "usb" if d["usb"] else "wifi"
        if way not in entry["via"]:
            entry["via"].append(way)
    return sorted(out.values(), key=lambda e: e["label"])


# ---------- cameras and microphones ----------

BY_ID = "/dev/v4l/by-id"
SYSFS_V4L = "/sys/class/video4linux"


def _v4l_name(sysfs, node):
    try:
        return (Path(sysfs) / node / "name").read_text().strip()
    except OSError:
        return ""


def list_cameras(by_id=BY_ID, sysfs=SYSFS_V4L):
    """Cameras OBS can open: [{"value": a /dev path, "label"}]. The stable /dev/v4l/by-id path when there is one
    (it survives unplugging, unlike /dev/videoN), the picture node only (index0, not the metadata node)."""
    out, covered = [], set()
    root = Path(by_id)
    for link in sorted(root.glob("*-video-index0")) if root.is_dir() else []:
        try:
            node = os.path.basename(os.readlink(link))
        except OSError:
            continue
        covered.add(node)
        out.append({"value": str(link), "label": _v4l_name(sysfs, node) or link.name})
    base = Path(sysfs)
    if base.is_dir():
        for d in sorted(base.glob("video*"), key=lambda p: (len(p.name), p.name)):
            if d.name in covered:
                continue
            try:
                if (d / "index").read_text().strip() != "0":
                    continue
            except OSError:
                pass
            out.append({"value": f"/dev/{d.name}", "label": _v4l_name(sysfs, d.name) or d.name})
    return out


def parse_pactl_sources(text):
    """`pactl --format=json list sources` -> [{"value": device name, "label": description}], monitors left out."""
    import json as _json
    try:
        data = _json.loads(text)
    except ValueError:
        return []
    return [{"value": x["name"], "label": x.get("description") or x["name"]} for x in data
            if x.get("name") and not x["name"].endswith(".monitor")]


def list_mics_pactl():
    try:
        r = subprocess.run(["pactl", "--format=json", "list", "sources"], capture_output=True, text=True, timeout=5)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    return parse_pactl_sources(r.stdout) if r.returncode == 0 else []


def mics_from_obs_items(items):
    """obs-websocket GetInputPropertiesListPropertyItems(device_id) -> [{"value", "label"}]; "default" is left out
    (OBS would then follow the system default instead of staying on the device chosen)."""
    return [{"value": i["itemValue"], "label": i["itemName"]} for i in items
            if i.get("itemEnabled", True) and i.get("itemValue") not in ("", "default")]


# ---------- host names the panel answers to (DNS rebinding) ----------

_SELF_NAMES = {"at": -1e9, "names": set()}


def tailscale_self_names(now=None, run=subprocess.run):
    """This machine's own tailscale DNS name, read at run time from the local tailscale (nothing built in), cached 60 s.
    Empty without tailscale."""
    import time
    now = time.monotonic() if now is None else now
    if now - _SELF_NAMES["at"] < 60:
        return _SELF_NAMES["names"]
    names = set()
    try:
        r = run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5)
        me = (json.loads(r.stdout) or {}).get("Self") or {}
        if me.get("DNSName"):
            names.add(me["DNSName"].rstrip(".").lower())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    _SELF_NAMES.update(at=now, names=names)
    return names


def host_allowed(host_header, extra=(), own_names=None):
    """Is this Host header one the panel should answer? A browser on a rebinding page sends the attacker's name here.
    Allowed: localhost, any IP address (a name cannot be an attacker's), this machine's host name, its tailscale name,
    and the `allowed_hosts` of the config."""
    import socket
    h = (host_header or "").strip().lower()
    if not re.fullmatch(r"(\[[0-9a-f:.]+\]|[a-z0-9.\-_]+)(:[0-9]{1,5})?", h):   # one name, one optional port, nothing else
        return False
    name = h[1:].split("]")[0] if h.startswith("[") else (h.rsplit(":", 1)[0] if ":" in h else h)
    if not name:
        return False
    if name == "localhost" or name.endswith(".localhost"):
        return True
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", name) or ":" in name:   # IPv4 / IPv6 literal
        return True
    mine = {socket.gethostname().lower(), socket.gethostname().lower() + ".local"}
    names = tailscale_self_names() if own_names is None else own_names
    return name in mine or name in names or name in {x.lower() for x in extra}
