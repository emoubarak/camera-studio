"""Tests of video.clip: every loop video starts at pts 0 and holds exactly len / 48000 * 30 frames, so that a
looped video (-stream_loop) stays in phase with its sound."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

APP = Path(__file__).resolve().parent.parent / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))
try:
    import video
except (ImportError, ValueError):     # no PyGObject or GStreamer on this machine
    raise unittest.SkipTest("needs PyGObject and GStreamer (system packages)")

SR, FPS = 48000, 30


def probe(path):
    """(start of the first frame, number of frames read)."""
    r = subprocess.run(["ffprobe", "-count_frames", "-select_streams", "v",
                        "-show_entries", "stream=start_time,nb_read_frames", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    start, n = r.stdout.strip().split(",")
    return float(start), int(n)


class ClipFrames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            raise unittest.SkipTest("ffmpeg missing")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.src = os.path.join(cls.tmp.name, "src.mov")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", f"testsrc2=size=64x64:rate={FPS}:duration=12",
                        "-c:v", "libx264", "-crf", "18", cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def cut(self, off, seconds):
        """Recording starts at 0, the loop starts at `off` seconds."""
        audio = np.zeros(int(seconds * SR), np.float32)
        out = os.path.join(self.tmp.name, f"out {off:.6f} {seconds}.mov")
        video.clip(self.src, 0, off * 1e9, audio, out)
        self.assertEqual(probe(out), (0.0, round(seconds * FPS)))

    def test_cut_just_after_a_frame(self):
        # off falls between two frames: the frame holding that instant must stay
        self.cut(0.01, 4.8)

    def test_cut_mid_frame(self):
        self.cut(0.05, 4.8)

    def test_cut_on_a_frame(self):
        self.cut(1.0, 4.8)

    def test_cut_before_recording_start(self):
        self.cut(-0.02, 4.8)

    def test_non_integer_duration_in_frames(self):
        self.cut(0.0499, 4.8017)


if __name__ == "__main__":
    unittest.main()