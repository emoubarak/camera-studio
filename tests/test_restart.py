"""pixel-cam restart after a cut mid-stream: the rate is not measured again and the 4 s wake up wait is skipped
when the stream has just dropped; a stream that never sent anything keeps the full restart (rate measurement
and wake up)."""
import importlib.machinery
import importlib.util
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "bin"


class FakeStream:
    """The phone's video socket: some data once, then nothing (the stream dropped)."""

    def __init__(self):
        self.rest = 1

    def recv(self, n):
        if self.rest:
            self.rest = 0
            return b"\x00" * 100
        return b""


class FakeListener:
    def getsockname(self):
        return ("127.0.0.1", 12345)

    def accept(self):
        return FakeStream(), ("127.0.0.1", 5555)

    def settimeout(self, t):
        pass


class FakeProc:
    """Replaces subprocess.Popen (scrcpy server and ffmpeg): stdin collected, terminate does nothing."""

    def __init__(self, cmd, **kw):
        self.cmd = cmd
        self.stdin = io.BytesIO() if kw.get("stdin") is not None else None

    def terminate(self):
        pass


def load_pixcam(home):
    """Loads bin/pixel-cam as a module, with HOME = a test folder."""
    with mock.patch.dict(os.environ, {"HOME": str(home)}):
        loader = importlib.machinery.SourceFileLoader("pixcam", str(BIN / "pixel-cam"))
        spec = importlib.util.spec_from_loader("pixcam", loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        return m


class FastRestart(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.pc = load_pixcam(self.home)
        self.args = mock.Mock(size="1920x1080", fps=30, facing="back", rotate="0", bitrate="auto")
        self.throughput = mock.Mock(return_value=50.0)
        self.sleeps = []
        patchers = [
            mock.patch.object(self.pc, "adb_throughput", self.throughput),
            mock.patch.object(self.pc, "find_serial", lambda: "SERIAL"),
            mock.patch.object(self.pc, "adb", mock.Mock(return_value=mock.Mock(stdout=b"", returncode=0))),
            mock.patch.object(self.pc, "ensure_jar", mock.Mock()),
            mock.patch.object(self.pc, "release", mock.Mock()),
            mock.patch.object(self.pc.socket, "create_server", lambda *a, **k: FakeListener()),
            mock.patch.object(self.pc.subprocess, "Popen", FakeProc),
            mock.patch.object(time, "sleep", self.sleeps.append),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def test_restart_after_cut_skips_rate_and_wakeup(self):
        with self.assertRaises(SystemExit):
            self.pc.run(self.args)   # 5 attempts: each sends once then the stream drops
        self.assertEqual(self.throughput.call_count, 1, "the rate must only be measured on the first attempt")
        self.assertEqual(sum(1 for s in self.sleeps if s == 4), 1,
                         "the 4 s wake up wait must only be skipped after a cut mid-stream")

    def test_stream_never_sent_keeps_full_restart(self):
        with mock.patch.object(self.pc.socket, "create_server", lambda *a, **k: mock.Mock(
                getsockname=lambda: ("127.0.0.1", 12345),
                accept=mock.Mock(side_effect=self.pc.socket.timeout))):
            with self.assertRaises(SystemExit):
                self.pc.run(self.args)
        self.assertEqual(self.throughput.call_count, 5, "with no picture received, each attempt measures the rate again")
        self.assertEqual(sum(1 for s in self.sleeps if s == 4), 5, "with no picture received, each attempt keeps the 4 s wake up")


if __name__ == "__main__":
    unittest.main()