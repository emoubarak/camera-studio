"""New user defaults, vertical profile, Test that restores the camera, per-microphone presets, microphone heard
everywhere, automatic power on, Host check (DNS rebinding), ambiguous phone. Fake OBS, no real device."""
import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_config import BIN, EXISTING_CONFIG, load_module, make_home  # noqa: E402
from test_devices import MIC_INPUTS, launched, fake_obs, sleeps  # noqa: E402
import pixelcommon as pc  # noqa: E402


class NewUser(unittest.TestCase):
    def test_vertical_keeps_user_canvas_by_default(self):
        self.assertEqual(pc.Settings({}, False).canvas, "profile")
        self.assertEqual(pc.Settings({"config_version": 1}, True).canvas, "profile")

class Validation(unittest.TestCase):
    def test_alsa_device_with_comma_and_equals(self):
        self.assertEqual(pc.validate_updates({"mic_device": "hw:CARD=NT1,DEV=0"})["mic_device"], "hw:CARD=NT1,DEV=0")
        with self.assertRaises(ValueError):
            pc.validate_updates({"mic_device": "a b"})

    def test_presets_per_microphone(self):
        ok = pc.validate_updates({"mic_presets": {"alsa_input.usb-X": {"gain_db": 6, "noise_suppression": True, "limiter": False}}})
        self.assertEqual(ok["mic_presets"]["alsa_input.usb-X"]["gain_db"], 6.0)
        with self.assertRaises(ValueError):
            pc.validate_updates({"mic_presets": [1]})
        # written by hand: what makes no sense is dropped or reset, without blocking every Save
        readable = pc.validate_updates({"mic_presets": {"x y": {}, "m": {"gain_db": "loud", "other": 1, "limiter": "yes"}, "n": 5}})["mic_presets"]
        self.assertEqual(readable, {"m": {"gain_db": None, "noise_suppression": False, "limiter": False}})
        raw_text = pc.Settings({"config_version": 1, "mic_device": "m", "mic_presets": {"m": {"gain_db": "fort"}}}, True)
        self.assertEqual(raw_text.mic_filters, (None, False, False))   # a broken preset does not bring the service down

    def test_filters_follow_chosen_mic(self):
        s = pc.Settings({"config_version": 1, "mic_device": "A", "mic_gain_db": 10, "mic_presets": {"B": {"gain_db": 6, "noise_suppression": True, "limiter": False}}}, True)
        self.assertEqual(s.mic_filters, (10, False, False))   # no preset for A: the general settings
        s2 = pc.Settings({"config_version": 1, "mic_device": "B", "mic_gain_db": 10, "mic_presets": {"B": {"gain_db": 6, "noise_suppression": True, "limiter": False}}}, True)
        self.assertEqual(s2.mic_filters, (6, True, False))

    def test_example_has_all_new_keys(self):
        ex = json.loads((BIN.parent / "config/example-config.json").read_text())
        for k in ("canvas", "auto_on", "mic_presets", "allowed_hosts", "setup_done"):
            self.assertIn(k, ex)
        self.assertEqual((ex["canvas"], ex["setup_done"]), ("profile", False))


class AllowedHost(unittest.TestCase):
    def test_names_and_addresses(self):
        ok = lambda h, **kw: pc.host_allowed(h, own_names=kw.get("own", set()), extra=kw.get("extra", ()))
        for h in ("127.0.0.1:8726", "localhost:8726", "[::1]:8726", "192.0.2.5:8726", "172.16.0.2"):
            self.assertTrue(ok(h), h)
        for h in ("evil.example", "evil.example:8726", "rebind.127.0.0.1.evil.example"):
            self.assertFalse(ok(h), h)
        self.assertTrue(ok("box.tail.example:8727", own={"box.tail.example"}))
        self.assertFalse(ok("other.tail.example:8727", own={"box.tail.example"}))
        self.assertTrue(ok("my-panel.test:80", extra=["my-panel.test"]))

    def test_tailscale_name_read_at_runtime(self):
        fake = mock.Mock(return_value=mock.Mock(stdout=json.dumps({"Self": {"DNSName": "Box.Tail.example."}})))
        pc._SELF_NAMES.update(at=-1e9, names=set())
        self.assertEqual(pc.tailscale_self_names(now=1000.0, run=fake), {"box.tail.example"})
        without = mock.Mock(side_effect=FileNotFoundError)
        pc._SELF_NAMES.update(at=-1e9, names=set())
        self.assertEqual(pc.tailscale_self_names(now=2000.0, run=without), set())

    def test_failed_serial_cache_does_not_block_pixel_cam(self):
        pc._SERIALS.clear(); pc._FAILED.clear()
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(stdout="", returncode=1)
        with mock.patch.object(pc.subprocess, "run", fake):
            pc.ro_serialno("x:5555", now=100.0)
            pc.ro_serialno("x:5555", now=101.0)            # the panel: 30 s pause
            self.assertEqual(len(calls), 1)
            pc.ro_serialno("x:5555", now=102.0, use_negative_cache=False)   # pixel-cam: try again
            self.assertEqual(len(calls), 2)
        pc._FAILED.clear()


def module(config, name_):
    return load_module(BIN / "pixel-obs", name_, make_home(config))


class PowerOn(unittest.TestCase):
    def test_webcam_present_at_start_stays_off(self):
        for auto_on, expected in (("plug", True), ("never", True), ("always", False)):
            po = module({"config_version": 1, "auto_on": auto_on}, "po_auto_" + auto_on)
            with mock.patch.object(po, "pixel_node", lambda: "/dev/video0"):
                self.assertEqual(po.Guard().usb_seen, expected, auto_on)

    def test_webcam_plugged_later_turns_on(self):
        po = module({"config_version": 1}, "po_auto_absent")
        with mock.patch.object(po, "pixel_node", lambda: None):
            self.assertFalse(po.Guard().usb_seen)

    def test_auto_on_always_powers_at_start(self):
        po = module(EXISTING_CONFIG, "po_auto_legacy")
        with mock.patch.object(po, "pixel_node", lambda: "/dev/video0"):
            self.assertFalse(po.Guard().usb_seen)

    def test_watch_adb_calls_run_off_the_loop(self):
        import inspect
        po = module({"config_version": 1}, "po_auto_src")
        src = inspect.getsource(po.Guard.watch)
        self.assertNotIn(" adb_usb_serial()", src.replace("to_thread(adb_usb_serial)", ""))


class MicEverywhere(unittest.TestCase):
    def test_created_mic_added_to_every_scene(self):
        po = module({"config_version": 1, "mic_device": "alsa_input.test"}, "po_mic_scenes")

        async def sc(g):
            await g.resolve_mic()
        _, j = launched(po, sc, {"GetInputList": {"inputs": []}, "GetSceneList": {"scenes": [{"sceneName": "Pixel USB"}, {"sceneName": "My scene"}, {"sceneName": "Other"}]},
                              "GetSceneItemList": {"sceneItems": []}})
        added_items = sorted(d["sceneName"] for t, d in j if t == "CreateSceneItem" and d["sourceName"] == po.CREATED_MIC)
        self.assertEqual(added_items, ["My scene", "Other"])   # the USB scene gets it on creation
        created_items = [d for t, d in j if t == "CreateInput" and d["inputName"] == po.CREATED_MIC]
        self.assertEqual(created_items[0]["sceneName"], "Pixel USB")

    def test_global_mic_preferred_and_always_on_air(self):
        po = module({"config_version": 1, "mic_device": "alsa_input.test"}, "po_mic_global")

        async def sc(g):
            await g.resolve_mic()
            return g.mic_source, await g.mic_on_air()
        (name_, on_air), j = launched(po, sc, dict(MIC_INPUTS, GetSpecialInputs={"mic1": "Mic/Aux", "desktop1": None}))
        self.assertEqual((name_, on_air), ("Mic/Aux", True))
        self.assertEqual([t for t, _ in j if t.startswith("Create")], [])   # nothing created

    def test_scene_mic_off_air(self):
        po = module({"config_version": 1, "mic_device": "alsa_input.test", "mic": "My mic"}, "po_mic_hors")

        async def sc(g):
            g.mic_source = "My mic"
            return await g.mic_on_air()

        def items(d):
            return {"Scene A": {"sceneItems": [{"sourceName": "My mic", "sceneItemEnabled": True}]},
                    "Hidden": {"sceneItems": [{"sourceName": "My mic", "sceneItemEnabled": False}]},
                    "Nested": {"sceneItems": [{"sourceName": "Scene A", "sourceType": "OBS_SOURCE_TYPE_SCENE", "sceneItemEnabled": True}]},
                    }.get(d["sceneName"], {"sceneItems": [{"sourceName": "Other", "sceneItemEnabled": True}]})

        def on_air(scene):
            return launched(po, sc, {"GetSpecialInputs": {"mic1": None}, "GetCurrentProgramScene": {"sceneName": scene}, "GetSceneItemList": items})[0]
        self.assertFalse(on_air("Other scene"))
        self.assertTrue(on_air("Scene A"))
        self.assertFalse(on_air("Hidden"))   # hidden source: OBS does not capture it
        self.assertTrue(on_air("Nested"))  # in a nested scene: captured


class Profile(unittest.TestCase):
    def responses(self, state):
        return {"GetProfileList": lambda _: {"currentProfileName": state["name"], "profiles": list(state["profiles"])},
                "GetProfileParameter": {"parameterValue": "x"}, "GetRecordStatus": {"outputActive": False},
                "GetSceneList": {"scenes": [{"sceneName": "Pixel USB"}, {"sceneName": "Pixel Wi-Fi"}]}, "GetInputList": {"inputs": [{"inputName": "Webcam Pixel"}]},
                "GetSceneItemList": {"sceneItems": [{"sourceName": "Webcam Pixel"}]},
                "GetVideoSettings": {"baseWidth": 1920, "baseHeight": 1080, "outputWidth": 1920, "outputHeight": 1080, "fpsNumerator": 60, "fpsDenominator": 1},
                "GetSceneItemId": {"sceneItemId": 1}, "GetSceneItemTransform": {"sceneItemTransform": {"sourceWidth": 1920, "sourceHeight": 1080}}}

    def test_current_canvas_restores_user_profile_first(self):
        po = module({"config_version": 1, "canvas": "current"}, "po_prof_current")
        state = {"name": po.VERTICAL_PROFILE, "profiles": ["Mine", po.VERTICAL_PROFILE]}

        async def sc(g):
            g.state["previous_profile"] = "Mine"
            with mock.patch.object(po, "pixel_node", lambda: "/dev/video0"):
                await g.format("vertical")
        _, j = launched(po, sc, self.responses(state))
        self.assertIn(("SetCurrentProfile", {"profileName": "Mine"}), [(t, d) for t, d in j if t == "SetCurrentProfile"])

    def test_horizontal_in_user_profile_keeps_frame_rate(self):
        po = module({"config_version": 1, "canvas": "profile", "fps": 30}, "po_prof_fps")
        state = {"name": "Mine", "profiles": ["Mine"]}

        async def sc(g):
            g.source = "wifi"
            with mock.patch.object(po, "pixel_node", lambda: None), mock.patch.object(po, "adb_usb_serial", lambda: None), \
                    mock.patch.object(po, "adb_wifi_serial", lambda: "w:5555"), mock.patch.object(po, "start_wifi", lambda: True):
                await g.format("horizontal")
        _, j = launched(po, sc, self.responses(state))
        fps = [d for t, d in j if t == "SetVideoSettings" and "fpsNumerator" in d]
        self.assertEqual(fps, [])


def stateful_fake_obs(po, panel_config=None):
    """A fake OBS holding the state that the Test must give back."""
    state = {"scene": "My scene", "profile": "Mine", "profiles": ["Mine"], "device": "alsa_input.real", "filters": [], "offset": 0, "video": {"baseWidth": 1920, "baseHeight": 1080, "outputWidth": 1920, "outputHeight": 1080, "fpsNumerator": 30, "fpsDenominator": 1},
            "recording": False, "streaming": False}
    journal = []

    async def req(typ, data=None, timeout=10):
        journal.append((typ, dict(data or {})))
        d = data or {}
        if typ == "GetCurrentProgramScene":
            return {"sceneName": state["scene"]}
        if typ == "SetCurrentProgramScene":
            state["scene"] = d["sceneName"]; return {}
        if typ == "GetProfileList":
            return {"currentProfileName": state["profile"], "profiles": list(state["profiles"])}
        if typ in ("SetCurrentProfile", "CreateProfile"):
            state["profile"] = d["profileName"]
            if d["profileName"] not in state["profiles"]:
                state["profiles"].append(d["profileName"])
            return {}
        if typ == "RemoveProfile":
            state["profiles"].remove(d["profileName"]); return {}
        if typ == "GetVideoSettings":
            return dict(state["video"])
        if typ == "SetVideoSettings":
            state["video"].update(d); return {}
        if typ == "GetRecordStatus":
            return {"outputActive": state["recording"]}
        if typ == "GetStreamStatus":
            return {"outputActive": state["streaming"]}
        if typ == "GetInputList":
            return {"inputs": [{"inputName": "Mic/Aux", "inputKind": "pulse_input_capture"}]}
        if typ == "GetSpecialInputs":
            return {"mic1": "Mic/Aux"}
        if typ == "GetInputSettings":
            return {"inputSettings": {"device_id": state["device"]}}
        if typ == "SetInputSettings":
            if d["inputName"] == "Mic/Aux" and "device_id" in d["inputSettings"]:
                state["device"] = d["inputSettings"]["device_id"]
            return {}
        if typ == "GetSourceFilterList":
            return {"filters": [{"filterName": n, "filterKind": "k", "filterSettings": {}, "filterEnabled": True, "filterIndex": i}
                                for i, n in enumerate(state["filters"])]}
        if typ == "GetInputAudioSyncOffset":
            return {"inputAudioSyncOffset": state["offset"]}
        if typ == "SetInputAudioSyncOffset":
            state["offset"] = d["inputAudioSyncOffset"]; return {}
        if typ == "CreateSourceFilter":
            state["filters"].append(d["filterName"]); return {}
        if typ == "RemoveSourceFilter":
            state["filters"].remove(d["filterName"]); return {}
        if typ == "GetSceneList":
            return {"scenes": [{"sceneName": "Pixel USB"}, {"sceneName": "Pixel Wi-Fi"}, {"sceneName": "My scene"}]}
        if typ == "GetSceneItemList":
            return {"sceneItems": [{"sourceName": "Webcam Pixel"}]}
        if typ == "GetSceneItemId":
            return {"sceneItemId": 1}
        if typ == "GetSceneItemTransform":
            return {"sceneItemTransform": {"sourceWidth": 1920, "sourceHeight": 1080}}
        if typ == "GetSourceScreenshot":
            return {"imageData": "data:image/jpeg;base64,AAAA"}
        return {}
    return state, journal, req


class TestRestoreSteps(unittest.TestCase):
    """The Test restores the state even when OBS refuses a step, or before anything is saved."""

    def play(self, config, name_, scenario, failure=None, nodes=None, obs_state=None, series_=None):
        po = module(config, name_)
        state, journal, req = stateful_fake_obs(po)
        if obs_state:
            state.update(obs_state)
        calls = []

        async def req2(typ, data=None, timeout=10):
            if failure and failure(typ, data or {}):
                journal.append((typ, dict(data or {})))
                raise po.ObsError("refused " + typ)
            return await req(typ, data, timeout)
        following = iter(nodes or [])

        def node_():
            return next(following, "/dev/video0") if nodes is not None else "/dev/video0"

        async def go():
            with mock.patch.object(po, "obs_age", lambda: 10 ** 6), mock.patch.object(po, "sh", lambda *a, **k: calls.append(a) or ""), \
                    mock.patch("asyncio.sleep", sleeps), mock.patch.object(po, "pixel_node", node_), mock.patch.object(po, "adb_usb_serial", lambda: series_):
                g = po.Guard()
                g.obs.req = req2
                g.obs.ws = object()
                g.state.update(camera=False, mode="vertical")
                return await scenario(g, po)
        return asyncio.run(go()), state, journal, calls

    def test_global_mic_restored_before_anything_saved(self):
        async def sc(g, po):
            return await g.trial({"mic_device": "alsa_input.other", "mic_gain_db": 6, "mic_limiter": True})
        _, state, j, _ = self.play({"config_version": 1}, "po_r2_nomic", sc, obs_state={"offset": 0})
        self.assertEqual(state["device"], "alsa_input.real")   # the user's microphone is restored
        self.assertEqual(state["filters"], [])
        self.assertEqual(state["offset"], 0)

    def test_camera_restored_after_obs_error_midway(self):
        async def sc(g, po):
            res = await g.trial({})
            return res, g.state["camera"]
        # power on fails while switching scene (once): camera, profile and canvas come back
        seen = []
        def failure(typ, d):
            if typ == "SetCurrentProgramScene" and d["sceneName"] == "Pixel USB" and not seen:
                seen.append(1); return True
        with self.assertRaises(Exception):
            self.play({"config_version": 1, "mic_device": "alsa_input.real", "canvas": "profile"}, "po_r2_mi", sc, failure=failure)
        # the exception goes up to the button (error message), but the state must be restored: checked below
        seen.clear()
        async def sc2(g, po):
            try:
                await g.trial({})
            except po.ObsError:
                pass
            return g.state["camera"], g.usb_seen
        (camera, usb_seen), state, j, calls = self.play({"config_version": 1, "mic_device": "alsa_input.real", "canvas": "profile"}, "po_r2_mi2", sc2, failure=failure)
        self.assertFalse(camera)
        self.assertEqual((state["profile"], state["profiles"], state["video"]["baseWidth"], state["scene"]), ("Mine", ["Mine"], 1920, "My scene"))
        self.assertTrue(any(a[1:2] == ("off",) for a in calls))   # the phone stream is stopped
        self.assertTrue(usb_seen)

    def test_restore_continues_when_a_step_is_refused(self):
        async def sc(g, po):
            res = await g.trial({})
            return res
        step_no = []

        def failure(typ, d):
            if typ == "SetCurrentProgramScene" and d["sceneName"] == "Pixel USB":
                step_no.append(1)   # the camera is on: what follows is the restore
            return bool(step_no) and typ == "SetInputSettings" and d.get("inputName") == "Webcam Pixel" and d["inputSettings"].get("device_id") == ""
        res, state, j, calls = self.play({"config_version": 1, "mic_device": "alsa_input.real", "canvas": "profile"}, "po_r2_pas", sc, failure=failure)
        self.assertTrue(any(a[1:2] == ("off",) for a in calls))
        self.assertEqual((state["profile"], state["profiles"], state["scene"]), ("Mine", ["Mine"], "My scene"))   # the rest is restored
        self.assertTrue(any("Could not put everything back" in n for n in res["notes"]))
        self.assertFalse(any("turned off again" in n for n in res["notes"]))

    def test_webcam_appearing_during_test_is_removed(self):
        async def sc(g, po):
            await g.trial({})
            return g.usb_seen
        usb_seen, state, j, calls = self.play({"config_version": 1, "mic_device": "alsa_input.real"}, "po_r2_uvc", sc,
                                            nodes=[None, None, "/dev/video0", "/dev/video0", "/dev/video0", "/dev/video0", "/dev/video0", "/dev/video0"],
                                            series_="USBSER1")
        self.assertTrue(usb_seen)
        self.assertIn(("adb", "-s", "USBSER1", "shell", "svc usb setFunctions"), calls)   # THIS phone, not another

    def test_no_usb_phone_no_adb_restore_command(self):
        async def sc(g, po):
            await g.trial({})
        _, state, j, calls = self.play({"config_version": 1, "mic_device": "alsa_input.real"}, "po_r2_pasusb", sc,
                                       nodes=[None, None, "/dev/video0", "/dev/video0", "/dev/video0", "/dev/video0", "/dev/video0", "/dev/video0"])
        self.assertFalse([a for a in calls if a and a[0] == "adb"])

    def test_named_mic_missing_test_still_answers(self):
        async def sc(g, po):
            return await g.trial({"mic_gain_db": 6})
        def failure(typ, d):
            return typ in ("GetSourceFilterList", "GetInputSettings", "GetInputAudioSyncOffset") and d.get("sourceName", d.get("inputName")) == "Absent"
        res, state, j, _ = self.play({"config_version": 1, "mic": "Absent", "mic_device": "alsa_input.real"}, "po_r2_absent", sc, failure=failure)
        self.assertIn("mic", res)

    def test_watched_mic_source_restored_after_test(self):
        async def sc(g, po):
            before = g.mic_source
            await g.trial({"mic_device": ""})   # "None" on screen: the Test manages no microphone
            return before, g.mic_source
        (before, after), *_ = self.play({"config_version": 1, "mic": "Mic/Aux", "mic_device": "alsa_input.real"}, "po_r2_source", sc)
        self.assertEqual(before, after)

    def test_default_device_restored_as_default(self):
        po = module({"config_version": 1}, "po_r2_defaut")
        state, journal, req = stateful_fake_obs(po)
        async def req2(typ, data=None, timeout=10):
            if typ == "GetInputSettings":
                return {"inputSettings": {}}   # OBS does not list what is default
            return await req(typ, data, timeout)

        async def go():
            with mock.patch("asyncio.sleep", sleeps):
                g = po.Guard()
                g.obs.req = req2
                g.mic_source = "Mic/Aux"
                snap = await g.snapshot_mic()
                return snap["device_id"]
        self.assertEqual(asyncio.run(go()), "default")

    def test_no_save_during_test(self):
        po = module({"config_version": 1}, "po_r2_save")

        async def go():
            g = po.Guard()
            g.trial_running = True
            with self.assertRaises(po.Busy):
                await g.save_prefs({"fps": 60})
        asyncio.run(go())

    def test_choosing_plugged_webcam_does_not_power_it(self):
        po = module({"config_version": 1, "auto_on": "plug"}, "po_r2_choice")

        async def go():
            g = po.Guard()
            g.obs.ws = None
            with mock.patch.object(po, "pixel_node", lambda: "/dev/video0"), mock.patch.object(po.pc, "save", lambda u: po.pc.Settings({"config_version": 1, "camera_glob": "/dev/v4l/by-id/x", **u}, True)):
                g.usb_seen = False
                await g.save_prefs({"camera_glob": "/dev/v4l/by-id/x"})
                return g.usb_seen
        self.assertTrue(asyncio.run(go()))


class TestRestoresCamera(unittest.TestCase):
    def launched(self, po, scenario, obs_state=None):
        state, journal, req = stateful_fake_obs(po)
        if obs_state:
            state.update(obs_state)

        async def go():
            with mock.patch.object(po, "obs_age", lambda: 10 ** 6), mock.patch.object(po, "sh", lambda *a, **k: ""), mock.patch("asyncio.sleep", sleeps), \
                    mock.patch.object(po, "pixel_node", lambda: "/dev/video0"), mock.patch.object(po, "adb_usb_serial", lambda: None):
                g = po.Guard()
                g.obs.req = req
                g.obs.ws = object()
                g.state.update(camera=False, mode="vertical")
                return await scenario(g)
        return asyncio.run(go()), state, journal

    def test_camera_turned_on_for_test_then_restored(self):
        po = module({"config_version": 1, "mic_device": "alsa_input.real", "canvas": "current"}, "po_test_rend")

        async def sc(g):
            g.state_before = (g.state["camera"], g.state["mode"])
            res = await g.trial({})
            return res, g.state["camera"], g.state_before
        (res, camera_after, before), state, j = self.launched(po, sc)
        self.assertEqual((camera_after, before[0]), (False, False))
        self.assertEqual(state["scene"], "My scene")          # the live scene is restored
        self.assertEqual(state["video"]["baseWidth"], 1920)   # and the canvas
        self.assertEqual((state["profile"], state["profiles"]), ("Mine", ["Mine"]))   # the profile created by the Test is removed
        self.assertTrue(any("turned on for the test and turned off again" in n for n in res["notes"]))
        self.assertIsNotNone(res["image"])
        self.assertTrue(any(t == "SetCurrentProgramScene" and d["sceneName"] == "Pixel USB" for t, d in j))   # it was indeed turned on

    def test_profile_created_by_test_is_removed(self):
        po = module({"config_version": 1, "mic_device": "alsa_input.real", "canvas": "profile"}, "po_test_profil")

        async def sc(g):
            return await g.trial({})
        res, state, j = self.launched(po, sc)
        self.assertEqual((state["profile"], state["profiles"]), ("Mine", ["Mine"]))
        self.assertIn("CreateProfile", [t for t, _ in j])   # it was indeed used
        self.assertIn("RemoveProfile", [t for t, _ in j])
        self.assertEqual(state["video"]["baseWidth"], 1920)   # the user's canvas did not move

    def test_camera_already_on_is_untouched(self):
        po = module({"config_version": 1, "mic_device": "alsa_input.real"}, "po_test_deja")

        async def sc(g):
            g.state["camera"] = True
            res = await g.trial({})
            return res, g.state["camera"]
        (res, after), state, j = self.launched(po, sc)
        self.assertTrue(after)
        self.assertNotIn("SetCurrentProgramScene", [t for t, _ in j])
        self.assertFalse(any("turned off again" in n for n in res["notes"]))

    def test_refused_while_recording_or_streaming(self):
        for key_ in ("recording", "streaming"):
            for camera in (False, True):
                po = module({"config_version": 1, "mic_device": "alsa_input.real"}, f"po_test_enreg_{key_}_{camera}")

                async def sc(g):
                    g.state["camera"] = camera
                    with self.assertRaises(po.Busy):
                        await g.trial({"mic_device": "alsa_input.other", "mic_gain_db": 6})
                    return g.state["camera"]
                after, state, j = self.launched(po, sc, {key_: True})
                self.assertEqual(after, camera)
                taps = {t for t, _ in j} & {"SetCurrentProgramScene", "SetInputSettings", "CreateSourceFilter", "SetInputAudioSyncOffset"}
                self.assertFalse(taps, (key_, camera, taps))

    def test_on_screen_choice_applied_then_saved_state_restored(self):
        po = module({"config_version": 1, "mic_device": "alsa_input.real"}, "po_test_ecran")

        async def sc(g):
            g.state["camera"] = True   # no power on: only the microphone is looked at
            res = await g.trial({"mic_device": "alsa_input.other", "mic_presets": {"alsa_input.other": {"gain_db": 6, "noise_suppression": False, "limiter": True}}})
            return res
        _, state, j = self.launched(po, sc)
        during = [d["inputSettings"]["device_id"] for t, d in j if t == "SetInputSettings" and d["inputName"] == "Mic/Aux" and "device_id" in d["inputSettings"]]
        self.assertEqual(during, ["alsa_input.other", "alsa_input.real"])   # set, then restored
        self.assertEqual(state["device"], "alsa_input.real")
        self.assertEqual(state["filters"], [])   # the test filters were removed

    def test_second_test_at_once_refused(self):
        po = module({"config_version": 1, "mic_device": "alsa_input.real"}, "po_test_double")
        state, journal, req = stateful_fake_obs(po)

        async def go():
            with mock.patch.object(po, "obs_age", lambda: 10 ** 6), mock.patch.object(po, "sh", lambda *a, **k: ""), \
                    mock.patch.object(po, "pixel_node", lambda: "/dev/video0"):
                g = po.Guard()
                g.obs.req = req
                g.obs.ws = object()
                g.state["camera"] = True
                first = asyncio.ensure_future(g.trial({}))
                await asyncio.sleep(0.05)
                with self.assertRaises(po.Busy):
                    await g.trial({})
                await first
                return g.trial_running
        self.assertFalse(asyncio.run(go()))

    def test_off_air_mic_not_reported_silent(self):
        po = module({"config_version": 1, "mic": "My mic", "mic_device": "alsa_input.real"}, "po_test_hors")
        state, journal, req = stateful_fake_obs(po)

        async def req2(typ, data=None, timeout=10):
            if typ == "GetSpecialInputs":
                return {"mic1": None}
            if typ == "GetSceneItemId":
                raise po.ObsError("No scene items were found")
            return await req(typ, data, timeout)

        async def go():
            with mock.patch.object(po, "obs_age", lambda: 10 ** 6), mock.patch.object(po, "sh", lambda *a, **k: ""), mock.patch("asyncio.sleep", sleeps):
                g = po.Guard()
                g.obs.req = req2
                g.obs.ws = object()
                g.state["camera"] = True
                return await g.trial({})
        res = asyncio.run(go())
        self.assertEqual(res["mic"]["state"], "off_air")


class LivePreferences(unittest.TestCase):
    def test_chosen_serial_keeps_measured_delay(self):
        home = make_home({"config_version": 1})
        po = load_module(BIN / "pixel-obs", "po_delai_serie", home)
        state, journal, req = stateful_fake_obs(po)
        import os
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            po.DELAY_FILE = home / "delai.json"
            po.write_delays({po.delay_key("wifi"): 655})   # measured without a serial number
            async def go():
                with mock.patch.object(po, "sh", lambda *a, **k: ""), mock.patch("asyncio.sleep", sleeps):
                    g = po.Guard()
                    g.obs.req = req
                    g.obs.ws = object()
                    cfgf = home / ".config/pixel-camera/config.json"
                    with mock.patch.dict(os.environ, {"PIXEL_CAMERA_CONFIG": str(cfgf)}):
                        await g.save_prefs({"phone_serial": "SER1"})
                        return po.read_delays()
            delay_map = asyncio.run(go())
        self.assertEqual(delay_map.get("wifi:SER1|-"), 655)

    def test_wifi_settings_restart_running_stream(self):
        home = make_home({"config_version": 1})
        po = load_module(BIN / "pixel-obs", "po_flux_chaud", home)
        state, journal, req = stateful_fake_obs(po)
        import os
        calls = []

        async def go():
            with mock.patch.object(po, "sh", lambda *a, **k: calls.append(a) or ""), mock.patch("asyncio.sleep", sleeps), \
                    mock.patch.object(po, "start_wifi", lambda: calls.append(("start",)) or True):
                g = po.Guard()
                g.obs.req = req
                g.obs.ws = object()
                g.state["camera"] = True
                g.source = "wifi"
                cfgf = home / ".config/pixel-camera/config.json"
                with mock.patch.dict(os.environ, {"PIXEL_CAMERA_CONFIG": str(cfgf)}):
                    await g.save_prefs({"fps": 60})
        asyncio.run(go())
        self.assertIn(("start",), calls)   # the stream was restarted with the new fps


class Phone(unittest.TestCase):
    def test_two_phones_without_choice_say_why(self):
        po = module({"config_version": 1}, "po_tel_ambigu")
        output = ("List of devices attached\n192.0.2.41:5555 device product:husky model:Pixel_8_Pro device:husky\n"
                  "192.0.2.35:5555 device product:a16nseea model:SM_A165F device:a16\n")
        with mock.patch.object(po, "pixel_node", lambda: None), mock.patch.object(po, "adb_devices", lambda: pc.parse_adb_devices(output)):
            state, reason = po.phone_detail()
        self.assertEqual(state, "absent")
        self.assertIn("choose one in Settings", reason)

    def test_single_phone_is_taken(self):
        po = module({"config_version": 1}, "po_tel_un")
        output = "List of devices attached\n192.0.2.41:5555 device product:husky model:Pixel_8_Pro device:husky\n"
        with mock.patch.object(po, "pixel_node", lambda: None), mock.patch.object(po, "adb_devices", lambda: pc.parse_adb_devices(output)):
            self.assertEqual(po.phone_detail(), ("wifi", ""))


if __name__ == "__main__":
    unittest.main()


class Hardening(unittest.TestCase):
    def test_uppercase_hand_written_choices(self):
        self.assertEqual(pc.Settings({"config_version": 1, "auto_on": "Never", "canvas": " PROFILE "}, True).auto_on, "never")
        self.assertEqual(pc.Settings({"config_version": 1, "auto_on": "n'importe quoi"}, True).auto_on, "plug")

    def test_strict_host_header(self):
        for bad_value in ("evil.example:1:2", "evil.example :80", "a b", "", "[::1", "\u00e9vil.example"):
            self.assertFalse(pc.host_allowed(bad_value, own_names=set()), bad_value)
        for good in ("127.0.0.1:8726", "[::1]:8726", "localhost", "LOCALHOST:80"):
            self.assertTrue(pc.host_allowed(good, own_names=set()), good)
