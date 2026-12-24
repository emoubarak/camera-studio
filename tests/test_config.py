"""Configuration: defaults, validation, saving and the installer."""
import asyncio
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "bin"
sys.path.insert(0, str(BIN))
import pixelcommon as pc  # noqa: E402
os.environ.pop("PIXEL_CAMERA_CONFIG", None)   # tests have their own HOME: never the real config of whoever runs them
os.environ.pop("PIXEL_CAM_RELAYS", None)

# An existing, versioned configuration (made-up addresses and device names).
EXISTING_CONFIG = {"config_version": 1, "setup_done": True, "relays": ["192.0.2.10:5555"], "expose_https": 8727, "buffering_mb": 0,
                  "mic": "Test mic", "mic_device": "alsa_input.usb-Test_Mic-00.mono-fallback", "source_second_webcam": "Second webcam",
                  "phone_match": "Pixel", "canvas": "current", "auto_on": "always"}


def load_module(path_or_text, name_, home, from_text=False):
    """Loads bin/pixel-obs as a module, with HOME = a test folder."""
    with mock.patch.dict(os.environ, {"HOME": str(home)}):
        os.environ.pop("PIXEL_CAMERA_CONFIG", None)
        if from_text:
            f = Path(home) / (name_ + ".py")
            f.write_text(path_or_text)
            path_or_text = str(f)
        loader = importlib.machinery.SourceFileLoader(name_, str(path_or_text))
        spec = importlib.util.spec_from_loader(name_, loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        return m


def make_home(config):
    d = Path(tempfile.mkdtemp())
    if config is not None:
        (d / ".config/pixel-camera").mkdir(parents=True)
        (d / ".config/pixel-camera/config.json").write_text(json.dumps(config))
    return d


class Defaults(unittest.TestCase):
    def test_no_file_gives_neutral_defaults(self):
        s = pc.Settings({}, exists=False)
        self.assertEqual((s.mic, s.mic_device, s.phone_serial, s.phone_match), ("", "", "", ""))
        self.assertEqual(s.frame_ancestors, [])
        self.assertFalse(s.mic_enabled)
        self.assertIsNone(s.mic_gain_db)

    def test_every_key_has_a_default(self):
        s = pc.Settings({}, exists=False)
        for k in pc.DEFAULTS:
            getattr(s, k)

    def test_wrong_type_falls_back_to_default(self):
        s = pc.Settings({"config_version": 1, "fps": "beaucoup", "relays": 3, "mic_gain_db": "x"})
        self.assertEqual((s.fps, s.relays, s.mic_gain_db), (30, [], pc.DEFAULTS["mic_gain_db"]))

    def test_relays_as_text(self):
        self.assertEqual(pc.Settings({"config_version": 1, "relays": "a:1, b:2"}).relays, ["a:1", "b:2"])


class FirstRun(unittest.TestCase):
    def test_installer_config_offers_setup_until_saved(self):
        d = Path(tempfile.mkdtemp()) / "c.json"
        d.write_text((BIN.parent / "config/example-config.json").read_text())
        self.assertTrue(pc.load(d).first_run)
        s = pc.save({"fps": 24}, d)
        self.assertFalse(s.first_run)

    def test_broken_json_kept_as_copy(self):
        d = Path(tempfile.mkdtemp()) / "c.json"
        d.write_text('{"relays": ["a"], oups')
        pc.save({"fps": 24}, d)
        self.assertIn("oups", (d.parent / "c.json.broken").read_text())

class Saving(unittest.TestCase):
    def test_validation(self):
        for bad in ({"fps": 31}, {"facing": "up"}, {"camera_glob": "/etc/passwd x"}, {"size": "big"},
                    {"mic_device": "a b"}, {"relays": ["x"]}, {"mic_gain_db": 99}, {"mic_limiter": "yes"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                pc.validate_updates(bad)
        ok = pc.validate_updates({"fps": 60, "mic_gain_db": 6, "mic_device": "alsa_input.usb-X-00.mono-fallback",
                                  "camera_glob": "/dev/v4l/by-id/usb-X_Cam-video-index0", "phone_serial": ""})
        self.assertEqual(ok["fps"], 60)

    def test_saves_a_new_config(self):
        d = Path(tempfile.mkdtemp())
        f = d / "sub/config.json"
        s = pc.save({"facing": "front"}, f)
        self.assertEqual(s.facing, "front")
        self.assertEqual(json.loads(f.read_text())["config_version"], pc.CONFIG_VERSION)

    def test_no_unknown_key(self):
        with self.assertRaises(ValueError):
            pc.save({"relays": ["x"]}, Path(tempfile.mkdtemp()) / "c.json")


class ExampleConfig(unittest.TestCase):
    def test_example_uses_only_known_keys_and_values(self):
        ex = json.loads((BIN.parent / "config/example-config.json").read_text())
        self.assertEqual(set(ex) - set(pc.DEFAULTS) - {"config_version"}, set())
        s = pc.Settings(ex)
        for k, v in ex.items():
            if k != "config_version":
                self.assertEqual(getattr(s, k), v, k)

    def test_example_has_nothing_personal(self):
        text_ = (BIN.parent / "config/example-config.json").read_text()
        for word in (str(Path.home()), "@"):
            self.assertNotIn(word, text_)


class Installer(unittest.TestCase):
    """install.sh in a test HOME (--no-obs: no systemd unit touched)."""

    def launched(self, home, *args):
        return subprocess.run(["bash", str(BIN.parent / "install.sh"), "--no-obs", *args], env=dict(os.environ, HOME=str(home)),
                              capture_output=True, text=True, timeout=60)

    def test_first_install_writes_versioned_config_and_links(self):
        home = Path(tempfile.mkdtemp())
        r = self.launched(home)
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = json.loads((home / ".config/pixel-camera/config.json").read_text())
        self.assertEqual(cfg["config_version"], pc.CONFIG_VERSION)
        self.assertTrue((home / ".local/bin/pixel-obs").is_symlink())
        self.assertFalse((home / ".local/share/applications").exists())   # no desktop entry is created

    def test_reinstall_keeps_config(self):
        home = Path(tempfile.mkdtemp())
        self.launched(home)
        f = home / ".config/pixel-camera/config.json"
        cfg = json.loads(f.read_text())
        cfg["fps"] = 60
        f.write_text(json.dumps(cfg))
        self.launched(home)
        self.assertEqual(json.loads(f.read_text())["fps"], 60)
        self.launched(home, "--relays", "192.0.2.1:5555")
        c2 = json.loads(f.read_text())
        self.assertEqual((c2["fps"], c2["relays"]), (60, ["192.0.2.1:5555"]))

    def test_units_have_no_personal_path(self):
        for u in (BIN.parent / "systemd").glob("*.service"):
            t = u.read_text()
            self.assertNotIn(str(Path.home()), t, u.name)


class FreshInstall(unittest.TestCase):
    """Fresh install (no file): nothing personal, the microphone is not managed."""

    def test_fresh_install_leaves_microphone_alone(self):
        n = load_module(BIN / "pixel-obs", "pixel_obs_neuf", make_home(None))
        self.assertFalse(n.S.mic_enabled)
        self.assertEqual(n.S.frame_ancestors, [])
        journal = []

        async def req(typ, data=None, timeout=10):
            journal.append(typ)
            return {"GetRecordStatus": {"outputActive": False}}.get(typ, {})

        async def sleeps(_):
            return None

        async def launched():
            with mock.patch.object(n, "obs_age", lambda: 10 ** 6), mock.patch.object(n, "sh", lambda *a, **k: ""), mock.patch("asyncio.sleep", sleeps):
                g = n.Guard()
                g.obs.req = req
                g.obs.ws = object()
                await g.audio_delay()
                self.assertEqual(g.mic_source, "")
        asyncio.run(launched())
        self.assertEqual(journal, [])   # no request: microphone, offset and second webcam left as they are


class Migration(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def old(self):
        cfg = {k: v for k, v in EXISTING_CONFIG.items() if k != "source_second_webcam"}
        return {**cfg, "source_c920": "Second webcam", "my_own_key": 1}

    def test_old_key_is_read_then_rewritten_once(self):
        p = self.dir / "config.json"
        p.write_text(json.dumps(self.old()))
        self.assertEqual(pc.load(p).source_second_webcam, "Second webcam")
        self.assertTrue(pc.migrate_config(p))
        new = json.loads(p.read_text())
        self.assertEqual(new["source_second_webcam"], "Second webcam")
        self.assertNotIn("source_c920", new)
        self.assertEqual(new["my_own_key"], 1)
        self.assertEqual(new["relays"], EXISTING_CONFIG["relays"])
        self.assertEqual(json.loads((self.dir / "config.json.before-rename").read_text()), self.old())
        self.assertFalse(pc.migrate_config(p))

    def test_symlinked_config_stays_a_link(self):
        real = self.dir / "instance.json"
        real.write_text(json.dumps(self.old()))
        link = self.dir / "config.json"
        link.symlink_to(real)
        pc.migrate_config(link)
        pc.save({"fps": 60}, link)
        self.assertTrue(link.is_symlink())
        self.assertEqual(json.loads(real.read_text())["fps"], 60)

    def test_state_file(self):
        (self.dir / "etat.json").write_text('{"camera": false, "mode": "vertical", "retourne": true, "quart": 3, "miroir": false}')
        new = self.dir / "state.json"
        self.assertTrue(pc.migrate_state(new))
        self.assertEqual(json.loads(new.read_text()), {"camera": False, "mode": "vertical", "flipped": True, "quarter": 3, "mirror": False})
        self.assertFalse(pc.migrate_state(new))

    def test_obs_script_of_a_former_clone_is_replaced(self):
        spec = importlib.util.spec_from_file_location("install_script", BIN.parent / "obs" / "install_script.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        col = {"sources": [{"name": "Pixel", "id": "ffmpeg_source"}],
               "modules": {"scripts-tool": [{"path": "/old/clone/obs/pixel-sans-file.lua", "settings": {}}, {"path": "/x/other.lua", "settings": {}}]}}
        self.assertTrue(mod.added_one(col))
        self.assertEqual([s["path"] for s in col["modules"]["scripts-tool"]], ["/x/other.lua", mod.LUA])
        self.assertFalse(mod.added_one(col))


if __name__ == "__main__":
    unittest.main()
