"""Who cuts the phone's stream: python3 tests/test_pixel.py (no phone, no camera)."""
import os, sys, tempfile, threading, time
os.environ["XDG_RUNTIME_DIR"] = tempfile.mkdtemp(); sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
import devices
run, log = [False], []
def fake(*a, **k):
    log.append(a[0]); time.sleep(.05)
    if a[0] == "on": run[0] = True
    if a[0] == "off": run[0] = False
    return True, ["active" if run[0] else "stopped"]
devices.pixel_cam = fake; yes = lambda: True; no = lambda: False
def ck(n, ok): print("ok  " if ok else "FAIL", n); ok or bad.append(n)
bad = []
devices.pixel_on("back", yes); devices.pixel_off(); ck("ours is cut", not run[0])
run[0] = True; devices.pixel_on("back", yes); devices.pixel_off(); ck("someone else's is kept", run[0]); run[0] = False
devices.pixel_on("back", yes); devices._mine[0] = False; devices.pixel_off(); ck("ours is cut after a crash", not run[0])
w = iter([True, False]); devices.pixel_on("back", lambda: next(w)); ck("left while starting: cut", not run[0])
for i in range(5):      # left and taken again at once, both orders at the same time
    devices.pixel_on("back", yes); want = [True]
    a = threading.Thread(target=devices.pixel_off, args=(lambda: want[0],)); b = threading.Thread(target=devices.pixel_on, args=("back", lambda: want[0])); a.start(); b.start(); a.join(); b.join()
    ck("quick return: still on", run[0]); devices.pixel_off(); ck("then cut", not run[0])
print("FAILS", bad); sys.exit(bool(bad))
