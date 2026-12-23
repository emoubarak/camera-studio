"""Drives the real server through its WebSocket, virtual audio devices, fake cameras: python3 tests/web.py OUTDIR [serve]
With "serve", only starts it (port 8799) for a browser."""
import asyncio, json, os, subprocess, sys, tempfile, threading, time, traceback
R = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
out, serve = sys.argv[1], "serve" in sys.argv; T = tempfile.mkdtemp(); PORT = os.environ.get("CAMERA_TEST_PORT", "8799")
os.environ.update(LOOPER_NODE="gltest-web", LOOPER_CONF=T + "/c.json", LOOPER_MUSIC=out + "/music", LOOPER_VIDEO=out + "/video",
                  LOOPER_TEST_NODES="gltest-room,gltest-room,gltest-two", CAMERA_PORT=PORT, LOOPER_GRACE="3600" if serve else "4")
os.makedirs(out, exist_ok=True)
json.dump(dict(cam=None, tab="camera", lat={"gltest-room|gltest-room|wired": 5.33}), open(T + "/c.json", "w"))
sys.path.insert(0, R)
sh = lambda *a: subprocess.run(a, capture_output=True, text=True).stdout.strip()
mod = sh("pactl", "load-module", "module-null-sink", "sink_name=gltest-room", "rate=48000", "channels=2")
mod2 = sh("pactl", "load-module", "module-null-sink", "sink_name=gltest-two", "rate=48000", "channels=2")
import server, core, devices, video, loop as loopmod, numpy as np, aiohttp, urllib.request, urllib.error
names = lambda: [t[0] for t in S()["takes"]]
def http(path, headers={}):
    try:
        with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", headers=headers), timeout=10) as r: return r.status, r.read()
    except urllib.error.HTTPError as x: return x.code, b""
probe = lambda f, what: sh("ffprobe", "-v", "error", *what, "-of", "csv=p=0", f)
lufs = lambda f: float(__import__("re").findall(r"I:\s+(-?[\d.]+) LUFS", subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", f, "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True).stderr)[-1])
devices.cameras = lambda: [("fake:a", "Fake A", "/dev/fa"), ("fake:b", "Fake B", "/dev/fb"), ("pixel-usb", "Pixel (USB)", None), ("pixel-wifi", "Pixel (Wi-Fi)", None)]
devices.phone_on_cable = lambda: False; devices.udp_busy = lambda p: True
real = video.Source._open
def fake(self, gen, cid, dev, facing):
    if not cid.startswith("fake"): return real(self, gen, cid, dev, facing)
    pat = "smpte" if cid == "fake:a" else "circular"
    video.post(self._build, gen, f"videotestsrc is-live=true pattern={pat} ! video/x-raw,format=YUY2,width=1920,height=1080,framerate=30/1 ! timeoverlay font-desc=\"Sans 60\"")
video.Source._open = fake
spawned = []; core.Core.spawn = lambda self, *a: spawned.append(a)
loop, c = server.main(); e = c.e; fails = []
def ck(n, ok, i=""):
    print("ok  " if ok else "FAIL", n, i, flush=True)
    if not ok: fails.append(n)
def wait(f, t=12):
    end = time.time() + t
    while time.time() < end:
        if f(): return True
        time.sleep(.03)
    return False
got = dict(s=None, m=0, pics=0, toasts=[]); q = asyncio.Queue(); lp = asyncio.new_event_loop()
async def client():
    async with aiohttp.ClientSession() as s:
        for origin, want in (("https://evil.example", 403), (None, 403)):
            try:
                async with s.ws_connect(f"http://127.0.0.1:{PORT}/ws", headers={"Origin": origin} if origin else {}): ck("origin refused", False, origin)
            except aiohttp.WSServerHandshakeError as x: ck("origin refused", x.status == want, origin)
        for p, want in (("/", 200), ("/camera.js", 200), ("/ui.css", 200), ("/fonts/Inter.woff2", 200), ("/healthz", 200), ("/../server.py", 404), ("/%2e%2e/server.py", 404), ("/%2e%2e%2fcore.py", 404), ("//usr/share/icons/hicolor/scalable/apps/org.gnome.Nautilus.svg", 404), ("/%2Fusr/share/icons/hicolor/scalable/apps/org.gnome.Nautilus.svg", 404)):
            async with s.get(__import__("yarl").URL(f"http://127.0.0.1:{PORT}{p}", encoded=True)) as r: ck("get " + p, r.status == want, r.status)
        async with s.ws_connect(f"http://127.0.0.1:{PORT}/ws", headers={"Origin": f"http://127.0.0.1:{PORT}"}) as ws:
            async def tx():
                while True: await ws.send_str(json.dumps(await q.get()))
            t = asyncio.create_task(tx())
            async for m in ws:
                if m.type == aiohttp.WSMsgType.BINARY: got["pics"] += 1; got["jpg"] = m.data
                elif m.type == aiohttp.WSMsgType.TEXT:
                    d = json.loads(m.data)
                    if "s" in d: got["s"] = d["s"]
                    if "m" in d: got["m"] += 1
                    if "toast" in d: got["toasts"].append(d)
            t.cancel()
def do(*a, t=.25): lp.call_soon_threadsafe(q.put_nowait, list(a)); time.sleep(t)
S = lambda: got["s"]
vids = lambda: set(os.listdir(out + "/video")) if os.path.isdir(out + "/video") else set()
def take(name, want):
    b = vids(); do("toggle_film"); ck(name + ": recording", wait(lambda: S()["filming"], 3)); time.sleep(2); do("mark"); ck(name + ": marker", S()["marks"] == 1)
    if name == "one horizontal":
        do("pause"); ck("paused", S()["paused"]); time.sleep(2); t0 = got.get("m") and S()["paused"]; do("pause"); ck("goes on", not S()["paused"])
    time.sleep(2)
    do("set", "fmt", "vertical" if S()["c"]["fmt"] == "horizontal" else "horizontal"); do("pick", "cam", "fake:b")
    ck(name + ": locked while recording", S()["c"]["cam"] == keepcam[0] and S()["c"]["fmt"] == keepcam[1], (S()["c"]["cam"], S()["c"]["fmt"]))
    do("toggle_film"); ck(name + ": saved", wait(lambda: not S()["filming"] and not S()["saving"] and not c.saving, 30))
    new = [f for f in vids() - b if f.endswith(".mov")]
    info = sh("ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height,avg_frame_rate,duration", "-of", "csv=p=0", out + "/video/" + new[0]).replace("\n", " | ") if new else "none"
    ck(name, want in info, info); ck(name + ": listed", new and new[0] in names())
    if new:
        f = out + "/video/" + new[0]
        if name == "one horizontal":
            d = float(probe(f, ["-show_entries", "format=duration"])); ck("the pause is left out", 4.3 < d < 6.3, d)   # about 7.5 s recorded, 2.25 s of it paused
        ck(name + ": stereo sound", probe(f, ["-select_streams", "a", "-show_entries", "stream=channels"]) == "2")
        ck(name + ": constant 30 fps", probe(f, ["-select_streams", "v", "-show_entries", "stream=r_frame_rate"]) == "30/1", probe(f, ["-select_streams", "v", "-show_entries", "stream=r_frame_rate"]))
        ch = probe(f, ["-show_entries", "chapter=start_time:chapter_tags=title"]); ck(name + ": chapter in the file", any(l.endswith("Marker 1") and 1.2 < float(l.split(",")[0]) < 3.5 for l in ch.split("\n")), ch)
        mk = f[:-4] + " tracks/markers.txt"; ck(name + ": markers.txt", os.path.exists(mk) and "Marker 1" in open(mk).read())
keepcam = ["fake:a", "horizontal"]
def script():
    try:
        threading.Thread(target=lambda: lp.run_until_complete(client()), daemon=True).start(); time.sleep(2)
        ck("nothing held before a page looks", not any(x.pipe for x in c.st.src) and not got["s"])
        do("look", True); ck("state", wait(S)); ck("audio linked", wait(lambda: c.links[0] if isinstance(c.links, tuple) else c.links), c.links)
        do("pick", "cam", "fake:a"); ck("camera live", wait(lambda: S()["live"])); n = got["pics"]; time.sleep(2); ck("preview 25+/s", got["pics"] - n > 50, got["pics"] - n)
        take("one horizontal", "1920,1080")
        do("set", "fmt", "vertical"); keepcam[1] = "vertical"; do("turn", 0, 1); time.sleep(1); ck("view", S()["views"][0] == [1, False]); take("vertical", "1080,1920")
        do("set", "fmt", "horizontal"); keepcam[1] = "horizontal"; ck("not rotated in the other format", S()["views"][0] == [0, False])
        do("turn", 0, 0, True); ck("mirror", S()["views"][0] == [0, True]); do("turn", 0, 0, False)
        do("set", "layout", "side"); ck("second camera by itself", S()["c"]["cam2"] == "fake:b"); ck("both live", wait(lambda: c.st.live(0) and c.st.live(1))); time.sleep(1)
        open(out + "/side.jpg", "wb").write(got["jpg"]); take("side by side", "1920,1080")
        do("set", "layout", "corner"); time.sleep(1.5); open(out + "/corner.jpg", "wb").write(got["jpg"]); take("corner", "1920,1080")
        do("swap"); ck("swap", wait(lambda: S()["c"]["cam"] == "fake:b" and c.st.live(0) and c.st.live(1)))
        do("toggle_film"); time.sleep(1.5); video.post(c.st.src[1].close); n = c.st.written; time.sleep(1.5); ck("one camera lost, recording goes on", c.st.written - n > 30, c.st.written - n)
        do("toggle_film"); ck("saved after a loss", wait(lambda: not c.filming and not c.saving, 30))
        do("set", "layout", "single")
        for cid, t in (("pixel-usb", "Plug the cable"), ("pixel-wifi", "taken by OBS")):
            do("pick", "cam", cid); ck(cid + " message", wait(lambda: t in S()["camtext"], 6), S()["camtext"])
        do("toggle_film"); ck("no camera, no take", not c.filming)
        do("pick", "cam", "fake:a"); ck("live again", wait(lambda: c.st.live(0)))
        allcams = devices.cameras; devices.cameras = lambda: [x for x in allcams() if x[0] != "fake:a"]
        ck("unplugged camera stays chosen", wait(lambda: "plug" in S()["camtext"], 10) and S()["c"]["cam"] == "fake:a", (S()["camtext"], S()["c"]["cam"]))
        devices.cameras = allcams; ck("plugged back in, it starts by itself", wait(lambda: c.st.live(0) and not S()["camtext"], 12), S()["camtext"])
        # nobody looks: the camera and the microphone go, a take goes on
        do("look", False); ck("camera let go", wait(lambda: not c.st.src[0].pipe, 8)); ck("microphone let go", wait(lambda: "gltest-web:in" not in sh("pw-link", "-l"), 8))
        do("look", True); ck("camera back", wait(lambda: c.st.live(0), 8)); ck("microphone back", wait(lambda: "gltest-web:in" in sh("pw-link", "-l"), 8)); time.sleep(.5)
        do("toggle_film"); do("look", False); time.sleep(8); ck("take goes on with the page closed", bool(c.filming) and c.st.live(0)); do("look", True); n = c.st.written; time.sleep(1); ck("still writing", c.st.written - n > 20)
        do("toggle_film"); wait(lambda: not c.filming and not c.saving, 30); time.sleep(.6); ck("12 s kept", float(sh("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out + "/video/" + names()[0])) > 8)
        n = names()[0]; tok = S()["token"]; q = urllib.request.quote
        st, body = http(f"/take/{tok}/{q(n)}"); ck("take served to the page", st == 200 and len(body) == os.path.getsize(out + "/video/" + n), st)
        ck("take seekable", http(f"/take/{tok}/{q(n)}", {"Range": "bytes=100-199"})[0] == 206)
        ck("take refused without the token", http(f"/take/nope/{q(n)}")[0] == 404 and http(f"/take/{tok}/{q('../c.json')}")[0] == 404 and http(f"/take/{tok}/{q(n)}/{q('../../x')}")[0] == 404)
        ck("takes listed with duration and size", wait(lambda: S()["takes"][0][1] and S()["takes"][0][2] > 1e5, 5), S()["takes"][0]); ck("free room shown", "GB free" in S()["room"], S()["room"])
        n = names()[0]; do("play_take", n); do("show_take", "../../etc/passwd"); [do("trash_take", x) for x in ("", ".", "..")]; ck("folder kept", os.path.isdir(out + "/video")); ck("files", spawned and spawned[0][:2] == ("gio", "open") and len(spawned) == 1, spawned)
        np.zeros(96000, "<f4").tofile(out + "/video/x.part.f32"); c.recover(); ck("recovered", os.path.exists(out + "/video/x recovered.wav"))
        do("set", "bpm", 9999); ck("clamped", S()["c"]["bpm"] == 220); do("set", "bpm", 90); do("set", "layout", "evil"); do("pick", "cam", "nope"); do("eval", "1"); do("vol", 99, 1); do("load", "../x"); do("set", "bpm", "x")
        ck("bad input harmless", S()["c"]["layout"] == "single" and S()["c"]["cam"] == "fake:a")
        do("set", "loopfilm", False); do("pick", "cam", None); do("set", "tab", "loop"); ck("headphones linked", wait(lambda: c.links == (True, True)), c.links); time.sleep(.5)
        tone = subprocess.Popen(["ffmpeg", "-loglevel", "quiet", "-re", "-f", "lavfi", "-i", "aevalsrc='0.3*sin(2*PI*196*t)*exp(-6*mod(t,0.5))':d=300", "-f", "pulse", "-device", "gltest-room", "x"]); time.sleep(1.5)
        L = lambda: S()["loop"]
        do("press"); time.sleep(2); ck("recording", L()["css"] == "rec" and L()["layers"][0]["env"]); do("press"); ck("first layer", wait(lambda: L()["layers"][0]["ready"]))
        do("press"); ck("second waits", L()["layers"][1]["name"] == "Waiting…" or L()["css"] == "rec"); wait(lambda: not e.armed()); time.sleep(.6); do("press"); ck("second layer", wait(lambda: e.recording() < 0)); ck("two layers", len(L()["layers"]) == 2)
        do("look", False); time.sleep(8); ck("loops play with the page closed", e.playing() and c.links == (True, True), c.links); do("look", True)
        ck("unsaved loops kept against a crash", wait(lambda: os.path.exists(loopmod.AUTO + "/loops.json"), 5))
        ck("finished layers give back their memory", wait(lambda: all(s in c.small for s in c.layers), 3))
        two = subprocess.Popen(["ffmpeg", "-loglevel", "quiet", "-re", "-f", "lavfi", "-i", "sine=f=660:d=300", "-af", "volume=0.2", "-f", "pulse", "-device", "gltest-two", "y"])
        do("pick", "mic2", "gltest-two.monitor" if False else "gltest-two"); ck("second microphone linked", wait(lambda: "gltest-web:in2" in sh("pw-link", "-l"), 8))
        do("set", "sound", "music")
        b = vids(); do("toggle_film"); time.sleep(3); do("mute_n", 1); ck("key 1 mutes", L()["layers"][0]["mute"]); time.sleep(3); do("toggle_film")
        ck("sound take", wait(lambda: not c.filming and not c.saving, 20) and wait(lambda: [f for f in vids() - b if f.endswith(".wav")], 2))
        w = out + "/video/" + [f for f in vids() - b if f.endswith(".wav")][0]; tr = w[:-4] + " tracks"; ck("sound take listed", wait(lambda: os.path.basename(w) in names(), 3))
        ck("each track apart", sorted(os.listdir(tr)) == ["Loops.wav", "Microphone 2.wav", "Microphone.wav"] if os.path.isdir(tr) else False, os.listdir(tr) if os.path.isdir(tr) else None)
        ck("music evened out to -14 LUFS", abs(lufs(w) + 14) < 1.5, lufs(w)); ck("untouched track not evened", os.path.isdir(tr) and abs(lufs(tr + "/Microphone 2.wav") + 14) > 3)
        ck("tracks served", http(f"/take/{S()['token']}/{urllib.request.quote(os.path.basename(w))}/{urllib.request.quote('Loops.wav')}")[0] == 200)
        do("pick", "mic2", None); do("set", "sound", "raw"); two.kill(); ck("second microphone let go", wait(lambda: "gltest-web:in2" not in sh("pw-link", "-l"), 8))
        ck("no leftovers", not [f for f in vids() if ".part." in f])
        do("save"); d = S()["saved"] or c.saved(); ck("saved loops", len(c.saved()) == 1); d = c.saved()[0]; ck("saved: no crash copy left", wait(lambda: not os.path.exists(loopmod.AUTO), 5))
        do("undo"); ck("undo", wait(lambda: len(L()["layers"]) == 1)); do(*[x for x in got["toasts"] if x.get("label") == "Restore"][-1]["cmd"]); ck("restore", wait(lambda: len(L()["layers"]) == 2))
        do("clear"); do("set", "mode", "tempo"); do(*[x for x in got["toasts"] if x.get("label") == "Restore"][-1]["cmd"]); ck("restore brings its tempo back", S()["c"]["mode"] == "free" and c.beatlen == 0); do("clear"); ck("clear", wait(lambda: not L()["layers"]) and not e.playing()); do("press"); time.sleep(.7); do("undo"); ck("cancel take", wait(lambda: not L()["layers"]) and e.base() == 0)
        do("load", d, t=.8); ck("open", len(L()["layers"]) == 2 and e.playing()); do("toggle_play"); ck("stop", not e.playing()); do("toggle_play"); ck("play", e.playing())
        do("clear"); do("set", "mode", "tempo"); do("press"); ck("tempo: fixed layer closes alone", wait(lambda: c.layers and e.state(c.layers[0]) == 2, 14)); ck("bars", e.base() == 256000, e.base())
        do("set", "bpm", 200); ck("bpm locked", S()["c"]["bpm"] == 90)
        for bars, want in ((1, 128000), (2, 256000), (4, 512000), (3, 384000)):
            do("set", "bars", bars, t=0); do("press", t=.4); s = c.layers[-1]; ck(f"{bars} bars: stops alone", wait(lambda: e.state(s) == 2 and e.recording() < 0, 16))
            ck(f"{bars} bars: length", e.len(s) == want and e.base() == 256000, e.len(s)); ck(f"{bars} bars: on the bar line", e.off(s) % (128000 if bars != 3 else 256000) == 0 or bars == 3, e.off(s))
        time.sleep(1); ck("nothing keeps recording", e.recording() < 0)
        n = [e.len(x) for x in c.layers]; do("save", t=1.2); do("load", c.saved()[0], t=.9); ck("reopen mixed bars", wait(lambda: [e.len(x) for x in c.layers] == n, 5), (n, [e.len(x) for x in c.layers], c.saved()[:2]))
        while len(c.layers) > 1: do("undo")
        tone.kill(); time.sleep(1); do("mute_n", 1); time.sleep(.5)
        def clicks():
            r = subprocess.run(["timeout", "6", "parec", "-d", "gltest-room.monitor", "--format=float32le", "--rate=48000", "--channels=1", "--raw"], capture_output=True).stdout
            i = np.flatnonzero(np.abs(np.frombuffer(r, "<f4")) > .05); return [int(x) for x in i[np.r_[True, np.diff(i) > 9600]]] if len(i) else []
        do("toggle_play"); do("toggle_play"); k = clicks(); gaps = [b - a for a, b in zip(k, k[1:])][1:]; ck("metronome while playing", len(k) >= 6 and all(abs(g - 32000) < 60 for g in gaps), gaps)
        do("metro"); k = clicks(); ck("metronome off", not k, (k[:8], S()["c"]["metronome"], [l["mute"] for l in L()["layers"]], c.c["monitor"])); do("toggle_play"); do("set", "tab", "camera"); do("calibrate"); ck("calibrating", S()["calib"]); ck("calibrated", wait(lambda: c.calib is None, 20)); ck("delay", abs(c.lat() - 5.33) < .1, c.lat())
        # each layer gets its own video, saved next to its sound; no take is made
        do("clear"); do("set", "mode", "free"); do("set", "loopfilm", True); do("set", "cam", 1); do("pick", "cam", "fake:a"); ck("camera back", wait(lambda: c.st.live(0), 10))
        b = vids(); do("press"); time.sleep(2); do("press"); ck("layer 1", wait(lambda: c.layers and e.recording() < 0)); time.sleep(.5)
        do("press"); wait(lambda: not e.armed(), 5); time.sleep(.5); do("press"); ck("layer 2", wait(lambda: len(c.layers) == 2 and e.recording() < 0, 8))
        ck("each layer has its video", wait(lambda: not c.lv and not c.cutting and all(c.info[x]["clip"] for x in c.layers), 30), [c.info[x]["clip"] for x in c.layers])
        ck("no take made", not (vids() - b), vids() - b)
        do("save"); d = os.path.join(loopmod.MUSIC, c.saved()[0]); dur = lambda f: float(sh("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f))
        ck("videos saved with the loops", all(os.path.exists(f"{d}/layer {i}.mov") for i in (1, 2)), os.listdir(d))
        ck("video as long as its loop", all(abs(dur(f"{d}/layer {i}.mov") - dur(f"{d}/layer {i}.wav")) < .05 for i in (1, 2)), [(dur(f"{d}/layer {i}.mov"), dur(f"{d}/layer {i}.wav")) for i in (1, 2)])
        ck("picture in it", "video" in sh("ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", f"{d}/layer 1.mov"))
        do("load", c.saved()[0], t=.8); ck("reopened loops keep their videos", all(c.info[x]["clip"] for x in c.layers))
        do("press"); ck("saved before its video is cut", wait(lambda: not e.armed(), 5)); time.sleep(.5); do("press"); wait(lambda: e.recording() < 0, 8); do("save"); d = os.path.join(loopmod.MUSIC, c.saved()[0])
        ck("its video joins the folder when cut", wait(lambda: os.path.exists(f"{d}/layer 3.mov"), 30), os.listdir(d))
        b = vids(); do("clear"); do("toggle_film"); ck("filming by hand", wait(lambda: S()["filming"], 3)); do("press"); time.sleep(2); do("press"); wait(lambda: c.layers and e.recording() < 0)
        time.sleep(1); do("toggle_film"); ck("a layer filmed during a take gets its video too", wait(lambda: not c.saving and c.layers and c.info[c.layers[0]]["clip"], 30))
        ck("and the take is saved", [f for f in vids() - b if f.endswith(".mov")], vids() - b)
        settle = lambda: wait(lambda: not c.lv and not c.cutting and not c.saving and not c.filming and e.recording() < 0, 60)
        def same(d):                                            # each saved video holds exactly its loop's sound
            r = []
            for f in sorted(x for x in os.listdir(d) if x.endswith(".mov")):
                w = loopmod.read_wav(f"{d}/{f[:-4]}.wav"); a = np.frombuffer(subprocess.run(["ffmpeg", "-loglevel", "error", "-i", f"{d}/{f}", "-map", "0:a", "-ac", "1", "-f", "f32le", "-"], capture_output=True).stdout, "<f4")
                r.append(len(a) == len(w) and float(np.abs(a - w).max()) < 1e-4)
            return r
        settle(); do("clear"); time.sleep(.3)
        do("press"); time.sleep(4); do("press"); wait(lambda: c.layers and e.recording() < 0); wait(lambda: not c.lv, 10)
        do("clear"); time.sleep(.2); do("press"); time.sleep(1.5); do("press"); wait(lambda: c.layers and e.recording() < 0); do("save"); d = os.path.join(loopmod.MUSIC, c.saved()[0]); settle(); time.sleep(.5)
        ck("a reused slot keeps its own video", same(d) == [True], (os.listdir(d), same(d)))
        ck("loops saved without a camera get no video", not any(f.endswith(".mov") for x in c.saved()[-2:] for f in os.listdir(os.path.join(loopmod.MUSIC, x))))
        do("clear"); settle(); do("press"); time.sleep(1.5); do("toggle_film"); ck("a take starts during a layer", wait(lambda: S()["filming"], 3)); time.sleep(1); do("press"); wait(lambda: c.layers and e.recording() < 0)
        time.sleep(1); do("toggle_film"); settle(); ck("that layer keeps its video", c.layers and c.info[c.layers[0]]["clip"]); do("save"); settle(); d = os.path.join(loopmod.MUSIC, c.saved()[0]); ck("and it is its own", same(d) == [True], same(d))
        do("clear"); settle(); n = len(got["toasts"]); do("toggle_film"); wait(lambda: S()["filming"], 3); do("press"); time.sleep(1.5); do("toggle_film"); time.sleep(.3); do("press")
        ck("a layer cut by the end of the take is said", wait(lambda: any("no video" in x.get("toast", x.get("text", "")) or "no video" in json.dumps(x) for x in got["toasts"][n:]), 5), got["toasts"][n:])
        do("clear"); settle(); do("toggle_film"); wait(lambda: S()["filming"], 3); time.sleep(1); do("toggle_film", t=0); do("press", t=0); time.sleep(2); do("press"); wait(lambda: e.recording() < 0)
        ck("stop then Space at once: still running", settle() and S() is not None and http("/healthz")[0] == 200); ck("and the layer has its video", wait(lambda: c.layers and c.info[c.layers[0]]["clip"], 20))
        do("set", "loopfilm", False); do("set", "mode", "tempo"); do("set", "bars", 1)
        # the service stops: take and loops are kept
        do("set", "cam", 1); do("pick", "cam", "fake:a"); wait(lambda: c.st.live(0)); do("press"); time.sleep(6); do("toggle_film"); time.sleep(3); b, m = vids(), len(c.saved()); os.kill(os.getpid(), 15); stopped.wait(60)
        ck("take finished at stop", any(f.endswith(".mov") for f in vids() - b), vids() - b); ck("loops kept at stop", len(c.saved()) == m + 1)
    except Exception:
        traceback.print_exc(); fails.append("script")
    finally:
        sh("pactl", "unload-module", mod); sh("pactl", "unload-module", mod2); print("FAILS", fails, flush=True); os._exit(bool(fails))
stopped = threading.Event()
if not serve: threading.Thread(target=script, daemon=True).start()
loop.run(); stopped.set()
if serve: sh("pactl", "unload-module", mod); sh("pactl", "unload-module", mod2)
else: time.sleep(30)
