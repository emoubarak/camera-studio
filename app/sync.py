"""How late the picture is after the sound, from five hand claps (method of pixel-obs)."""
import subprocess
import numpy as np
HZ = 30


def signals(path):
    sr, w, h = 48000, 96, 96
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], capture_output=True, timeout=300).stdout
    vid = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", f"fps={HZ},scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, timeout=300).stdout
    a = np.frombuffer(raw, np.float32); im = np.frombuffer(vid, np.uint8)
    im = im[:len(im) // (w * h) * (w * h)].reshape(-1, h, w).astype(np.float32)
    hop = sr // HZ; n = min(len(im), len(a) // hop)
    if n < 3 * HZ:
        return None, None
    spec = np.abs(np.fft.rfft(a[:n * hop].reshape(n, hop) * np.hanning(hop), axis=1))
    hits = np.concatenate([[0.0], np.maximum(np.diff(np.log1p(spec * 10), axis=0), 0).sum(axis=1)])
    d = np.concatenate([[0.0], np.abs(np.diff(im[:n], axis=0)).mean(axis=(1, 2))])
    real = np.where(d > .3)[0]
    if len(real) < 2:
        return hits, np.zeros(n)
    move = np.convolve(np.interp(np.arange(n), real, d[real]), np.ones(3) / 3, "same")
    return hits, np.concatenate([[0.0], np.maximum(move[:-1] - move[1:], 0)])    # hands meet when they stop moving


def measure(path):
    """(milliseconds or None, explanation)"""
    hits, stops = signals(path)
    if hits is None:
        return None, "the take is too short"
    if stops.max() < 1 or hits.max() < 5 * (float(np.median(hits)) + 1e-6):
        return None, "no clear claps: loud, and hands in view"
    n = min(len(hits), len(stops)); o, m = np.asarray(hits[:n], float), np.asarray(stops[:n], float)
    o = (o - o.mean()) / (o.std() + 1e-9); m = (m - m.mean()) / (m.std() + 1e-9)
    c, k = max((float(np.mean(m[k:] * o[:n - k]) if k >= 0 else np.mean(m[:k] * o[-k:])), k) for k in range(-12, 46))
    if c < .25:
        return None, "claps not recognised: five, uneven, loud and in view"
    return round(k * 1000 / HZ), f"correlation {c:.2f}"
