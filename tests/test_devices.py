"""Phones, cameras, microphones, panel settings: lists, phone choice, settings applied to OBS (fake OBS)."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_config import BIN, EXISTING_CONFIG, load_module, make_home  # noqa: E402
import pixelcommon as pc  # noqa: E402

# Sample `adb devices -l` output: one phone reached by relay, tailnet and cable, plus another phone.
ADB_OUTPUT = """List of devices attached
192.0.2.41:5555      device product:husky model:Pixel_8_Pro device:husky transport_id:1
100.64.0.7:5555        device product:husky model:Pixel_8_Pro device:husky transport_id:2
ABC123USB              device usb:1-2 product:husky model:Pixel_8_Pro device:husky transport_id:3
192.0.2.35:5555      device product:a16nseea model:SM_A165F device:a16 transport_id:4
192.0.2.99:5555      unauthorized transport_id:5
"""
SERIES = {"192.0.2.41:5555": "PIXELSERIAL", "100.64.0.7:5555": "PIXELSERIAL", "ABC123USB": "PIXELSERIAL", "192.0.2.35:5555": "SAMSUNGSERIAL"}


class Phones(unittest.TestCase):
    def setUp(self):
        self.devs = pc.parse_adb_devices(ADB_OUTPUT)

    def test_parsing_adb_devices(self):
        self.assertEqual([d["adb"] for d in self.devs], ["192.0.2.41:5555", "100.64.0.7:5555", "ABC123USB", "192.0.2.35:5555", "192.0.2.99:5555"])
        self.assertEqual([d["usb"] for d in self.devs], [False, False, True, False, False])
        self.assertEqual(self.devs[0]["model"], "Pixel_8_Pro")
        self.assertEqual(self.devs[4]["state"], "unauthorized")

    def test_chosen_serial_number(self):
        series_ = lambda a: SERIES.get(a, "")  # noqa: E731
        self.assertEqual(pc.pick_phone(self.devs, "SAMSUNGSERIAL", serial_of=series_)[0], "192.0.2.35:5555")
        self.assertEqual(pc.pick_phone(self.devs, "PIXELSERIAL", serial_of=series_, usb=True)[0], "ABC123USB")
        self.assertEqual(pc.pick_phone(self.devs, "PIXELSERIAL", serial_of=series_)[0], "192.0.2.41:5555")
        self.assertIsNone(pc.pick_phone(self.devs, "OTHER", serial_of=series_)[0])

    def test_phone_match_filter(self):
        # first device without a cable whose line contains "Pixel"
        self.assertEqual(pc.pick_phone(self.devs, "", "Pixel")[0], "192.0.2.41:5555")

    def test_two_different_phones_are_ambiguous(self):
        adb, reason = pc.pick_phone(self.devs)
        self.assertIsNone(adb)
        self.assertIn("choose one in Settings", reason)

    def test_single_phone_is_picked(self):
        one = pc.parse_adb_devices("List of devices attached\nA:1 device product:x model:Foo device:x\nB:2 device product:x model:Foo device:x\n")
        self.assertEqual(pc.pick_phone(one)[0], "A:1")

    def test_filter_ready_for_pixel_cam(self):
        ready_flag = [d["adb"] for d in self.devs if d["state"] == "device"]
        self.assertEqual(pc.filter_ready(ready_flag, self.devs, "", "Pixel"), ["192.0.2.41:5555", "100.64.0.7:5555", "ABC123USB"])
        self.assertEqual(pc.filter_ready(ready_flag, self.devs, "SAMSUNGSERIAL", "", lambda a: SERIES.get(a, "")), ["192.0.2.35:5555"])
        self.assertEqual(pc.filter_ready(ready_flag, self.devs), ready_flag)

    def test_one_phone_per_serial_number(self):
        tel = pc.list_phones(self.devs, lambda a: SERIES.get(a, ""))
        self.assertEqual([(t["serial"], t["via"]) for t in tel], [("PIXELSERIAL", ["wifi", "usb"]), ("SAMSUNGSERIAL", ["wifi"])] if tel[0]["label"] < tel[1]["label"] else [("SAMSUNGSERIAL", ["wifi"]), ("PIXELSERIAL", ["wifi", "usb"])])
        self.assertEqual({t["label"] for t in tel}, {"Pixel 8 Pro", "SM A165F"})

    def test_silent_device_skipped_for_30_s(self):
        pc._SERIALS.clear()
        pc._FAILED.clear()
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            raise subprocess.TimeoutExpired(cmd, 5)
        with mock.patch.object(pc.subprocess, "run", fake_run):
            self.assertEqual(pc.ro_serialno("mort:5555", now=100.0), "")
            self.assertEqual(pc.ro_serialno("mort:5555", now=110.0), "")
            self.assertEqual(len(calls), 1)
            self.assertEqual(pc.ro_serialno("mort:5555", now=131.0), "")
            self.assertEqual(len(calls), 2)

    def test_serial_number_cached(self):
        pc._SERIALS.clear()
        pc._FAILED.clear()
        with mock.patch.object(pc.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "ABC\n", "")) as run:
            self.assertEqual(pc.ro_serialno("x:1"), "ABC")
            self.assertEqual(pc.ro_serialno("x:1"), "ABC")
            self.assertEqual(run.call_count, 1)


class Cameras(unittest.TestCase):
    def tree(self):
        d = Path(tempfile.mkdtemp())
        (d / "by-id").mkdir()
        sysfs = d / "sys"
        for n, (name_, index) in {"video0": ("Integrated Camera", "0"), "video1": ("Integrated Camera", "1"),
                                "video4": ("HD Pro Webcam C920", "0"), "video5": ("HD Pro Webcam C920", "1")}.items():
            (sysfs / n).mkdir(parents=True)
            (sysfs / n / "name").write_text(name_ + "\n")
            (sysfs / n / "index").write_text(index + "\n")
        (d / "by-id/usb-046d_HD_Pro_Webcam_C920-video-index0").symlink_to("../../video4")
        (d / "by-id/usb-046d_HD_Pro_Webcam_C920-video-index1").symlink_to("../../video5")
        return d

    def test_one_entry_per_camera_by_stable_path(self):
        d = self.tree()
        cams = pc.list_cameras(str(d / "by-id"), str(d / "sys"))
        self.assertEqual(cams, [{"value": str(d / "by-id/usb-046d_HD_Pro_Webcam_C920-video-index0"), "label": "HD Pro Webcam C920"},
                                {"value": "/dev/video0", "label": "Integrated Camera"}])

    def test_no_camera(self):
        d = Path(tempfile.mkdtemp())
        self.assertEqual(pc.list_cameras(str(d / "none"), str(d / "empty")), [])


class Microphones(unittest.TestCase):
    def test_pactl_without_monitors(self):
        text_ = json.dumps([{"name": "alsa_input.usb-X-00.mono-fallback", "description": "X Mono"},
                            {"name": "alsa_output.pci-0.analog-stereo.monitor", "description": "Monitor"}])
        self.assertEqual(pc.parse_pactl_sources(text_), [{"value": "alsa_input.usb-X-00.mono-fallback", "label": "X Mono"}])
        self.assertEqual(pc.parse_pactl_sources("not json"), [])

    def test_obs_list_without_default_or_disabled(self):
        items = [{"itemEnabled": True, "itemName": "Default", "itemValue": "default"},
                 {"itemEnabled": True, "itemName": "Ryzen HD Audio Controller Analog Stereo", "itemValue": "alsa_input.pci-0000_c6_00.6.analog-stereo"},
                 {"itemEnabled": False, "itemName": "Hors service", "itemValue": "x"}]
        self.assertEqual(pc.mics_from_obs_items(items), [{"value": "alsa_input.pci-0000_c6_00.6.analog-stereo", "label": "Ryzen HD Audio Controller Analog Stereo"}])


def fake_obs(responses=None):
    """An OBS that answers requests and keeps a journal."""
    journal = []
    responses = responses or {}

    async def req(typ, data=None, timeout=10):
        journal.append((typ, data))
        r = responses.get(typ, {})
        return r(data) if callable(r) else r
    return journal, req


async def sleeps(_):
    return None


def launched(module, scenario, responses=None):
    journal, req = fake_obs(responses)

    async def go():
        with mock.patch.object(module, "obs_age", lambda: 10 ** 6), mock.patch.object(module, "sh", lambda *a, **k: ""), mock.patch("asyncio.sleep", sleeps):
            g = module.Guard()
            g.obs.req = req
            g.obs.ws = object()
            return await scenario(g)
    return asyncio.run(go()), journal


MIC_INPUTS = {"GetInputList": {"inputs": [{"inputName": "Mic/Aux", "inputKind": "pulse_input_capture"}]}}


class Preferences(unittest.TestCase):
    def load_module(self, config):
        return load_module(BIN / "pixel-obs", "po_reglages_" + str(id(config)), make_home(config))

    def test_chosen_mic_set_on_the_only_obs_source(self):
        po = self.load_module({"config_version": 1, "mic_device": "alsa_input.test"})

        async def sc(g):
            g.state["camera"] = False
            await g.audio_delay()
            return g.mic_source
        name_, journal = launched(po, sc, dict(MIC_INPUTS, GetInputSettings={"inputSettings": {"device_id": "default"}}, GetSourceFilterList={"filters": []}))
        self.assertEqual(name_, "Mic/Aux")
        self.assertIn(("SetInputSettings", {"inputName": "Mic/Aux", "inputSettings": {"device_id": "alsa_input.test"}}), journal)

    def test_several_unnamed_mic_sources_none_chosen(self):
        po = self.load_module({"config_version": 1, "mic_device": "alsa_input.test"})
        two = {"GetInputList": {"inputs": [{"inputName": "A", "inputKind": "pulse_input_capture"}, {"inputName": "B", "inputKind": "alsa_input_capture"}]}}

        async def sc(g):
            await g.audio_delay()
            return g.mic_source
        name_, journal = launched(po, sc, two)
        self.assertEqual(name_, "")
        self.assertNotIn("SetInputAudioSyncOffset", [t for t, _ in journal])

    def test_mic_source_created_when_obs_has_none(self):
        po = self.load_module({"config_version": 1, "mic_device": "alsa_input.test"})
        state = {"scenes": [{"sceneName": "Pixel USB"}]}

        async def sc(g):
            await g.audio_delay()
            return g.mic_source
        name_, journal = launched(po, sc, {"GetInputList": {"inputs": [{"inputName": "Webcam Pixel", "inputKind": "v4l2_input"}]},
                                      "GetSceneList": state, "GetSceneItemList": {"sceneItems": [{"sourceName": "Webcam Pixel"}]},
                                      "GetInputSettings": {"inputSettings": {"device_id": "alsa_input.test"}},
                                      "GetSourceFilterList": {"filters": []}})
        self.assertEqual(name_, po.CREATED_MIC)
        created_items = [d for t, d in journal if t == "CreateInput"]
        self.assertEqual(created_items, [{"sceneName": "Pixel USB", "inputName": po.CREATED_MIC, "inputKind": "pulse_input_capture",
                                  "inputSettings": {"device_id": "alsa_input.test"}}])

    def test_created_mic_heard_in_wifi_scene_after_restart(self):
        po = self.load_module({"config_version": 1, "mic_device": "alsa_input.test"})

        async def sc(g):
            await g.resolve_mic()
            return g.mic_source, g.mic_created
        (name_, created), _ = launched(po, sc, {"GetInputList": {"inputs": [{"inputName": po.CREATED_MIC, "inputKind": "pulse_input_capture"}]}})
        self.assertTrue(created)

    def test_mic_filters_added_in_order_and_removed(self):
        po = self.load_module({"config_version": 1, "mic_device": "m", "mic_gain_db": 10, "mic_limiter": True, "mic_noise_suppression": True})

        async def sc(g):
            g.mic_source = "Mic/Aux"
            await g.mic_filters_apply()
        _, journal = launched(po, sc, {"GetSourceFilterList": {"filters": [{"filterName": "User filter"}]}})
        created_items = [(d["filterName"], d["filterKind"], d["filterSettings"]) for t, d in journal if t == "CreateSourceFilter"]
        self.assertEqual([c[0] for c in created_items], ["Pixel camera noise suppression", "Pixel camera gain", "Pixel camera limiter"])
        self.assertEqual(created_items[1][2], {"db": 10.0})
        ranks = [(d["filterName"], d["filterIndex"]) for t, d in journal if t == "SetSourceFilterIndex"]
        self.assertEqual(ranks, [("Pixel camera noise suppression", 1), ("Pixel camera gain", 2), ("Pixel camera limiter", 3)])   # after the user's filter

        po2 = self.load_module({"config_version": 1, "mic_device": "m"})
        _, j2 = launched(po2, sc, {"GetSourceFilterList": {"filters": [{"filterName": "User filter"}, {"filterName": "Pixel camera gain"}]}})
        self.assertEqual([(t, d["filterName"]) for t, d in j2 if t == "RemoveSourceFilter"], [("RemoveSourceFilter", "Pixel camera gain")])

    def test_no_mic_chosen_sends_nothing(self):
        po = self.load_module({"config_version": 1})

        async def sc(g):
            await g.mic_filters_apply()
            await g.audio_delay()
        _, journal = launched(po, sc)
        self.assertEqual(journal, [])

    def test_missing_scene_and_source_created_once(self):
        po = self.load_module({"config_version": 1})

        async def sc(g):
            await g.ensure_usb_scene()
        _, journal = launched(po, sc, {"GetSceneList": {"scenes": []}, "GetInputList": {"inputs": []}})
        self.assertEqual([t for t, _ in journal if t.startswith("Create")], ["CreateScene", "CreateInput"])
        # already there: nothing is created
        _, j2 = launched(po, sc, {"GetSceneList": {"scenes": [{"sceneName": "Pixel USB"}]}, "GetInputList": {"inputs": [{"inputName": "Webcam Pixel"}]},
                               "GetSceneItemList": {"sceneItems": [{"sourceName": "Webcam Pixel"}]}})
        self.assertEqual([t for t, _ in j2 if t.startswith("Create")], [])

    def test_vertical_profile_then_back(self):
        po = self.load_module({"config_version": 1, "canvas": "profile"})
        state = {"name_": "Mine", "profiles": ["Mine"]}

        def listing_(_):
            return {"currentProfileName": state["name_"], "profiles": list(state["profiles"])}

        async def sc(g):
            r1 = await g.use_profile("vertical")
            state.update(name_=po.VERTICAL_PROFILE, profiles=["Mine", po.VERTICAL_PROFILE])
            r2 = await g.use_profile("horizontal")
            return r1, r2, g.state.get("previous_profile")
        (r1, r2, rest), journal = launched(po, sc, {"GetProfileList": listing_, "GetProfileParameter": {"parameterValue": "/recordings"}})
        self.assertEqual((r1, r2, rest), (True, False, None))
        self.assertEqual([(t, d["profileName"]) for t, d in journal if t in ("CreateProfile", "SetCurrentProfile")],
                         [("CreateProfile", po.VERTICAL_PROFILE), ("SetCurrentProfile", "Mine")])
        # the user's recording folder and format are copied into the new profile
        copies = [(d["parameterCategory"], d["parameterName"]) for t, d in journal if t == "SetProfileParameter"]
        self.assertIn(("SimpleOutput", "FilePath"), copies)
        self.assertIn(("AdvOut", "RecFormat2"), copies)

    def test_microphone_level(self):
        po = self.load_module({"config_version": 1})
        self.assertEqual(po.mic_level(0.0, 0.0)["state"], "silent")
        self.assertEqual(po.mic_level(0.3, 0.5), {"db": -10.5, "state": "ok", "source": ""})
        self.assertEqual(po.mic_level(0.64, 1.0)["state"], "loud")
        self.assertEqual(po.mic_level(0.0001, 0.0002)["state"], "silent")


class Server(unittest.TestCase):
    """Routes of the Settings page, on a real local server (fake OBS)."""

    def test_config_devices_and_refusals(self):
        home = make_home(None)
        po = load_module(BIN / "pixel-obs", "po_http", home)

        async def go():
            g = po.Guard()
            g.obs.ws = None
            server = await asyncio.start_server(lambda r, w: po.http(g, r, w), "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]

            def call(methode, path_, body=None, type_="application/json"):
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path_}", data=body, method=methode, headers={"Content-Type": type_} if body is not None else {})
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return r.status, json.loads(r.read())
                except urllib.error.HTTPError as e:
                    with e:
                        return e.code, json.loads(e.read())

            with mock.patch.dict(os.environ, {"PIXEL_CAMERA_CONFIG": str(home / ".config/pixel-camera/config.json")}), \
                    mock.patch.object(po, "adb_devices", lambda: pc.parse_adb_devices(ADB_OUTPUT)), \
                    mock.patch.object(pc, "ro_serialno", lambda a: SERIES.get(a, "")), \
                    mock.patch.object(pc, "list_cameras", lambda: [{"value": "/dev/video0", "label": "Cam"}]), \
                    mock.patch.object(pc, "list_mics_pactl", lambda: [{"value": "mic1", "label": "Mic 1"}]):
                c = await asyncio.to_thread(call, "GET", "/api/config")
                self.assertEqual(c[0], 200)
                self.assertTrue(c[1]["first_run"])
                self.assertEqual(c[1]["settings"]["fps"], 30)
                d = await asyncio.to_thread(call, "GET", "/api/devices")
                self.assertEqual(d[1]["mics"], [{"value": "mic1", "label": "Mic 1"}])
                self.assertEqual(d[1]["mics_from"], "pipewire")
                self.assertEqual(len(d[1]["phones"]), 2)
                without_type = await asyncio.to_thread(call, "POST", "/api/config", b'{"fps": 60}', "text/plain")
                self.assertEqual(without_type[0], 415)
                fake_type = await asyncio.to_thread(call, "POST", "/api/config", b'{"fps": 60}', "text/plain;application/json")
                self.assertEqual(fake_type[0], 415)   # the no-cors workaround with a compound type
                other_site = urllib.request.Request(f"http://127.0.0.1:{port}/api/config", data=b'{"fps": 60}', method="POST",
                                                    headers={"Content-Type": "application/json", "Origin": "http://evil.example"})
                def post_autre_site():
                    try:
                        urllib.request.urlopen(other_site, timeout=10)
                    except urllib.error.HTTPError as e:
                        with e:
                            return e.code
                self.assertEqual(await asyncio.to_thread(post_autre_site), 403)
                bad_value = await asyncio.to_thread(call, "POST", "/api/config", b'{"fps": 31}')
                self.assertEqual(bad_value[0], 400)
                self.assertIn("fps", bad_value[1]["message"])
                unknown = await asyncio.to_thread(call, "POST", "/api/config", b'{"relays": ["x"]}')
                self.assertEqual(unknown[0], 400)
                self.assertFalse((home / ".config/pixel-camera/config.json").exists())   # nothing written after a refusal
                good = await asyncio.to_thread(call, "POST", "/api/config", b'{"fps": 60, "mic_device": "mic1"}')
                self.assertEqual(good[0], 200)
                self.assertFalse(good[1]["first_run"])
                written = json.loads((home / ".config/pixel-camera/config.json").read_text())
                self.assertEqual((written["fps"], written["mic_device"], written["config_version"]), (60, "mic1", pc.CONFIG_VERSION))
                t = await asyncio.to_thread(call, "POST", "/api/test", b"{}")
                self.assertEqual(t[0], 200)
                self.assertFalse(t[1]["ok"])   # OBS closed: clear message
                self.assertIn("OBS is not open", t[1]["message"])
            server.close()
        asyncio.run(go())


class Recording(unittest.TestCase):
    def test_film_path_comes_from_outputPath(self):
        po = load_module(BIN / "pixel-obs", "po_enreg", make_home({"config_version": 1, "mic_device": "m"}))
        movie = Path(tempfile.mkdtemp()) / "clip.mp4"
        movie.write_bytes(b"x")
        seen = []

        async def sc(g):
            g.state["camera"] = True
            with mock.patch.object(po, "measured_latency", lambda f: (seen.append(f) or (None, "no clear claps"))):
                return await g.measure(nb_seconds=0)
        launched(po, sc, {"GetRecordStatus": {"outputActive": False}, "StopRecord": {"outputPath": str(movie)}})
        self.assertEqual(seen, [str(movie)])

    def test_without_path_searches_obs_record_folder(self):
        po = load_module(BIN / "pixel-obs", "po_enreg2", make_home(None))
        d = Path(tempfile.mkdtemp())
        (d / "ancien.mp4").write_bytes(b"x")
        os.utime(d / "ancien.mp4", (1, 1))
        (d / "recent.mkv").write_bytes(b"x")
        self.assertEqual(po.latest_recording(str(d)), d / "recent.mkv")


if __name__ == "__main__":
    unittest.main()
