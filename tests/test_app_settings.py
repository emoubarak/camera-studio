"""Optional settings of the camera app and its installer's argument check."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))
import devices  # noqa: E402


class Labels(unittest.TestCase):
    def test_camera_labels(self):
        self.assertEqual(devices.camera_name("Laptop Camera Front: x"), "Laptop Camera Front")
        with mock.patch.dict(os.environ, {"CAMERA_LABELS": "laptop=Laptop;bad"}):
            self.assertEqual(devices.camera_name("Laptop Camera Front: x"), "Laptop")

    def test_mic_preamp_gain(self):
        out = "Volume: mono: 32768 / 50% / -18.06 dB"
        with mock.patch.object(devices, "run", return_value=out):
            self.assertEqual(devices.gain("usb-NT1-00")[1], "-18 dB")
            with mock.patch.dict(os.environ, {"CAMERA_MIC_GAIN": "NT1=60"}):
                self.assertEqual(devices.gain("usb-NT1-00")[1], "42 dB")


class Installer(unittest.TestCase):
    def run_it(self, arg):
        home = tempfile.mkdtemp()
        r = subprocess.run(["bash", str(APP / "install.sh"), arg], env={"HOME": home, "PATH": "/usr/bin:/bin"},
                           capture_output=True, text=True, timeout=30)
        return r, list(Path(home).iterdir())

    def test_help_and_wrong_argument_change_nothing(self):
        for arg, code in (("--help", 0), ("-x", 1), ("not-a-url", 1)):
            r, made = self.run_it(arg)
            self.assertEqual((r.returncode, made), (code, []), r.stderr)


if __name__ == "__main__":
    unittest.main()
