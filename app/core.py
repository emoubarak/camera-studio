"""Camera without a window: devices, cameras, takes, loops. Everything here runs on the GLib main loop; the server posts
the page's commands to it and reads snapshots from it."""
import glob, json, math, os, secrets, shutil, subprocess, sys, threading, time
import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib
import devices, sync
from engine import CH, Engine, READY, SR
from loop import GUESS, LoopMixin, MUSIC, cut_layers
from util import post
from video import Studio, mux
NODE = os.environ.get("LOOPER_NODE", "camera")
CONF = os.environ.get("LOOPER_CONF", os.path.join(GLib.get_user_config_dir(), "camera.json"))
VIDEO = os.environ.get("LOOPER_VIDEO", os.path.join(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_VIDEOS) or
                                                    os.path.expanduser("~/Videos"), "Camera"))
GRACE = float(os.environ.get("LOOPER_GRACE", 20))               # s without a page in sight before the cameras and the microphone are let go
CAMDELAY = {"pixel-wifi": 310, "pixel-usb": 20}                 # ms, the phone's own clap tests; "Measure" refines them
DEFAULTS = dict(mode="free", bpm=90, beats=4, bars=2, countin=True, metronome=True, loopfilm=True, monitor=False, loopvol=1.0, micvol=1.0, lat={}, camdelay={},
                view={}, mic=None, mic2=None, out=None, cam=None, cam2=None, layout="single", fmt="horizontal", facing="back", tab="camera",
                sound="raw")
CHOICES = dict(mode=("free", "tempo"), layout=("single", "side", "corner"), fmt=("horizontal", "vertical"), tab=("camera", "loop"), facing=("back", "front"),
               sound=("raw", "music", "podcast"))
LOW, FULL = 1.5e9, 4e8                                          # bytes free beyond what finishing the take needs: warn, then end it
RANGES = dict(bpm=(40, 220), beats=(2, 7), bars=(1, 16), loopvol=(0, 1.5), micvol=(0, 1.5))


def sounding(raw, ch):
    """Bit mask of the channels of a raw take that hold sound (read in pieces: a take can weigh gigabytes)."""
    import numpy as np
    m, a = 0, np.memmap(raw, "<f4", "r")
    a = a[:len(a) // ch * ch].reshape(-1, ch)
    for i in range(0, len(a), 48000 * 60):
        m |= int(sum(1 << c for c in range(ch) if np.abs(a[i:i + 48000 * 60, c]).max(initial=0) > 1e-5))
    return m or 1


class Core(LoopMixin):
    def __init__(self, picture, event):
        self.event = event                                      # event(dict) to every page
        try:
            self.c = json.load(open(CONF))
        except (OSError, ValueError):
            self.c = {}
        for k, v in DEFAULTS.items():
            self.c.setdefault(k, v)
        self.mics, self.outs, self.cams, self.gain = [], [], [], None
        self.mic = self.mic2 = self.out = self.gain2 = None
        self.token, self.probed, self.disk_t, self.free, self.lvl2 = secrets.token_urlsafe(18), {}, 0, None, 0
        self.filming, self.saving, self.measuring, self.stopping = None, 0, False, False
        self.muted_mic, self.links, self.gain_t, self.clip_t, self.clip2_t, self.lvl = False, (False, False), 0, 0, 0, 0
        self.camstate, self.takes = ["", ""], []
        self.viewers, self.seen, self.awake, self.pending, self.deaf = 0, 0, False, False, 0
        self.loop_init()
        self.e = Engine(NODE)
        self.st = Studio(picture, self.cam_error, self.cam_live)
        self.apply(); self.list_takes()
        self.stop_scan, self.wake = threading.Event(), threading.Event()
        threading.Thread(target=self.scan, daemon=True).start()
        threading.Thread(target=self.recover, daemon=True).start()
        # a phone left filming by a crash
        threading.Thread(target=devices.pixel_off, args=(lambda: any(x.cam == "pixel-wifi" for x in self.st.src),), daemon=True).start()
        GLib.timeout_add(250, self.tick)

    # ---- someone looks, or nobody does
    def view(self, n):
        """n pages in sight. The cameras and the microphone are only held while one is, or while something runs."""
        self.viewers = n
        self.st.watch(n > 0)
        if n:
            self.seen = time.monotonic()
            if not self.awake:
                self.awake = True
                self.wake.set(); self.list_takes()
                self.pending = True                             # the next scan opens the cameras, where they are by then

    def busy(self):
        return bool(self.filming or self.saving or self.measuring or self.calib or self.e.recording() >= 0)

    def tick(self):
        now = time.monotonic()
        if self.viewers or self.busy():
            self.seen = now
        # the phone takes 20 s to come back, so it is kept a little longer
        pixel = "pixel-wifi" in (self.c["cam"], self.c["cam2"] if self.c["layout"] != "single" else None)
        if self.awake and now - self.seen > GRACE * (3 if pixel else 1):
            self.awake = False
            for i in (0, 1):
                self.st.src[i].close(); self.camstate[i] = ""
            self.st.blank()
        if self.filming:
            err = self.st.rec_error()
            if err:
                self.toast("Picture recording stopped (" + err + "). The sound is kept."); self.stop_film()
        if now - self.disk_t > (5 if self.filming else 30) and (self.filming or self.viewers):
            self.disk()
        self.loop_tick()
        return True

    def disk(self):
        """Free space, checked every few seconds during a take: a full disk would lose the end of it."""
        self.disk_t = time.monotonic()
        try:
            os.makedirs(VIDEO, exist_ok=True); self.free = shutil.disk_usage(VIDEO).free
        except OSError:
            return
        f = self.filming
        if not f:
            return
        # finishing copies the picture and the sound into the final file: that room must stay free
        need = sum(os.path.getsize(x) for x in (f["raw"], f["video"]) if x and os.path.exists(x))
        if self.free < need + FULL:
            self.toast("The disk is almost full: the take was ended, it is being saved."); self.stop_film()
        elif self.free < need + LOW and not f.get("warned"):
            f["warned"] = True; self.toast(f"Only {self.free / 1e9:.1f} GB left on the disk: the take ends by itself before it is full.")

    def room(self):
        """'52 GB free, about 9 h' from the size of the last takes."""
        if self.free is None:
            return ""
        video = bool(self.c["cam"])
        rate = [v[1] / v[0] for v in self.probed.values() if v and v[0] and v[0] > 30 and v[2].endswith(".mov")] if video else []
        # sound only: 24-bit stereo WAV (288 kB/s), plus the raw 3 channels while it records (576 kB/s)
        bps = sorted(rate)[len(rate) // 2] if rate else 1.6e6 if video else 8.64e5
        h = self.free / bps / 3600
        return f"{self.free / 1e9:.0f} GB free, about {h:.0f} h of {'video' if self.c['cam'] else 'sound'}" if h >= 2 else \
            f"{self.free / 1e9:.1f} GB free, about {h * 60:.0f} min"

    # ---- what the page shows
    def snapshot(self):
        c, two = self.c, self.c["layout"] != "single"
        cam = [c["cam"], c["cam2"] if two else None]
        return dict(
            cams=[[x[0], x[1]] for x in self.cams], mics=[[x[0], x[1]] for x in self.mics], outs=[[x[0], x[1]] for x in self.outs],
            mic=self.mic, mic2=self.mic2, out=self.out, gain=self.gain, gain2=self.gain2, ready=bool(self.cams),
            c={k: c[k] for k in ("mode", "bpm", "beats", "bars", "countin", "metronome", "loopfilm", "monitor", "loopvol", "micvol", "cam", "cam2", "layout", "fmt", "facing", "tab",
                                 "sound")},
            views=[self.get_view(i) for i in (0, 1)], camtext="\n".join(x for x in self.camstate if x), live=self.st.any_live and any(cam),
            delays=[self.camdelay(x) if x else None for x in cam], lat=self.lat(), latknown=self.pair() in c["lat"],
            filming=bool(self.filming), saving=bool(self.saving), measuring=self.measuring, calib=bool(self.calib),
            measurable=bool(not self.filming and not self.saving and self.st.live(0) and not two and self.mic),
            takes=[[n, *(self.probed.get(n) or (None, None, ""))[:2], self.extras(n)] for n in self.takes],
            token=self.token, room=self.room(), marks=len(self.filming["marks"]) if self.filming else 0, paused=bool(self.filming and self.filming["paused"]),
            saved=self.saved_cache, dirty=self.dirty, banner=self.banner(), loop=self.loop_state())

    def meter(self):
        """The few numbers that move all the time."""
        self.lvl = max(self.e.peak(), self.lvl * .8)
        self.lvl2 = max(self.e.peak2(), self.lvl2 * .8)
        now = time.monotonic()
        k = self.e.clip()
        if k & 1:
            self.clip_t = now
        if k & 2:
            self.clip2_t = now
        db = lambda v: round(min(1, max(0, (20 * math.log10(max(v, 1e-5)) + 60) / 60)), 3)
        return dict(t=self.e.timeline(), lvl=db(self.lvl), lvl2=db(self.lvl2) if self.mic2 else None,
                    clip=bool(self.clip_t and now - self.clip_t < 2), clip2=bool(self.clip2_t and now - self.clip2_t < 2), film=round(self.elapsed(self.filming), 1) if self.filming else None)

    def banner(self):
        if self.cams and not self.mics:
            return dict(text="No microphone found. Plug one in.")
        if self.muted_mic:
            return dict(text="The microphone is muted.", label="Unmute", cmd=["unmute"])
        if self.c["tab"] == "loop" and self.recovered and not self.layers:
            return dict(text="The loops of your last session were not saved, they are kept.", label="Open them", cmd=["load", self.recovered])
        if self.c["tab"] == "loop" and self.outs and self.kind() == "speaker":
            return dict(text="Use headphones: through the speakers, your loops get recorded again into each new layer.")
        if self.c["tab"] == "loop" and self.outs and self.mic and self.pair() not in self.c["lat"]:
            return dict(text="Headphone delay not measured yet: stacked loops may be slightly off.", label="Calibrate", cmd=["dialog", "calibrate"])

    def toast(self, text, label=None, cmd=None):
        self.event(dict(toast=text, label=label, cmd=cmd))

    def unmute(self):
        if self.mic:
            devices.run("pactl", "set-source-mute", self.mic, "0")

    # ---- settings
    def set(self, k, v):
        if k in CHOICES:
            if v not in CHOICES[k]:
                return
        elif k in RANGES:
            lo, hi = RANGES[k]; v = min(hi, max(lo, float(v)))
            v = v if k.endswith("vol") else int(v)
        elif k in ("countin", "metronome", "loopfilm", "monitor"):
            v = bool(v)
        else:
            return
        if k in ("mode", "bpm", "beats") and self.layers:
            return
        if k in ("layout", "fmt"):
            return self.set_layout(k, v)
        if k == "facing":
            return self.set_facing(v)
        self.c[k] = v; self.apply()
        self.wake.set()

    def apply(self):
        bl = round(SR * 60 / self.c["bpm"])
        if self.e.base() and self.beatlen:
            bl = self.beatlen                                   # a loop exists: its tempo is fixed
        tempo = self.c["mode"] == "tempo"
        self.e.set(int(self.lat() * SR / 1000), self.c["loopvol"], self.c["micvol"], int(self.c["monitor"]),
                   int(self.c["metronome"] and tempo), self.c["beats"], bl if tempo else 0.0)
        self.write()

    def write(self):
        tmp = CONF + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.c, f, indent=1)
        os.replace(tmp, CONF)

    def locked(self):
        return bool(self.filming or self.saving or self.lv)

    def set_layout(self, k, v):
        if self.locked() or self.c[k] == v:
            return
        was = self.c["layout"]
        self.c[k] = v
        if self.c["layout"] != "single" and not self.c["cam2"]:
            self.c["cam2"] = next((x[0] for x in self.cams if x[0] and x[0] != self.c["cam"] and x[2]), None)
        self.write()
        if (was == "single") != (self.c["layout"] == "single"):
            self.start_cam(1)
        self.refresh()

    def set_facing(self, v):
        if v == self.c["facing"] or self.locked():
            return
        self.c["facing"] = v; self.write()
        for i, n in enumerate(("cam", "cam2")):
            if self.c[n] == "pixel-wifi" and self.st.src[i].cam:
                self.st.src[i].close(); GLib.timeout_add(4000, lambda i=i: self.start_cam(i) and None)

    def swap(self):
        if not self.locked():
            self.c["cam"], self.c["cam2"] = self.c["cam2"], self.c["cam"]; self.write()
            self.start_cam(0); self.start_cam(1)

    def vkey(self, i):
        return f"{self.c['cam2' if i else 'cam']}|{self.c['fmt']}"

    def get_view(self, i):
        v = self.c["view"].get(self.vkey(i))
        return (int(v[0]), bool(v[1])) if v else (0, False)

    def turn(self, i, q, mirror=None):
        if self.locked() or i not in (0, 1):
            return
        r, m = self.get_view(i)
        self.c["view"][self.vkey(i)] = [(r + int(q)) % 4, m if mirror is None else bool(mirror)]
        self.write(); self.refresh()

    def refresh(self):
        if not self.filming:
            self.set_delays()
            self.st.configure(self.c["layout"], self.c["fmt"])
        for i in (0, 1):
            self.st.set_view(i, *self.get_view(i))

    def set_delays(self):
        for i, k in enumerate(("cam", "cam2")):
            self.st.src[i].delay = self.camdelay(self.c[k])

    def camdelay(self, cid):
        return self.c["camdelay"].get(cid, CAMDELAY.get(cid, 0))

    def set_camdelay(self, i, v):
        cid = self.c["cam2" if i else "cam"]
        if cid and not self.locked():
            self.c["camdelay"][cid] = min(2000.0, max(-500.0, float(v))); self.write(); self.set_delays()

    def set_gain(self, v, which=0):
        mic, g = (self.mic2, "gain2") if which else (self.mic, "gain")
        if mic:
            self.gain_t = time.monotonic()
            if getattr(self, g):
                setattr(self, g, [float(v), getattr(self, g)[1]])
            threading.Thread(target=devices.set_gain, args=(mic, float(v)), daemon=True).start()

    # ---- devices
    def scan(self):
        while not self.stop_scan.is_set():
            self.wake.clear()
            try:
                self.check_engine()
                if self.awake or self.layers or not self.cams:
                    m, o, c = devices.mics(), devices.outs(), devices.cameras()
                    post(self.found, m, o, c, devices.gain(self.mic), devices.gain(self.mic2))
                hold = self.awake or self.e.playing() or self.busy()
                # the headphones are only opened when the loops need them, the microphone only while someone looks
                need = hold and (self.c["tab"] == "loop" or self.layers or self.c["monitor"] or self.calib)
                if self.mic or self.out:
                    self.links = devices.wire(NODE, self.mic if hold else None, self.out if need else None, self.mic2 if hold and not self.calib else None)
            except Exception as e:
                print("scan:", e, file=sys.stderr, flush=True)
            self.wake.wait(1.5 if self.links[0] else .5 if self.awake else 5)

    def check_engine(self):
        """PipeWire was restarted: the engine is gone from its graph. The take and the loops are saved, then the service starts again."""
        gone = bool(devices.mics()) and not devices.ports("-i", NODE)
        self.deaf = self.deaf + 1 if gone else 0
        if self.deaf == 4:
            print("PipeWire restarted, starting again", flush=True)
            t = threading.Timer(130, os._exit, (1,)); t.daemon = True; t.start()
            post(lambda: (self.close(), os._exit(1)))

    def found(self, m, o, c, g, g2=None):
        if os.environ.get("LOOPER_TEST_NODES"):
            a, b, *x = os.environ["LOOPER_TEST_NODES"].split(","); m, o = [(a, "Test mic", False)] + [(y, "Test mic 2", False) for y in x], [(b, "Test headphones (headphones)", "wired")]
        old_kind = self.kind() if self.outs else None
        self.mics, self.outs = m, o
        pick = lambda items, want: want if want in [x[0] for x in items] else items[0][0] if items else None
        mic, out = pick(m, self.c["mic"]), pick(o, self.c["out"])
        mic2 = self.c["mic2"] if self.c["mic2"] in [x[0] for x in m] and self.c["mic2"] != mic else None
        if mic2 != self.mic2:
            if self.mic2 and not mic2 and self.c["mic2"]:
                self.mic2_lost()
            self.mic2 = mic2; self.wake.set()
        changed = (mic, out) != (self.mic, self.out) or (o and old_kind != self.kind())
        if out != self.out and self.out and self.e.recording() >= 0:
            self.cancel()
        if changed:
            self.wake.set()
        self.mic, self.out = mic, out
        self.muted_mic = any(x[0] == mic and x[2] for x in m)
        c = [(None, "No camera", None)] + c
        first, prev = not self.cams, {x[0]: x[2] for x in self.cams}
        self.cams = c
        if time.monotonic() - self.gain_t > 2:
            self.gain = list(g) if g else None
            self.gain2 = list(g2) if g2 and self.mic2 else None
        # a camera missing at startup (still being let go, unplugged) stays chosen: it starts by itself when it appears
        if changed:
            self.apply()
        if not self.awake:
            return
        if first or self.pending:
            self.pending = False
            self.refresh(); self.start_cam(0); self.start_cam(1)
            return
        for i, k in enumerate(("cam", "cam2")):
            cid, w = self.c[k], self.st.src[i].waiting
            if w and not self.locked() and not w():
                self.start_cam(i)                               # the program that held it has let it go
                continue
            if not cid or cid == "pixel-wifi" or (i and self.c["layout"] == "single"):
                continue
            now, was = next((x[2] for x in c if x[0] == cid), None), prev.get(cid)
            if was and now and was != now and not self.filming:
                self.start_cam(i)                               # same camera, other socket
            elif was and not now:
                self.st.src[i].close(); self.cam_error(i, "Camera unplugged. It comes back by itself when you plug it in.")
            elif now and not was:
                self.start_cam(i)                               # plugged back in

    def pick(self, k, v):
        """k: cam, cam2, mic, mic2, out"""
        if k == "mic2":
            if (v is None or v in [x[0] for x in self.mics]) and not self.locked() and self.e.recording() < 0:
                self.c["mic2"] = v or None; self.write()
                self.mic2 = v if v and v != self.mic else None; self.wake.set()
            return
        if k in ("mic", "out"):
            if v in [x[0] for x in (self.mics if k == "mic" else self.outs)] and self.e.recording() < 0 and not self.calib and (k == "out" or not self.locked()):
                setattr(self, k, v); self.c[k] = v; self.apply(); self.wake.set()
            return
        if k not in ("cam", "cam2") or self.locked() or v not in [x[0] for x in self.cams] or v == self.c[k]:
            return
        other = "cam2" if k == "cam" else "cam"
        if v and v == self.c[other]:                            # one camera cannot be opened twice: exchange them
            self.c[other] = self.c[k]; self.c[k] = v; self.write()
            self.start_cam(0); self.start_cam(1)
            return
        self.c[k] = v; self.write(); self.start_cam(int(k == "cam2"))

    def start_cam(self, i):
        k = "cam2" if i else "cam"
        cid, label, dev = next((x for x in self.cams if x[0] == self.c[k]), (None, "", None))
        if i and self.c["layout"] == "single" or not self.awake:
            cid = None
        self.camstate[i] = f"Starting {label}…" + (" The phone takes about twenty seconds." if cid and cid.startswith("pixel") else "") if cid else ""
        if self.c[k] and not cid and self.awake and self.cams and (not i or self.c["layout"] != "single"):
            self.camstate[i] = f"{self.c[k].split(':', 1)[-1]} is not plugged in. It starts by itself when you plug it in."
        self.set_delays()
        def go():
            if cid and self.c[k] == cid and self.awake:
                self.st.src[i].open(cid, dev, self.c["facing"])
            return False
        # the camera being released by the other slot needs a moment
        self.st.src[i].close()
        if not self.filming:
            self.st.blank()                                     # never leave the last picture of a camera that left
        GLib.timeout_add(250, go)
        self.refresh()

    def cam_error(self, i, text):
        self.camstate[i] = text

    def cam_live(self, i):
        self.camstate[i] = ""

    # ---- recording
    def toggle_film(self):
        if self.saving or self.measuring:
            return
        return self.stop_film() if self.filming else self.start_film()

    def film(self, on):
        """What the button said when it was pressed: two pages pressing Record together start one take."""
        if bool(on) != bool(self.filming):
            self.toggle_film()

    def start_film(self, stem=None):
        measure = stem is not None
        if not self.mic or self.calib:
            return self.toast("No microphone." if not self.mic else "Wait for the measure to end.")
        if self.c["cam"] and not self.st.live(0):
            self.toast("The camera gives no picture yet." if self.camstate[0].startswith("Starting") else
                       "No picture from the camera. Pick another one, or “No camera” to record the sound only.")
            return False
        os.makedirs(VIDEO, exist_ok=True)
        if shutil.disk_usage(VIDEO).free < 2e9:
            self.toast("Less than 2 GB free: make room before recording."); return False
        stem = stem or os.path.join(VIDEO, time.strftime("%Y-%m-%d %H-%M-%S"))
        f = dict(t=time.monotonic(), stem=stem, raw=stem + ".part.f32", video=None, meta=stem + ".part.json", marks=[], sound=self.c["sound"], paused=None, pause_ns=0)
        if self.e.perf_start(f["raw"].encode()):
            self.toast("Cannot write in " + VIDEO); return False
        if self.lv and not measure:
            self.take_film(f)
        elif self.c["cam"] and self.st.mix:
            self.close_lv()
            f["video"] = stem + ".part.mkv"
            try:
                self.st.record(f["video"])
            except GLib.Error as x:
                f["video"] = None
                self.toast("Video encoder unavailable, recording the sound only: " + x.message)
        self.filming = f
        def meta():                                             # enough to rebuild the take after a crash
            if self.filming is f:
                with open(f["meta"] + ".tmp", "w") as m:
                    json.dump(dict(audio=self.e.perf_begin(), video=self.st.first, ch=CH, sound=f["sound"], marks=f["marks"]), m)
                os.replace(f["meta"] + ".tmp", f["meta"])
        f["save_meta"] = meta
        meta(); GLib.timeout_add(1500, lambda: meta() and None)
        self.disk()
        return True

    def pause_ns(self, f):
        return f["pause_ns"] + (time.monotonic_ns() - f["paused"] if f["paused"] else 0)

    def elapsed(self, f):
        return time.monotonic() - f["t"] - self.pause_ns(f) / 1e9

    def pause(self):
        """Pause or go on: one file, the paused time left out of the sound, the picture and the markers."""
        f = self.filming
        if not f or self.measuring:
            return
        now = time.monotonic_ns()
        if f["paused"]:
            f["pause_ns"] += now - f["paused"]; f["paused"] = None
            self.e.perf_pause(0); self.st.pause(False, now)
        else:
            f["paused"] = now
            self.e.perf_pause(1); self.st.pause(True, now)

    def mic2_lost(self):
        self.toast("The second microphone is gone: its track is silent until you plug it back in.")

    def mark(self):
        """A marker in the take (podcast chapters, the good part of a song): in the file and in its tracks folder."""
        f = self.filming
        if f and not self.measuring:
            f["marks"].append(time.monotonic_ns() - self.pause_ns(f)); f["save_meta"]()
            t = self.elapsed(f)
            self.toast(f"Marker {len(f['marks'])} at {int(t // 60)}:{int(t % 60):02d}")

    def stop_film(self):
        f, self.filming = self.filming, None
        then = f.get("then")
        self.saving += 1
        f["paused"] = None                                      # a pause at the very end is simply the end
        self.e.perf_pause(0)
        perf = self.e.perf_end()
        perf[1] -= f["pause_ns"]
        wait = self.st.detach() if f["video"] else None         # now: a layer may start filming at once
        self.unfilmed(f, "The take was stopped while a layer was being recorded: that layer has no video.")
        if f.get("jobs") and f["pause_ns"]:
            self.toast("This take was paused: the layers recorded during it have no video."); f["jobs"] = {}                                # the sound's clock without the pauses, for the picture's retiming
        clips = ({}, 0)
        self.cutting += 1
        def work():
            nonlocal clips
            err, out, tracks, short = None, None, None, None
            try:
                first = wait() if wait else None
                out = f["stem"] + (".mov" if first else ".wav")
                tracks, short = mux(f["raw"], perf, out, f["video"], first, CH, "raw" if then else f["sound"], f["marks"])
                if f.get("jobs") and f["video"]:                # loops recorded during the take: each gets its part of the picture
                    clips = f["clips"] = cut_layers(f["video"], first, f["jobs"])
                if short is not None:
                    err = f"Saved {os.path.basename(out)}, but too quiet to reach the level asked: {short} LUFS. Raise the gain next time."
                for k in ("raw", "meta"):
                    if os.path.exists(f[k]):
                        os.remove(f[k])
                if f["video"] and first:
                    os.remove(f["video"])
                elif f["video"]:
                    err = "The picture could not be finished, the sound is saved."
                if perf[3]:
                    err = f"{perf[3] / SR:.1f} s of sound could not be written in time."
            except Exception as x:
                err = f"Could not finish the file ({x}). The raw recording is kept in {VIDEO}."
            post(done, err, out, tracks)
        def done(err, out, tracks):
            self.saving -= 1
            self.clips_ready(*clips)
            if then:
                return then(err, out)
            self.list_takes()
            if err:
                self.toast(err)
            else:
                self.toast("Saved " + os.path.basename(out) + (", and each track apart" if tracks else ""), "Show", ["show_take", os.path.basename(out)])
        self.save_thread = threading.Thread(target=work); self.save_thread.start()

    def recover(self):
        """Takes cut by a crash: rebuild them from what is on disk."""
        n = 0
        for raw in glob.glob(os.path.join(glob.escape(VIDEO), "*.part.f32")):
            stem = raw[:-len(".part.f32")]
            try:
                if (self.filming or {}).get("raw") == raw or os.path.getsize(raw) < 48000:
                    continue
                m = json.load(open(stem + ".part.json")) if os.path.exists(stem + ".part.json") else {}
                v = stem + ".part.mkv"
                ok = os.path.exists(v) and os.path.getsize(v) > 10000 and m.get("video") and m.get("audio")
                ch = int(m.get("ch", 1))
                mux(raw, (m.get("audio", 0), 0, 0, 0, sounding(raw, ch)), stem + (" recovered.mov" if ok else " recovered.wav"), v if ok else None,
                    m.get("video"), ch, m.get("sound", "raw"), m.get("marks", []))
                for x in (raw, v, stem + ".part.json"):
                    if os.path.exists(x):
                        os.remove(x)
                n += 1
            except Exception as e:
                print("recover:", e, file=sys.stderr, flush=True)
        if n:
            post(lambda: (self.list_takes(), self.toast(f"{n} interrupted take{'s' * (n > 1)} recovered.")))

    def measure(self):
        """Five claps filmed for 12 seconds."""
        if self.locked() or self.measuring or self.c["layout"] != "single" or not self.st.live(0):
            return
        cid, old = self.c["cam"], self.camdelay(self.c["cam"])
        if not self.start_film(os.path.join(GLib.get_tmp_dir(), f"camera-clap-{os.getpid()}")):
            return
        self.measuring = True
        f = self.filming
        def fin(err, out):
            def work():
                try:
                    ms, why = (None, err) if err or not out else sync.measure(out)
                except Exception as x:
                    ms, why = None, str(x)
                if out and os.path.exists(out):
                    os.remove(out)
                post(res, ms, why)
            threading.Thread(target=work, daemon=True).start()
        def res(ms, why):
            self.measuring = False
            if ms is None:
                return self.toast(f"Not measured: {why}.")
            new = max(-500, min(2000, old + ms))
            self.c["camdelay"][cid] = new; self.write(); self.set_delays()
            self.toast(f"Camera delay: {new:.0f} ms (was {old:.0f}, picture read {ms:+.0f} ms, precise to one picture).")
        f["then"] = fin
        GLib.timeout_add(12000, lambda: self.filming is f and self.stop_film() and None)

    # ---- files (shown on the PC that runs the cameras)
    def list_takes(self):
        fs = [f for e in ("mp4", "mov", "mkv", "wav") for f in glob.glob(os.path.join(glob.escape(VIDEO), "*." + e)) if ".part." not in f]
        fs.sort(key=os.path.getmtime, reverse=True)
        self.takes = [os.path.basename(f) for f in fs[:30]]
        todo = [n for n in self.takes if n not in self.probed]
        if todo:
            for n in todo:
                self.probed[n] = None
            threading.Thread(target=self.probe, args=(todo,), daemon=True).start()

    def extras(self, n):
        """What "<take> tracks/" holds: the tracks, then markers.txt."""
        try:
            have = set(os.listdir(os.path.join(VIDEO, os.path.splitext(n)[0] + " tracks")))
        except OSError:
            return []
        return [f for f in ("Microphone.wav", "Microphone 2.wav", "Loops.wav", "markers.txt") if f in have]

    def probe(self, names):
        """(seconds, bytes, name) of each take, for the list."""
        for n in names:
            p = os.path.join(VIDEO, n)
            try:
                d = float(devices.run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p, timeout=10).strip() or 0)
                r = (round(d, 1), os.path.getsize(p), n)
            except (OSError, ValueError):
                r = (None, None, n)
            post(lambda n=n, r=r: self.probed.__setitem__(n, r))

    @property
    def saved_cache(self):
        now = time.monotonic()
        if now - getattr(self, "_st", 0) > 2:
            self._sv, self._st = self.saved(), now
        return self._sv

    def path(self, name):
        p = os.path.join(VIDEO, str(name))
        if name in self.takes and os.path.isfile(p):
            return p
        self.list_takes(); self.toast("This take is gone.")

    def play_take(self, name):
        if p := self.path(name):
            self.spawn("gio", "open", p)

    def show_take(self, name):
        if p := self.path(name):
            self.reveal(p)

    def show_dir(self):
        os.makedirs(VIDEO, exist_ok=True); self.spawn("gio", "open", VIDEO)

    def show_loops(self, name):
        if name in self.saved():
            self.reveal(os.path.join(MUSIC, name, "mix.wav"))

    def trash_take(self, name):
        if p := self.path(name):
            try:
                Gio.File.new_for_path(p).trash(None); self.toast("Moved to the trash: " + os.path.basename(p))
                t = os.path.splitext(p)[0] + " tracks"
                if os.path.isdir(t):
                    Gio.File.new_for_path(t).trash(None)
            except GLib.Error as e:
                self.toast("Not deleted: " + e.message)
            self.list_takes()

    def spawn(self, *a):
        # its own unit: a player outlives a restart of this service
        subprocess.Popen(["systemd-run", "--user", "-q", "--collect", "--", *a], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def reveal(self, p):
        self.spawn("gdbus", "call", "--session", "--dest", "org.freedesktop.FileManager1", "--object-path", "/org/freedesktop/FileManager1",
                   "--method", "org.freedesktop.FileManager1.ShowItems", GLib.Variant("as", [GLib.filename_to_uri(p, None)]).print_(False), "")

    # ---- end
    def close(self):
        """Nothing is lost when the service stops: the take is finished, unsaved loops are saved."""
        self.stop_scan.set(); self.wake.set()
        self.cancel()
        self.close_lv(now=True)                                 # each layer's video before the loops are saved
        f = self.filming
        if f:
            self.stop_film()
            if f.get("jobs"):                                   # loops recorded during the take: their videos before saving
                self.save_thread.join(540)
                self.cutting += 1; self.clips_ready(*f.get("clips", ({}, 0)))
        try:
            if self.dirty and any(self.e.state(s) == READY for s in self.layers):
                self.save()
            self.forget_unsaved()
        except Exception as e:
            print("loops not saved:", e, file=sys.stderr, flush=True)
        if self.saving:
            self.save_thread.join(540)                         # a take of several hours takes minutes to finish
        self.st.close()
        devices.pixel_off()                                     # waits: the phone must not go on filming
        self.e.quit()
