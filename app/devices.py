"""Microphones, outputs (PipeWire) and cameras (V4L2, Pixel)."""
import glob, json, os, re, shutil, subprocess, threading
ENV = dict(os.environ, LC_ALL="C.UTF-8")


def run(*a, timeout=5):
    try:
        return subprocess.run(a, capture_output=True, text=True, env=ENV, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def parse(text):
    res = []
    for b in re.split(r"(?m)^(?:Source|Sink) #\d+\n", text)[1:]:
        def g(p):
            m = re.search(p, b, re.M)
            return m.group(1).strip() if m else ""
        res.append(dict(name=g(r"^\tName: (.*)$"), desc=g(r"^\tDescription: (.*)$"), mute=g(r"^\tMute: (.*)$") == "yes",
                        port=g(r"^\tActive Port: (.*)$"), bus=g(r'device\.bus = "(.*)"')))
    return res


def clean(d):
    return re.sub(r" (Mono|(Analog|Digital) Stereo)$", "", d)


def mics():
    """Real microphones. Bluetooth ones are left out: opening them turns the headphones into a mono phone headset."""
    d = run("pactl", "get-default-source").strip()
    s = [x for x in parse(run("pactl", "list", "sources")) if x["name"].startswith("alsa_input.")]
    s.sort(key=lambda x: (x["name"] != d, "webcam" in x["desc"].lower(), x["bus"] != "usb"))
    return [(x["name"], clean(x["desc"]), x["mute"]) for x in s]


def outs():
    """(name, label, kind); kind speaker | wired | bluetooth. The port is part of the key: a jack and speakers differ."""
    d = run("pactl", "get-default-sink").strip()
    res = []
    for x in parse(run("pactl", "list", "sinks")):
        if not x["name"].startswith(("alsa_output.", "bluez_output.")):
            continue
        kind = "bluetooth" if x["name"].startswith("bluez") else "speaker" if "speaker" in x["port"] else \
            "wired" if "headphone" in x["port"] or x["bus"] == "usb" else "speaker"
        label = clean(x["desc"]) + {"bluetooth": " (Bluetooth)", "speaker": " (speakers)", "wired": " (headphones)"}[kind]
        res.append((x["name"], label, kind))
    return sorted(res, key=lambda r: r[0] != d)


def ports(flag, node):
    return [p.strip() for p in run("pw-link", flag).splitlines() if p.strip().startswith(node + ":")]


def wire(node, mic, out, mic2=None):
    """Link microphone(s) -> looper -> output and drop any other link. Idempotent. True when both sides are connected.
    A stereo input (an interface with two sockets) gives its first socket to `in`; as second microphone, its own first socket."""
    want = set()
    for m, port in ((mic, "in"), (mic2 if mic2 != mic else None, "in2")):
        if m:
            src = [p for p in ports("-o", m) if ":capture_" in p] or [p for p in ports("-o", m) if ":monitor_" in p]
            want |= {(p, f"{node}:{port}") for p in src[:1]}
    if out:
        ins = ports("-i", out)
        for k, p in enumerate(ins[:2]):
            want.add((f"{node}:out_{'FL' if k == 0 else 'FR'}", p))
    have, cur = set(), None
    for line in run("pw-link", "-l").splitlines():
        if not line.startswith(" "):
            cur = line.strip()
        elif cur and "|->" in line:
            b = line.split("|->")[1].strip()
            if cur.startswith(node + ":") or b.startswith(node + ":"):
                have.add((cur, b))
    for a, b in have - want:
        run("pw-link", "-d", a, b)
    for a, b in want - have:
        run("pw-link", a, b)
    return any(b == f"{node}:in" for _, b in want), any(a.startswith(node) for a, _ in want)


# ---- cameras
def formats(dev):
    """{(pixel format, width, height): highest fps}"""
    res, fmt, size = {}, None, None
    for line in run("v4l2-ctl", "-d", dev, "--list-formats-ext").splitlines():
        if m := re.search(r"\]: '(\w+)'", line):
            fmt = m.group(1)
        elif m := re.search(r"Size: Discrete (\d+)x(\d+)", line):
            size = int(m.group(1)), int(m.group(2))
        elif (m := re.search(r"\(([\d.]+) fps\)", line)) and fmt and size:
            k = (fmt, *size)
            res[k] = max(res.get(k, 0), round(float(m.group(1))))
    return res


def best(fm):
    """1080p at 30 fps compressed first, then 720p, then whatever the camera gives."""
    c = [(f, w, h, fps) for (f, w, h), fps in fm.items() if f in ("MJPG", "YUYV", "NV12")]
    return max(c, key=lambda x: (x[3] >= 24, x[1] <= 1920, x[1] * x[2], x[0] == "MJPG", -abs(x[3] - 30)), default=None)


_cache = {}


def pairs(env):
    """"text=value;text=value" from the environment (camera.env) -> [(text, value)]."""
    return [(k.strip(), v.strip()) for k, _, v in (p.partition("=") for p in os.environ.get(env, "").split(";")) if k.strip() and v.strip()]


def camera_name(nm):
    """Label of a camera: CAMERA_LABELS first ("part of the V4L2 name=Label"), then the name itself."""
    for text, label in pairs("CAMERA_LABELS"):
        if text.lower() in nm.lower():
            return label
    return "C920" if "c920" in nm.lower() else nm.split(":")[0]


def cameras():
    """[(id, label, device or None)]"""
    res, seen_pixel = [], False
    for d in sorted(glob.glob("/sys/class/video4linux/video*"), key=lambda p: int(re.sub(r"\D", "", p.rsplit("/", 1)[1]))):
        dev = "/dev/" + os.path.basename(d)
        try:
            nm = open(d + "/name").read().strip()
            if open(d + "/index").read().strip() != "0":
                continue
        except OSError:
            continue
        k = dev, nm
        if not _cache.get(k):
            _cache[k] = best(formats(dev))
        if not _cache[k]:
            continue                        # infrared and metadata nodes
        pixel = "pixel" in nm.lower()
        seen_pixel |= pixel
        label = "Pixel (USB)" if pixel else camera_name(nm)
        cid = "pixel-usb" if pixel else "v4l2:" + nm
        if cid not in [r[0] for r in res]:
            res.append((cid, label, dev))
    if shutil.which("pixel-cam", path=os.environ.get("PATH", "") + ":" + os.path.expanduser("~/.local/bin")):
        if not seen_pixel:
            res.append(("pixel-usb", "Pixel (USB)", None))
        res.append(("pixel-wifi", "Pixel (Wi-Fi)", None))
    return res


def camera_format(dev):
    return best(formats(dev))


def user_of(dev):
    """Name of the program holding a camera, if any."""
    real = os.path.realpath(dev)
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            if os.readlink(fd) == real and int(fd.split("/")[2]) != os.getpid():
                return open(f"/proc/{fd.split('/')[2]}/comm").read().strip()
        except OSError:
            pass
    return None


def pixel_udp():
    try:
        u = json.load(open(os.path.expanduser("~/.config/pixel-camera/config.json"))).get("udp")
    except (OSError, ValueError):
        u = None
    m = re.search(r"://([\d.]+):(\d+)", u or "")
    return (m.group(1), int(m.group(2))) if m else ("127.0.0.1", 23001)


def pixel_cam(*a, timeout=45):
    p = shutil.which("pixel-cam") or os.path.expanduser("~/.local/bin/pixel-cam")
    try:
        r = subprocess.run([p, *a], capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, [str(e)]


_pixel, _mine = threading.Lock(), [False]
MARK = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), os.environ.get("LOOPER_NODE", "camera") + "-pixel-on")


def pixel_on(facing, wanted):
    """Start the Wi-Fi stream, one order at a time. A stream someone else started is used but never cut; ours is remembered
    in MARK, so that it is still ours after a crash. wanted() is asked again once the phone answers."""
    with _pixel:
        if not wanted():
            return False, [""]
        stopped = pixel_cam("status")[1][0].startswith("stop")
        ours = stopped or os.path.exists(MARK)
        if ours:
            open(MARK, "w").close()
        ok, msg = pixel_cam("on", "--rotate", "0", "--facing", facing, timeout=60)
        _mine[0] = ours
        if not ok or not wanted():
            _pixel_stop()
        return ok, msg


def _pixel_stop():
    if _mine[0] or os.path.exists(MARK):
        pixel_cam("off")
        if os.path.exists(MARK):
            os.remove(MARK)
    _mine[0] = False


def pixel_off(wanted=lambda: False):
    with _pixel:
        if not wanted():
            _pixel_stop()


def phone_on_cable():
    return any(" usb:" in l and " device " in l for l in run("adb", "devices", "-l").splitlines())


def udp_busy(port):
    """True when another program already listens on this local port."""
    try:
        return any(l.split()[1].endswith(f":{port:04X}") for l in open("/proc/net/udp").readlines()[1:])
    except OSError:
        return False


def gain(mic):
    """(slider 0-1, label)."""
    m = re.search(r"(\d+)% / (-?[\d.]+|-inf) dB", run("pactl", "get-source-volume", mic)) if mic else None
    if not m:
        return None
    db = float(m.group(2))
    # CAMERA_MIC_GAIN="part of the device name=60": show the gain of that microphone's preamp (volume + 60 dB)
    off = next((float(v) for text, v in pairs("CAMERA_MIC_GAIN") if text in mic and re.fullmatch(r"-?\d+(\.\d+)?", v)), None)
    if off is not None:
        return min(1.0, int(m.group(1)) / 100), f"{max(0, off + db):.0f} dB"
    return min(1.0, int(m.group(1)) / 100), f"{db:+.0f} dB" if db > -99 else "Off"


def set_gain(mic, v):
    run("pactl", "set-source-volume", mic, f"{round(min(1, max(0, v)) * 100)}%")
