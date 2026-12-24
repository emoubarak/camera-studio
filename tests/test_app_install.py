"""app/install.sh touches the tailnet only with --tailscale. Fake systemctl and tailscale in a throwaway HOME."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HAS_DEPS = subprocess.run(["/usr/bin/python3", "-c", "import aiohttp, gi"], capture_output=True).returncode == 0


@unittest.skipUnless(HAS_DEPS, "the system Python lacks aiohttp or PyGObject")
class AppInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        fake = self.home / "fake"
        fake.mkdir()
        self.log = self.home / "calls"
        for name, extra in (("systemctl", ""), ("tailscale",
                            '[ "$1" = status ] && echo \'{"Self": {"DNSName": "box.example.net."}}\'\n')):
            (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{extra}exit 0\n')
            (fake / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        self.env.update(HOME=str(self.home), PATH=f"{fake}{os.pathsep}{self.env['PATH']}")
        self.camera_env = self.home / ".config/camera.env"

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, *args):
        done = subprocess.run(["bash", str(ROOT / "app/install.sh"), *args], capture_output=True, text=True,
                              env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        calls = self.log.read_text().splitlines()
        self.log.unlink()
        return [c for c in calls if c.startswith("tailscale")]

    def test_no_flag_no_tailscale(self):
        self.assertEqual(self.install(), [])
        self.assertEqual(self.install(""), [])
        self.assertIn("CAMERA_ORIGINS=\n", self.camera_env.read_text())

    def test_flag_records_and_serves_then_a_plain_run_keeps_it(self):
        calls = self.install("--tailscale", "https://dash.example.com")
        self.assertTrue(any(c.startswith("tailscale serve") for c in calls))
        self.camera_env.write_text(self.camera_env.read_text() + "CAMERA_LABELS=a=b\n")
        self.assertEqual(self.install("https://other.example.com"), [])
        text = self.camera_env.read_text()
        for line in ("CAMERA_ORIGINS=https://box.example.net:8727", "CAMERA_FRAMES=https://other.example.com",
                     "CAMERA_LABELS=a=b"):
            self.assertIn(line, text)


if __name__ == "__main__":
    unittest.main()
