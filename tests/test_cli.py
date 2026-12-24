"""The common verbs, in a throwaway HOME with fake systemctl, tailscale and adb: none may be called by plain
install or doctor."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import settings  # noqa: E402


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        fake = self.home / "fake"
        fake.mkdir()
        self.log = self.home / "calls"
        for name in ("systemctl", "tailscale", "adb"):
            (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n')
            (fake / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "CAMERA_"))}
        self.env.update(HOME=str(self.home), PATH=f"{fake}{os.pathsep}{self.env['PATH']}")

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "camera-studio"), *args], capture_output=True, text=True,
                              env=self.env)

    def test_install_enables_nothing_and_exposes_nothing(self):
        self.assertEqual(self.run_tool("install").returncode, 0)
        self.assertEqual(self.run_tool("doctor").returncode, 0)
        calls = self.log.read_text().splitlines()
        self.assertEqual(calls, ["systemctl --user daemon-reload"])
        self.assertTrue((self.home / ".config/systemd/user/camera.service").is_file())
        self.assertFalse((self.home / ".config/systemd/user/pixel-obs.service").exists())

    def test_the_owners_unit_is_kept_and_uninstall_removes_only_ours(self):
        units = self.home / ".config/systemd/user"
        units.mkdir(parents=True)
        (units / "camera.service").write_text("mine\n")
        self.run_tool("install")
        self.run_tool("uninstall")
        self.assertEqual((units / "camera.service").read_text(), "mine\n")

    def test_json_outputs(self):
        self.assertIn("name", json.loads(self.run_tool("doctor", "--json").stdout)[0])
        self.assertEqual(json.loads(self.run_tool("status", "--json").stdout)["tool"], "camera-studio")

    def test_config_file_fills_the_environment_and_a_set_variable_wins(self):
        path = self.home / "config.toml"
        path.write_text('port = 9000\nframes = "https://dash.example.com"\n')
        environ = {"CAMERA_PORT": "1234"}
        os.environ["CAMERA_STUDIO_CONFIG"] = str(path)
        try:
            settings.apply(environ)
        finally:
            del os.environ["CAMERA_STUDIO_CONFIG"]
        self.assertEqual(environ, {"CAMERA_PORT": "1234", "CAMERA_FRAMES": "https://dash.example.com"})


if __name__ == "__main__":
    unittest.main()
