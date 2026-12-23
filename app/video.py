"""Cameras, layout, preview and video file (GStreamer). The sound never goes through here: the engine writes it, and
both are joined at the end from their timestamps on the same system clock.

Each camera has its own pipeline, so one that stops never stops the other or the recording. Pictures are stamped with
the moment they were taken (arrival minus the camera's delay), then rotated, cropped to fill, and laid out."""
import json, os, re, subprocess, threading, time
import gi
gi.require_version("Gst", "1.0"); gi.require_version("GstApp", "1.0")
from gi.repository import GLib, Gst, GstApp
import devices
from util import post
Gst.init(None)
VIEWS = {"horizontal": (1280, 720), "vertical": (608, 1080)}      # the preview, the file is always full size
SIZES = {"horizontal": (1920, 1080), "vertical": (1080, 1920)}


def boxes(layout, fmt):
    """[(x, y, w, h)] of the cameras in the picture"""
    W, H = SIZES[fmt]
    if layout == "side":
        return [(0, 0, W // 2, H), (W // 2, 0, W // 2, H)] if fmt == "horizontal" else [(0, 0, W, H // 2), (0, H // 2, W, H // 2)]
    if layout == "corner":
        w, h = (512, 288) if fmt == "horizontal" else (360, 480)
        return [(0, 0, W, H), (W - w - 32, H - h - 32, w, h)]
    return [(0, 0, W, H)]


class Source:
    def __init__(self, studio, i):
        self.st, self.i, self.gen, self.pipe, self.cam, self.frames, self.delay = studio, i, 0, None, None, 0, 0
        self.est = self.waiting = None          # waiting(): what holds the camera is still there

    def open(self, cid, dev, facing):
        self.close()
        self.gen += 1
        self.cam = cid
        if cid:
            threading.Thread(target=self._open, args=(self.gen, cid, dev, facing), daemon=True).start()

    def fail(self, gen, text):
        post(lambda: gen == self.gen and self.st.on_error(self.i, text) and None)

    def _open(self, gen, cid, dev, facing):
        if cid == "pixel-wifi":
            host, port = devices.pixel_udp()
            if devices.udp_busy(port):          # checked before waking the phone up
                self.waiting = lambda: devices.udp_busy(port)
                return self.fail(gen, "The Pixel Wi-Fi stream is taken by OBS. It starts by itself once OBS is closed.")
            ok, msg = devices.pixel_on(facing, lambda: gen == self.gen)
            if gen != self.gen:
                return
            if not ok:
                return self.fail(gen, "Pixel not reachable over Wi-Fi: " + msg[0])
            src = (f"udpsrc address={host} port={port} buffer-size=2097152 caps=video/mpegts,systemstream=true,packetsize=188 "
                   "! tsdemux latency=40 ! h264parse ! avdec_h264 max-threads=2")
        else:
            if cid == "pixel-usb" and not dev:
                if not devices.phone_on_cable():        # never switch the phone's USB mode over the air
                    return self.fail(gen, "Pixel not found over USB. Plug the cable in, then pick the camera again.")
                ok, msg = devices.pixel_cam("uvc-on")
                for _ in range(16):
                    dev = next((d for c, _, d in devices.cameras() if c == cid and d), None)
                    if dev or not ok or gen != self.gen:
                        break
                    time.sleep(.5)
                if not dev:
                    return self.fail(gen, "The Pixel did not switch to webcam mode: " + msg[0])
            who = devices.user_of(dev)
            if who:
                self.waiting = lambda: devices.user_of(dev)
                return self.fail(gen, f"This camera is used by {who}. It starts by itself once it is closed there.")
            f = devices.camera_format(dev)
            if not f:
                return self.fail(gen, "This camera gives no usable picture.")
            fmt, w, h, fps = f
            caps = f"width={w},height={h},framerate={fps}/1"
            src = f"v4l2src device={dev} ! " + (f"image/jpeg,{caps} ! jpegdec" if fmt == "MJPG" else
                                                f"video/x-raw,format={'YUY2' if fmt == 'YUYV' else fmt},{caps}")
        post(self._build, gen, src)

    def _build(self, gen, src):
        if gen != self.gen:
            return
        try:
            self.pipe = Gst.parse_launch(f"{src} ! queue max-size-buffers=3 leaky=downstream ! "
                                         "appsink name=app emit-signals=true sync=false max-buffers=3 drop=true")
        except GLib.Error as e:
            return self.fail(gen, e.message)
        self.pipe.use_clock(Gst.SystemClock.obtain())           # CLOCK_MONOTONIC, like PipeWire
        self.pipe.get_by_name("app").connect("new-sample", self._sample, gen)
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", lambda _, m: self._lost(gen, "Camera stopped: " + m.parse_error()[0].message))
        bus.connect("message::eos", lambda *_: self._lost(gen, "Camera stopped."))
        self.frames = 0
        self.seen = time.monotonic()
        self.pipe.set_state(Gst.State.PLAYING)
        GLib.timeout_add(1000, self._watch, gen)

    def _lost(self, gen, text):
        if gen == self.gen:
            self.frames = 0
            self.st.on_error(self.i, text)

    def _watch(self, gen):
        """A stream that goes quiet says so, and its message leaves when the pictures come back."""
        if gen != self.gen:
            return False
        quiet = time.monotonic() - self.seen
        if quiet > (4 if self.frames else 12):
            self.st.on_error(self.i, "No picture from this camera. Waiting for it to come back…")
            self.frames = 0
        return True

    def _sample(self, sink, gen):
        s = sink.emit("pull-sample")
        if not s or gen != self.gen:
            return Gst.FlowReturn.OK
        b = s.get_buffer()
        now = time.monotonic_ns()
        # the phone's stream is stamped ahead by its muxer: arrival time is the only one tied to our clock
        t = self._smooth(now) if self.cam == "pixel-wifi" or b.pts == Gst.CLOCK_TIME_NONE else sink.get_base_time() + b.pts
        self.seen = now / 1e9
        self.frames += 1
        if self.frames == 1:
            post(lambda: self.st.on_live(self.i) and None)
        self.st.push(self.i, b, s.get_caps(), t - int(self.delay * 1e6))
        return Gst.FlowReturn.OK

    def _smooth(self, now):
        """Wi-Fi pictures come in bursts (one stall a second): put them back on the camera's own steady pace.
        The estimate follows the arrivals slowly; a real hole or a catch-up beyond 0.4 s starts again from now."""
        e = getattr(self, "est", None)
        p = getattr(self, "period", 33_333_333)
        if e is None or abs(now - e - p) > 400_000_000:
            self.est, self.period = now, 33_333_333
        else:
            err = now - e - p
            self.period = min(70_000_000, max(15_000_000, p + err * .0005))
            self.est = int(e + p + err * .03)
        return self.est

    def close(self):
        self.gen += 1
        self.est = self.waiting = None
        off = self.cam == "pixel-wifi"
        if self.pipe:
            self.pipe.get_bus().remove_signal_watch()
            self.pipe.set_state(Gst.State.NULL)
            self.pipe = None
        self.frames = 0
        self.cam = None
        if off:                                 # by the time it runs, another slot may want the phone again
            threading.Thread(target=devices.pixel_off, args=(lambda: any(x.cam == "pixel-wifi" for x in self.st.src),)).start()


class Studio:
    def __init__(self, on_picture, on_error, on_live):
        self.on_picture, self.on_error, self.on_live, self.watched = on_picture, on_error, on_live, False
        self.src = [Source(self, 0), Source(self, 1)]
        self.view = [(0, False), (0, False)]
        self.mix, self.base, self.apps, self.caps, self.last_in = None, 0, [], [None, None], [0, 0]
        self.rec, self.first, self.last, self.written, self.out = None, None, None, 0, 0
        self.pauses = []                                         # [start, end or None] in ns: pictures taken then are left out
        self.layout, self.fmt = None, None
        self.lock, self.mlock = threading.Lock(), threading.Lock()

    def live(self, i=0):
        return bool(self.src[i].pipe and self.src[i].frames)

    @property
    def any_live(self):
        return self.live(0) or (self.layout != "single" and self.live(1))

    def configure(self, layout, fmt):
        """(Re)build the picture. Never during a recording."""
        if self.rec or (layout, fmt) == (self.layout, self.fmt) and self.mix:
            return
        self._drop()
        self.layout, self.fmt = layout, fmt
        W, H = SIZES[fmt]
        bx = boxes(layout, fmt)
        br = []
        for i, (x, y, w, h) in enumerate(bx):
            br.append(f"appsrc name=src{i} is-live=true format=time do-timestamp=false max-bytes=0 block=false "
                      f"! queue leaky=downstream max-size-buffers={40 if len(bx) > 1 else 2} max-size-bytes=0 max-size-time=0 "
                      f"! videoconvert n-threads=2 ! video/x-raw,format=I420 ! videoflip name=rot{i} ! videoflip name=mir{i} "
                      f"! aspectratiocrop aspect-ratio={w}/{h} ! videoscale n-threads=2 ! video/x-raw,format=I420,width={w},height={h},pixel-aspect-ratio=1/1 "
                      f"! " + (f"queue max-size-buffers=4 ! comp.sink_{i}" if len(bx) > 1 else "t."))
        tail = ("tee name=t t. ! queue max-size-buffers=1 leaky=downstream ! valve name=valve drop=true ! videoscale n-threads=2 "
                f"! video/x-raw,width={VIEWS[fmt][0]},height={VIEWS[fmt][1]},pixel-aspect-ratio=1/1 ! jpegenc quality=82 "
                "! appsink name=view emit-signals=true sync=false async=false max-buffers=1 drop=true "
                "t. ! queue max-size-buffers=8 leaky=downstream ! appsink name=app emit-signals=true sync=false max-buffers=8 drop=true ")
        if len(bx) > 1:
            pads = " ".join(f"sink_{i}::xpos={x} sink_{i}::ypos={y} sink_{i}::zorder={i}" for i, (x, y, w, h) in enumerate(bx))
            lat = int((max(s.delay for s in self.src) + 120) * 1e6)
            tail = (f"compositor name=comp background=black force-live=true ignore-inactive-pads=true latency={max(0, lat)} {pads} "
                    f"! video/x-raw,format=I420,width={W},height={H},framerate=30/1 ! ") + tail
        p = Gst.parse_launch(tail + " ".join(br))
        p.use_clock(Gst.SystemClock.obtain())
        p.set_start_time(Gst.CLOCK_TIME_NONE)
        base = time.monotonic_ns()
        p.set_base_time(base)
        p.get_by_name("app").connect("new-sample", self._sample)
        bus = p.get_bus(); bus.add_signal_watch()
        bus.connect("message::error", lambda _, m: self.on_error(0, "Picture error: " + m.parse_error()[0].message))
        p.get_by_name("view").connect("new-sample", self._view)
        with self.mlock:
            self.mix, self.base, self.caps, self.last_in = p, base, [None, None], [0, 0]
            self.apps = [p.get_by_name(f"src{i}") for i in range(len(bx))]
        for i in range(len(bx)):
            self.set_view(i, *self.view[i])
        self.watch(self.watched)
        p.set_state(Gst.State.PLAYING)

    def watch(self, on):
        """No page open: no preview is compressed."""
        self.watched = on
        if self.mix:
            self.mix.get_by_name("valve").set_property("drop", not on)

    def _view(self, sink):
        s = sink.emit("pull-sample")
        if s:
            b = s.get_buffer()
            self.on_picture(b.extract_dup(0, b.get_size()))
        return Gst.FlowReturn.OK

    def blank(self):
        if not self.rec:
            self._drop()

    def _drop(self):
        with self.mlock:
            p, self.mix, self.apps = self.mix, None, []
        if p:
            p.get_bus().remove_signal_watch()
            p.set_state(Gst.State.NULL)

    def set_view(self, i, rot, mirror):
        self.view[i] = (rot % 4, mirror)
        if self.mix and self.mix.get_by_name(f"rot{i}"):
            self.mix.get_by_name(f"rot{i}").set_property("video-direction", rot % 4)
            self.mix.get_by_name(f"mir{i}").set_property("video-direction", 4 if mirror else 0)

    def push(self, i, buf, caps, t):
        with self.mlock:
            if i >= len(self.apps):
                return
            pts = t - self.base
            if pts <= self.last_in[i]:
                if self.last_in[i] - pts > 1e9:
                    self.last_in[i] = 0
                return
            if caps is not None and (self.caps[i] is None or not caps.is_equal(self.caps[i])):
                self.apps[i].set_property("caps", caps); self.caps[i] = caps
            self.last_in[i] = pts
            c = buf.copy()
            c.pts = pts
            c.dts = c.duration = Gst.CLOCK_TIME_NONE
            self.apps[i].emit("push-buffer", c)

    def _sample(self, sink):
        s = sink.emit("pull-sample")
        if not s:
            return Gst.FlowReturn.OK
        self.out += 1
        with self.lock:
            if self.rec:
                b = s.get_buffer()
                t = self.base + b.pts
                if self.first is None:
                    self.first = t
                    self.rsrc.set_property("caps", s.get_caps())
                if any(a <= t and (e is None or t < e) for a, e in self.pauses):
                    return Gst.FlowReturn.OK                    # taken during a pause (a late camera's pictures included)
                if self.last is None or t > self.last:
                    self.last = t
                    self.written += 1
                    c = b.copy()
                    c.pts = t - self.first - sum(e - a for a, e in self.pauses if e is not None and e <= t)
                    c.dts = c.duration = Gst.CLOCK_TIME_NONE
                    self.rsrc.emit("push-buffer", c)
        return Gst.FlowReturn.OK

    def record(self, path):
        if self.rec:
            raise RuntimeError("already recording")              # never drop a pipeline that is still playing
        enc = "vah264enc rate-control=cqp qpi=21 qpp=23 key-int-max=60 b-frames=0" if Gst.ElementFactory.find("vah264enc") else \
            "openh264enc bitrate=14000000"
        p = Gst.parse_launch("appsrc name=src format=time is-live=true do-timestamp=false max-bytes=0 ! queue max-size-buffers=90 "
                             f"max-size-bytes=0 max-size-time=0 leaky=downstream ! videorate ! video/x-raw,framerate=30/1 ! videoconvert n-threads=2 "
                             f"! video/x-raw,format=NV12 ! {enc} ! h264parse "
                             f"! matroskamux ! filesink location=\"{path}\"")
        self.rsrc = p.get_by_name("src")
        p.set_state(Gst.State.PLAYING)
        with self.lock:
            self.first = self.last = None
            self.written, self.pauses = 0, []
            self.rec = p

    def pause(self, on, now):
        with self.lock:
            if on and not (self.pauses and self.pauses[-1][1] is None):
                self.pauses.append([now, None])
            elif not on and self.pauses and self.pauses[-1][1] is None:
                self.pauses[-1][1] = now

    def rec_error(self):
        m = self.rec and self.rec.get_bus().pop_filtered(Gst.MessageType.ERROR)
        return m.parse_error()[0].message if m else None

    def finish(self):
        """Blocks until the file is closed. Returns the system time (ns) of the first picture, or None."""
        return self.detach()()

    def detach(self):
        """Stops feeding the file now (a new recording may start at once); the returned call closes it and blocks like finish."""
        with self.lock:
            p, src, first, n, self.rec = self.rec, getattr(self, "rsrc", None), self.first, self.written, None
        def wait():
            if not p:
                return None
            src.emit("end-of-stream")
            m = p.get_bus().timed_pop_filtered(15 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
            p.set_state(Gst.State.NULL)
            return first if m and m.type == Gst.MessageType.EOS and n else None
        return wait

    def close(self):
        for s in self.src:
            s.close()
        self._drop()


def clip(video, first, start, audio, out):
    """A loop's own video: the picture filmed while it was recorded (from `start`, system ns, for as long as its sound),
    and its sound, exactly the loop. Re-encoded so that it starts on the right picture, not on a keyframe."""
    import wave
    import numpy as np
    d, off = len(audio) / 48000, (start - first) / 1e9
    w = os.path.splitext(out)[0] + ".part.wav"
    try:
        with wave.open(w, "wb") as f:
            f.setnchannels(1); f.setsampwidth(3); f.setframerate(48000)
            f.writeframes((np.clip(audio, -1, 1) * 8388607).astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
        if off > 0:
            # start on the frame holding the cut moment, not just after it: seeking between two frames
            # drops that picture, the layer comes out one frame short and loops drift 33 ms per turn
            ss, pad = f"{int(off * 30) / 30:.6f}", "tpad=stop_mode=clone:stop_duration=2,setpts=PTS-STARTPTS,"
        else:
            ss, pad = None, f"tpad=start_mode=clone:start_duration={-off:.4f}:stop_mode=clone:stop_duration=2,"
        enc = "libx264" if "libx264" in subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout else "libopenh264"
        tmp = os.path.splitext(out)[0] + ".part.mov"
        ff(*(["-ss", ss] if ss is not None else []), "-i", video, "-i", w, "-map", "0:v", "-map", "1:a", "-vf", pad + "format=yuv420p",
           "-t", f"{d:.6f}", "-frames:v", str(round(d * 30)), "-c:v", enc, *(["-preset", "veryfast", "-crf", "18"] if enc == "libx264" else ["-b:v", "12M"]),
           "-af", "pan=stereo|c0=c0|c1=c0", "-c:a", "pcm_s24le", "-movflags", "+faststart", tmp)
        os.replace(tmp, out)
    finally:
        for x in (w, os.path.splitext(out)[0] + ".part.mov"):
            if os.path.exists(x):
                os.remove(x)


def ff(*a):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *a], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "ffmpeg failed")


TRACKS = ("Microphone", "Microphone 2", "Loops")
# Spotify and YouTube play music at -14 LUFS, Apple Podcasts asks -16 LUFS; both want peaks under -1 dB
SOUND = {"music": (-14, "", (-12, 20)), "podcast": (-16, "highpass=f=80,acompressor=threshold=0.063:ratio=3:attack=10:release=200,", (-12, 24))}
LIMIT = "alimiter=limit={}:level=disabled:latency=true:attack=5:release=60"


def loudness(src, af):
    """Integrated loudness (LUFS) of what af makes of src, or None for silence."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", *src, "-af", af + "ebur128=framelog=quiet", "-f", "null", "-"],
                       capture_output=True, text=True)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
    return float(m[-1]) if m and float(m[-1]) > -60 else None


def stamp(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:04.1f}"


def mux(raw, perf, out, video=None, video_first=None, ch=1, sound="raw", markers=()):
    """Float sound (+ picture) -> .wav or .mov (H.264 untouched, 24-bit PCM, two identical channels: Apple Podcasts refuses
    a one-channel WAV). raw holds ch interleaved channels (microphone, second microphone, loops), mixed here; with more than
    one of them, a level change or markers, "<take> tracks/" keeps each one untouched, on the same time as the take.
    Returns (that folder or None, the level reached in LUFS when the sound was too quiet for the target, else None).
    The file is written as "<take>.part.<ext>" and only renamed once whole: a full disk never leaves a cut take listed."""
    first, last, frames = perf[:3]
    has = perf[4] if len(perf) > 4 and ch > 1 else (1 << ch) - 1
    src = ["-f", "f32le", "-ar", "48000", "-ac", str(ch), "-i", raw]
    ratio, trim = 1.0, []
    start = first
    if video and video_first:
        if last > first and frames > 48000 * 20:                # microphone clock against the system clock:
            # the picture is retimed, the sound stays as it was played
            ratio = frames / 48000 / ((last - first) / 1e9)
            ratio = ratio if abs(ratio - 1) < .001 else 1.0
        d = (video_first - first) / 1e9
        trim = [f"atrim=start={d:.4f}", "asetpts=PTS-STARTPTS"] if d > 0 else [f"adelay={-d * 1000:.2f}:all=1"]
        start = video_first
    pre = ",".join(trim) + "," if trim else ""
    mix = "pan=mono|c0=" + "+".join(f"c{i}" for i in range(ch)) + "," if ch > 1 else ""
    target, clean, (lo, hi) = SOUND.get(sound, (None, "", (0, 0)))
    af = pre + mix + clean
    short = None
    if target is not None:
        i = loudness(src, af + "pan=stereo|c0=c0|c1=c0,")       # measured as delivered: two channels read 3 dB louder than one
        if i is not None and target - i > hi + 1:
            short = round(i + hi)                               # too quiet to be raised that far without raising the noise too
        af += f"volume={min(hi, max(lo, target - i)):.2f}dB," if i is not None else ""
        # limited at 192 kHz: the peaks between samples (true peak) stay under -1 dB too
        af += "aresample=192000," + LIMIT.format(0.84) + ",aresample=48000"
    else:
        af += LIMIT.format(0.94)
    af += ",pan=stereo|c0=c0|c1=c0"
    folder = None
    used = [i for i in range(ch) if has >> i & 1]
    if ch > 1 and (len(used) > 1 or target is not None) or markers:
        folder = os.path.splitext(out)[0] + " tracks"
        os.makedirs(folder, exist_ok=True)
        outs = []
        for i in used if ch > 1 else []:
            outs += ["-map", "0:a", "-af", pre + f"pan=mono|c0=c{i}", "-c:a", "pcm_s24le", "-rf64", "auto", os.path.join(folder, TRACKS[i] + ".wav")]
        if outs:
            ff(*src, *outs)
        if markers:
            with open(os.path.join(folder, "markers.txt"), "w") as f:
                f.writelines(f"{stamp(max(0, (m - start) / 1e9))}  Marker {k}\n" for k, m in enumerate(markers, 1))
    base, ext = os.path.splitext(out)
    tmp = base + ".part" + ext
    try:
        if not (video and video_first):
            ff(*src, "-af", af, "-c:a", "pcm_s24le", "-rf64", "auto", tmp)              # past 4 GB (4 h) a WAV must be RF64
        else:
            _picture(src, af, tmp, video, ratio, markers, start)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return folder, short


def _picture(src, af, out, video, ratio, markers, start):
    meta = []
    if markers:
        mf = os.path.splitext(out)[0] + ".chapters.txt"
        with open(mf, "w") as f:
            f.write(";FFMETADATA1\n")
            ts = [max(0, int((m - start) / 1e6)) for m in markers]
            names = [f"Marker {k}" for k in range(1, len(ts) + 1)]
            if ts[0] > 0:                                       # QuickTime chapters run back to back from the start
                ts, names = [0] + ts, ["Start"] + names
            for name, a, b in zip(names, ts, ts[1:] + [ts[-1] + 1000]):
                f.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={a}\nEND={max(a + 1, b)}\ntitle={name}\n")
        meta = ["-f", "ffmetadata", "-i", mf]
    try:
        # no -shortest: a camera lost before the end must never cut the sound (the last picture stays on screen)
        ff("-itsscale", f"{ratio:.9f}", "-i", video, *src, *meta, "-map", "0:v", "-map", "1:a", *(["-map_chapters", "2"] if meta else []),
           "-c:v", "copy", "-af", af, "-c:a", "pcm_s24le", "-movflags", "+faststart", out)
    finally:
        if meta:
            os.remove(mf)
