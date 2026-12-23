"""Long take with a real camera and microphone; prints frames, gaps and clocks, then deletes everything.
python3 tests/endurance.py CAMERA-ID MINUTES"""
import os, sys, tempfile, threading, time, json, subprocess, shutil
R = os.path.dirname(os.path.dirname(os.path.realpath(__file__))); sys.path.insert(0, R)
import numpy as np
from gi.repository import GLib
import video as camera, devices, engine
cid, mins = sys.argv[1], float(sys.argv[2]); cid2 = sys.argv[3] if len(sys.argv) > 3 else None; d = tempfile.mkdtemp(dir=os.path.expanduser("~/.cache")); loop = GLib.MainLoop()
stamps = []; orig = camera.Source._sample
def spy(self, s, g):
    self.i or stamps.append(time.monotonic()); return orig(self, s, g)
camera.Source._sample = spy
def go():
    cam.gone = False
    try:
        E = engine.Engine("gltest-endurance"); time.sleep(1); devices.wire("gltest-endurance", devices.mics()[0][0], None)
        dev = next((x[2] for x in devices.cameras() if x[0] == cid), None)
        dev2 = next((x[2] for x in devices.cameras() if x[0] == cid2), None)
        def start():
            for k, c in enumerate((cid, cid2)): cam.src[k].delay = {"pixel-wifi": 310}.get(c, 0)
            cam.configure("side" if cid2 else "single", "horizontal"); cam.src[0].open(cid, dev, "back")
            if cid2: cam.src[1].open(cid2, dev2, "back")
        GLib.idle_add(lambda: start() and None)
        t0 = time.time()
        while not (cam.live() and (not cid2 or cam.live(1))) and time.time() - t0 < 90: time.sleep(.2)
        print("live", cam.live(), cam.live(1), f"after {time.time() - t0:.0f} s", flush=True)
        if not cam.live(): return
        time.sleep(3); del stamps[:]
        E.perf_start((d + "/a.f32").encode()); cam.record(d + "/v.mkv"); t = time.time(); n0 = 0
        while time.time() - t < mins * 60:
            time.sleep(60 if mins > 2 else 10); print(f"{time.time() - t:5.0f} s  {len(stamps) - n0} pictures", flush=True); n0 = len(stamps)
        perf = E.perf_end(); first, last = cam.first, cam.last; f = cam.finish(); s = np.diff(stamps)
        pt = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time", "-of", "csv=p=0", d + "/v.mkv"], capture_output=True, text=True).stdout.split()
        g = np.diff(sorted(float(x.strip(",")) for x in pt)); print(f"file: {len(pt)} pictures, spacing median {np.median(g) * 1000:.1f} ms, 99% {np.percentile(g, 99) * 1000:.1f} ms, max {g.max():.2f} s, >100ms {int((g > .1).sum())}")
        print("written", cam.written, "cpu s", os.times()[:2], flush=True); print("finished", bool(f), "perf", perf)
        print(f"fps {len(stamps) / (stamps[-1] - stamps[0]):.2f}  gaps>100ms {int((s > .1).sum())}  >300ms {int((s > .3).sum())}  >1s {int((s > 1).sum())}  max {s.max():.2f} s")
        print(f"video span {(last - first) / 1e9:.3f} s, audio span {(perf[1] - perf[0]) / 1e9:.3f} s, audio clock {((perf[2] / 48000) / ((perf[1] - perf[0]) / 1e9) - 1) * 1e6:.1f} ppm, dropped audio {perf[3]}")
        t = time.time(); camera.mux(d + "/a.f32", perf, d + "/o.mov", d + "/v.mkv", first); print(f"mux {time.time() - t:.0f} s")
        print(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration,nb_frames,width,height:format=size", "-of", "csv=p=0", d + "/o.mov"], capture_output=True, text=True).stdout)
    finally:
        GLib.idle_add(lambda: cam.close() and None); time.sleep(8); shutil.rmtree(d); print("done", flush=True); os._exit(0)
cam = camera.Studio(lambda p: None, lambda i, t: print("error", i, t, flush=True), lambda i: None)
threading.Thread(target=go, daemon=True).start(); loop.run()
