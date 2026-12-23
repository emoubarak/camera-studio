"""Real PipeWire, virtual devices. The 'room' is a null sink whose monitor is our microphone.
python3 tests/test_engine.py   (no sound comes out of the speakers)"""
import os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
import numpy as np
import engine, devices
SR = engine.SR
P = "gltest"
mods = []


def sh(*a):
    return subprocess.run(a, capture_output=True, text=True).stdout.strip()


def sink(n):
    mods.append(sh("pactl", "load-module", "module-null-sink", f"sink_name={P}-{n}", "rate=48000", "channels=2", "channel_map=front-left,front-right"))


def wait(c, t=15):
    e = time.time() + t
    while not c():
        assert time.time() < e, "timeout"
        time.sleep(.005)


fails = 0


def check(name, ok, info=""):
    global fails
    fails += not ok
    print("ok  " if ok else "FAIL", name, info, flush=True)


try:
    default = sh("pactl", "get-default-sink"), sh("pactl", "get-default-source")
    sink("room")
    mic = P + "-room"
    if len(sys.argv) > 1:                   # headphones delay in seconds, e.g. 0.3 like Bluetooth
        sink("late"); time.sleep(.5); mic = P + "-late"
        lb = subprocess.Popen(["pw-loopback", "-C", P + "-room", "-P", mic, "-d", sys.argv[1], "-l", "20",
                               "-i", "stream.capture.sink=true"])
    time.sleep(1)
    E = engine.Engine("gltest-looper")
    E.set(0, 1, 1, 0, 0, 4, 0)
    time.sleep(1)
    print(devices.wire("gltest-looper", mic, P + "-room"))
    time.sleep(1)
    check("audio runs at 48 kHz", E.rate() == SR, E.rate())
    a = E.now(); time.sleep(1); d = E.now() - a
    check("clock advances", 40000 < d < 56000, d)
    # 1. calibration on the loopback: output comes back as input
    E.cal(); wait(lambda: E.cal_state() == 2, 20)
    lag, spread, n = E.cal_result()
    check("calibration", n >= 7 and spread < 1, (lag, spread, n))
    E.set(lag, 1, 1, 0, 0, 4, 0)
    # 2. first layer, free length; the room is silent so we use fixed length with metronome as the instrument:
    #    the click is heard by the mic exactly like a perfectly timed player
    beat = SR // 2
    E.set(lag, 1, 1, 0, 1, 4, float(beat))
    s0 = E.rec(beat * 4, beat * 4)
    wait(lambda: E.state(s0) == engine.READY, 20)
    E.set(lag, 0, 1, 0, 1, 4, float(beat))
    s1 = E.rec(beat * 4, 0)
    wait(lambda: E.state(s1) == engine.READY, 20)
    s2 = E.rec(0, 0)
    time.sleep(3); E.rec(0, 0)
    wait(lambda: E.state(s2) == engine.READY, 20)
    check("closing rounds to whole loops", E.len(s2) % E.base() == 0 and E.len(s2) >= E.base() * 1, E.len(s2) / E.base())
    for s in (s0, s1, s2):
        x = E.audio(s).copy()
        for k in range(4):
            seg = np.abs(x[max(0, k * beat - 2400):k * beat + 4800])
            on = int(np.argmax(seg > .05)) - (k * beat - max(0, k * beat - 2400))
            check(f"layer {s} beat {k} on the grid", abs(on) <= 48 if k else on <= 490, f"{on / 48:.2f} ms")
    keep = E.audio(s2).copy(); check("finished layer shrinks", E.shrink(s2) == 0 and np.array_equal(E.audio(s2), keep) and E.len(s2) == len(keep))
    h = E.rec(beat * 2, 0); wait(lambda: E.state(h) == engine.READY, 20)
    x = np.abs(E.audio(h)); check("half-length layer", E.len(h) == beat * 2 and E.off(h) == 0, (E.len(h), E.off(h)))
    for k in range(2):
        on = int(np.argmax(x[k * beat:k * beat + 4800] > .05)); check(f"half layer beat {k}", on <= 490 if k == 0 else on <= 48, f"{on / 48:.2f} ms")
    E.free(h)
    # 3. performance file: click of the live input and loops must fall on the same frame
    E.set(lag, 1, 1, 0, 1, 4, float(beat)); E.set_mute(s1, 1); E.set_mute(s2, 1)
    f = "/tmp/gltest.f32"
    E.perf_start(f.encode()); time.sleep(5); o = E.perf_end()
    y = np.fromfile(f, "<f4").reshape(-1, engine.CH); os.remove(f)
    check("performance recorded", 4.5 * SR < len(y) < 5.8 * SR and o[3] == 0, (len(y), o))
    check("take channels: microphone and loops apart", o[4] & 1 and o[4] & 4 and not o[4] & 2 and np.abs(y[:, 1]).max() == 0, o[4])
    y = y.sum(1)
    dt = (o[1] - o[0]) / 1e9 - o[2] / SR
    check("performance clock", abs(dt) < .02, f"{dt * 1000:.2f} ms")
    # 4. transport, undo, reload, reset
    E.stop(); time.sleep(.2); check("stop", not E.playing())
    E.play(); time.sleep(.2); check("play", E.playing())
    E.rec(0, 0); time.sleep(.1); E.cancel(); time.sleep(.1); check("cancel", E.recording() < 0 and E.base() == beat * 4)
    base = E.base(); keep = E.audio(s0).copy()
    for s in (s0, s1, s2): E.free(s)
    E.reset(); time.sleep(.1); check("reset", E.base() == 0 and not E.playing())
    s = E.load_array(keep, 0, base); check("reload", np.array_equal(E.audio(s), keep) and E.base() == base)
    E.free(s); E.reset(); time.sleep(.1)
    # 5. free length: press, wait, press
    E.set(lag, 1, 1, 0, 0, 4, 0.)
    s = E.rec(0, 0); time.sleep(1.5); E.rec(0, 0); wait(lambda: E.state(s) == engine.READY)
    check("free loop length", abs(E.base() / SR - 1.5) < .03, E.base() / SR)
    a = E.timeline(); check("free loop keeps the groove (no restart)", a >= E.base(), a)
    E.perf_start(f.encode()); E.perf_end(); os.remove(f)
    E.quit()
    check("defaults untouched", default[0] == "auto_null" or default == (sh("pactl", "get-default-sink"), sh("pactl", "get-default-source")))
finally:
    if "lb" in globals(): lb.terminate()
    for m in mods:
        sh("pactl", "unload-module", m)
print("FAILS", fails)
sys.exit(bool(fails))
