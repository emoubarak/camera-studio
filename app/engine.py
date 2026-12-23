"""ctypes front of engine.c (built on first run)."""
import ctypes as C, glob, hashlib, os, subprocess
import numpy as np
SR, SLOTS, CALN, CALSTEP, CALCLICKS, CHIRP, CH = 48000, 64, 48000 * 8, 33600, 10, 480, 3
EMPTY, REC, READY = range(3)
HERE = os.path.dirname(os.path.realpath(__file__))


def build():
    """One library per version of engine.c (by content): an older checkout never leaves its engine to a newer one."""
    src = os.path.join(HERE, "engine.c")
    tag = hashlib.sha256(open(src, "rb").read()).hexdigest()[:12]
    out = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "camera", f"engine-{tag}.so")
    if not os.path.exists(out):
        os.makedirs(os.path.dirname(out), exist_ok=True)
        flags = subprocess.run(["pkg-config", "--cflags", "--libs", "libpipewire-0.3"], capture_output=True, text=True,
                               check=True).stdout.split()
        tmp = f"{out}.{os.getpid()}.tmp"
        subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", tmp, src, *flags, "-lm", "-lpthread"], check=True)
        os.replace(tmp, out)
        for old in glob.glob(os.path.join(os.path.dirname(out), "engine*.so")):
            if old != out:                                      # a process still running keeps its copy mapped
                os.remove(old)
    return out


i, l, f, fp = C.c_int, C.c_int64, C.c_float, C.POINTER(C.c_float)
SIG = dict(start=(i, C.c_char_p), quit=(None,), rec=(i, l, l), play=(None,), stop=(None,), cancel=(None,), reset=(None,),
           set_on=(None, i, i), set_mute=(None, i, i), set_vol=(None, i, f), state=(i, i), len=(l, i), off=(l, i), rs=(l, i), frame_ns=(l, l),
           written=(l, i), buf=(fp, i), free=(None, i), load=(i, fp, l, l, l), set=(None, i, f, f, i, i, i, f),
           base=(l,), playing=(i,), recording=(i,), armed=(i,), rate=(i,), now=(l,), timeline=(l,), peak=(f,), peak2=(f,), clip=(i,), shrink=(i, i),
           closing=(i,), perf_start=(i, C.c_char_p), perf_stop=(None, C.POINTER(l)), perf_begin=(l,), perf_pause=(None, i), cal=(None,), cal_state=(i,),
           cal_data=(fp,), chirp=(fp,))


class Engine:
    def __init__(self, name="camera"):
        lib = C.CDLL(build())
        for k, (res, *args) in SIG.items():
            fn = getattr(lib, "el_" + k)
            fn.restype, fn.argtypes = res, args
            setattr(self, k, fn)
        self.name = name
        if self.start(name.encode()) < 0:
            raise RuntimeError("PipeWire is not responding")

    def audio(self, s, n=None):
        n = self.len(s) if n is None else n
        return np.ctypeslib.as_array(self.buf(s), (max(1, int(n)),)) if self.buf(s) else np.zeros(1, np.float32)

    def load_array(self, a, off, base):
        a = np.ascontiguousarray(a, np.float32)
        return self.load(a.ctypes.data_as(fp), len(a), off, base)

    def perf_end(self):
        o = (l * 5)()
        self.perf_stop(o)
        return list(o)

    def cal_result(self):
        x = np.ctypeslib.as_array(self.cal_data(), (CALN,)).copy()
        try:                                                    # the last one is kept, to see why a measure failed
            x.tofile(os.path.expanduser("~/.cache/camera/calibration.f32"))
        except OSError:
            pass
        return measure(x,
                       np.ctypeslib.as_array(self.chirp(), (CHIRP,)).copy())


def measure(x, chirp):
    """(round trip in frames, spread in ms, clicks heard). The first two chirps let the codec settle and are ignored."""
    lags = []
    for k in range(2, CALCLICKS):
        seg = x[k * CALSTEP:(k + 1) * CALSTEP]
        c = np.abs(np.fft.irfft(np.fft.rfft(seg, 2 * CALSTEP) * np.conj(np.fft.rfft(chirp, 2 * CALSTEP)))[:CALSTEP - CHIRP])
        p = int(c.argmax())
        if c[p] > 12 * (np.median(c) + 1e-9):
            lags.append(p)
    if not lags:
        return None, None, 0
    m = float(np.median(lags))
    good = [g for g in lags if abs(g - m) < 240]
    return int(round(np.median(good))), float(np.ptp(good)) / SR * 1000, len(good)
