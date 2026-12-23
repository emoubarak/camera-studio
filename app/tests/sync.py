"""Picture against sound: a flash and a chirp start at the same instant, through a fake Pixel stream and a virtual mic.
python3 tests/sync.py [single|side|pause|layer]   (layer: a loop's own video, cut on the audio clock, against its sound)"""
import os, sys, subprocess, tempfile, time, threading
import numpy as np
R = os.path.dirname(os.path.dirname(os.path.realpath(__file__))); sys.path.insert(0, R)
sh = lambda *a: subprocess.run(a, capture_output=True, text=True).stdout.strip()
import devices
devices.pixel_cam = lambda *a, **k: (True, ["ok"])
devices.udp_busy = lambda p: False
devices.pixel_udp = lambda: ("127.0.0.1", 23999)
from gi.repository import GLib
import video, engine
mod = sh("pactl", "load-module", "module-null-sink", "sink_name=gltest-sync", "rate=48000", "channels=2")
LAYOUT = sys.argv[1] if len(sys.argv) > 1 else "single"
PAUSE, LAYER = LAYOUT == "pause", LAYOUT == "layer"                          # a 1.6 s pause in the middle: sound and picture must stay together after it
LAYOUT = "single" if PAUSE or LAYER else LAYOUT
loop = GLib.MainLoop(); d = tempfile.mkdtemp(); bad = [1]
def go():
    try:
        E = engine.Engine("gltest-sync-l"); E.set(0, 1, 1, 0, 0, 4, 0); time.sleep(1)
        print(devices.wire("gltest-sync-l", "gltest-sync", "gltest-sync"))
        ff = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-use_wallclock_as_timestamps", "1", "-probesize", "32", "-fflags", "nobuffer", "-f", "rawvideo", "-pix_fmt", "gray",
            "-s", "320x240", "-r", "30", "-i", "-", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", "15",
            "-flush_packets", "1", "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts", "udp://127.0.0.1:23999?pkt_size=1316"], stdin=subprocess.PIPE)
        start = [None]
        def film():                             # a white picture while the engine plays its chirp
            while True:
                on = start[0] is not None and (E.now() - start[0]) % engine.CALSTEP < 4800
                try: ff.stdin.write((b"\xff" if on else b"\x10") * 76800); ff.stdin.flush()
                except OSError: return
                time.sleep(1 / 30)
        threading.Thread(target=film, daemon=True).start()
        time.sleep(1)
        GLib.idle_add(lambda: (cam.configure(LAYOUT, "horizontal"), cam.src[0].open("pixel-wifi", None, "back")) and None)
        for _ in range(100):
            if cam.live(): break
            time.sleep(.1)
        print("live", cam.live()); time.sleep(1)
        if LAYER:                               # a free layer recorded over the chirps, its video cut from a longer film
            cam.record(d + "/v.mkv"); time.sleep(1.3); start[0] = E.now(); E.cal(); time.sleep(.4); s = E.rec(0, 0); time.sleep(6.5); E.rec(0, 0)
            while E.state(s) != engine.READY: time.sleep(.05)
            t, au = E.frame_ns(E.rs(s)), E.audio(s, E.len(s)).copy(); time.sleep(1.5); first = cam.finish()
            video.clip(d + "/v.mkv", first, t, au, d + "/o.mov"); ff.kill()
            dur = float(sh("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", d + "/o.mov"))
            print("layer", len(au) / 48000, "s, video", dur, "s")
        else:
          E.perf_start((d + "/a.f32").encode()); cam.record(d + "/v.mkv"); time.sleep(.3); start[0] = E.now(); E.cal()
        if LAYER: pass
        elif PAUSE:
            time.sleep(3.2); a = time.monotonic_ns(); E.perf_pause(1); cam.pause(True, a); time.sleep(1.6)
            b = time.monotonic_ns(); E.perf_pause(0); cam.pause(False, b); time.sleep(3.2)
        else:
            time.sleep(8)
        if not LAYER:
            perf = E.perf_end(); first = cam.finish()
            if PAUSE: perf[1] -= b - a
            video.mux(d + "/a.f32", perf, d + "/o.mov", d + "/v.mkv", first, engine.CH); ff.kill()
        v = np.frombuffer(subprocess.run(["ffmpeg", "-loglevel", "error", "-i", d + "/o.mov", "-vf", "fps=100,scale=1:1", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout, np.uint8)
        a = np.frombuffer(subprocess.run(["ffmpeg", "-loglevel", "error", "-i", d + "/o.mov", "-f", "f32le", "-ac", "1", "-ar", "48000", "-"], capture_output=True).stdout, "<f4")
        tv = [i / 100 for i in range(1, len(v)) if v[i] > 120 >= v[i - 1]]
        on = np.abs(a) > .1; idx = np.flatnonzero(on); ta = [idx[0] / 48000] + [idx[k] / 48000 for k in range(1, len(idx)) if idx[k] - idx[k - 1] > 9600]
        tv = [x for x in tv if x < ta[-1] + .3]; diff = [1000 * (x - min(ta, key=lambda y: abs(y - x))) for x in tv]
        print("flash minus click, ms:", [round(x) for x in diff], "frames", cam.src[0].frames)
        # the fake stream is ~65 ms late (the app cancels it with "Camera delay"); a constant 30 fps file adds up to one picture
        bad[0] = not diff or abs(np.median(diff)) > 110 or np.ptp(diff) > 80 or LAYER and abs(dur - len(au) / 48000) > .05
    finally:
        sh("pactl", "unload-module", mod); print("FAIL" if bad[0] else "ok", flush=True); os._exit(bool(bad[0]))
cam = video.Studio(lambda p: None, lambda i, t: print("error", t), lambda i: None)
threading.Thread(target=go, daemon=True).start(); loop.run()
