"""Tests of pixel-obs: webcam framing and microphone reconnection decision (pure computations, no OBS)."""
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

_p = Path(__file__).resolve().parent.parent / "bin" / "pixel-obs"
_spec = importlib.util.spec_from_loader("pixel_obs", importlib.machinery.SourceFileLoader("pixel_obs", str(_p)))
po = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(po)


class Framing(unittest.TestCase):
    def test_canvas_per_scene(self):
        self.assertEqual(po.canvas_size("C920", [po.S.source_second_webcam], "vertical"), (1920, 1080))
        self.assertEqual(po.canvas_size(po.S.scene_wifi, ["Pixel"], "vertical"), (1080, 1920))
        self.assertEqual(po.canvas_size(po.S.scene_usb, ["Webcam Pixel"], "horizontal"), (1920, 1080))
        self.assertIsNone(po.canvas_size("Pixel", ["Pixel"], "vertical"))

    def test_vertical_fills_frame_mirrored(self):
        t = po.transform(1080, 1920, 1920, 1080, 90, True)
        self.assertEqual(t["rotation"], 90.0)
        self.assertAlmostEqual(t["scaleX"], 1.0)
        self.assertAlmostEqual(t["scaleY"], -1.0)  # horizontal mirror on screen after a 90° rotation
        self.assertEqual((t["positionX"], t["positionY"]), (540, 960))

    def test_horizontal_phone_sideways(self):
        t = po.transform(1920, 1080, 1920, 1080, 0, True)
        self.assertEqual(t["rotation"], 0.0)
        self.assertAlmostEqual(t["scaleX"], -1.0)
        self.assertAlmostEqual(t["scaleY"], 1.0)

    def test_never_black_bars(self):
        # landscape picture in a vertical frame: fills the height (cropped on the sides)
        t = po.transform(1080, 1920, 1920, 1080, 0, False)
        self.assertAlmostEqual(t["scaleY"] * 1080, 1920)
        self.assertGreaterEqual(t["scaleX"] * 1920, 1080)

    def test_unknown_source_size(self):
        self.assertEqual(po.transform(1080, 1920, 0, 0, 90, False)["scaleX"], 1.0)

    def test_rotation_by_mode_and_flip(self):
        self.assertEqual(po.rotation({"mode": "vertical", "flipped": False}), 90)
        self.assertEqual(po.rotation({"mode": "vertical", "flipped": True}), 270)
        self.assertEqual(po.rotation({"mode": "horizontal", "flipped": True}), 180)
        self.assertEqual(po.rotation({"mode": "horizontal", "flipped": False, "quarter": 1}), 90)
        self.assertEqual(po.rotation({"mode": "vertical", "flipped": True, "quarter": 3}), 180)


class Microphone(unittest.TestCase):
    def test_meter_alive_or_dead(self):
        self.assertTrue(po.mic_alive([[0.001, 0.003, 0.003]]))          # noise floor of a microphone
        self.assertTrue(po.mic_alive([[0.0, 0.0, 0.004]]))              # microphone muted in OBS
        self.assertFalse(po.mic_alive([]))                              # source without stream
        self.assertFalse(po.mic_alive([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]))  # device absent

    def test_meter_empty_for_6_s(self):
        self.assertTrue(po.mic_needs_repair(100, 99.9, 93, 0))

    def test_recent_sound(self):
        self.assertFalse(po.mic_needs_repair(100, 99.9, 98, 0))

    def test_no_more_meters(self):
        self.assertFalse(po.mic_needs_repair(100, 90, 50, 0))

    def test_no_two_repairs_close_together(self):
        self.assertFalse(po.mic_needs_repair(100, 99.9, 50, 90))


class Latency(unittest.TestCase):
    """The OBS audio offset compensates the picture lag: the measurement must find it."""

    def test_picture_delayed_350_ms(self):
        """5 claps at irregular times. In the picture two hands (two light squares) close quickly (0.3 s) and stop on
        contact 350 ms after each clap of the sound, with the grain of a real camera: the measurement must find about
        350 ms."""
        import random, subprocess, tempfile
        random.seed(1)
        folder = Path(tempfile.mkdtemp())
        fps, duration, w, h = 30, 9, 64, 36
        clams = [1.0, 2.4, 3.9, 5.5, 7.0]
        frame_ = bytearray()
        for k in range(fps * duration):
            t = k / fps
            gap = 20   # gap between the hands (px); 0 = touching
            for c in clams:
                contact = c + 0.35
                if contact - 0.3 <= t < contact:
                    gap = int(20 * (contact - t) / 0.3)
                elif contact <= t < contact + 0.2:
                    gap = 0
                elif contact + 0.2 <= t < contact + 0.8:   # they move apart slowly, like real hands
                    gap = int(20 * (t - contact - 0.2) / 0.6)
            img = bytearray(random.randint(20, 60) for _ in range(w * h))
            for y in range(10, 26):
                for x in range(32 - gap - 8, 32 - gap):
                    img[y * w + x] = 200
                for x in range(32 + gap, 32 + gap + 8):
                    img[y * w + x] = 200
            frame_.extend(img)
        (folder / "image.raw").write_bytes(bytes(frame_))
        sound = "+".join(f"20000*between(t\\,{c}\\,{c}+0.05)" for c in clams)
        subprocess.run(["ffmpeg", "-y", "-v", "error",
                        "-f", "rawvideo", "-pix_fmt", "gray8", "-s", f"{w}x{h}", "-r", str(fps), "-i", str(folder / "image.raw"),
                        "-f", "lavfi", "-i", f"aevalsrc='{sound}':s=48000:d={duration}",
                        "-shortest", str(folder / "test.mp4")], check=True, capture_output=True)
        lag, details = po.measured_latency(str(folder / "test.mp4"))
        self.assertIsNotNone(lag, details)
        self.assertTrue(300 <= lag <= 433, f"lag found {lag} ms ({details})")

    def test_synthetic_clap_curves(self):
        """Synthetic onset and motion curves (tests/clap-synthetic.json) with a picture lag of 667 ms."""
        import json
        d = json.loads((Path(__file__).parent / "clap-synthetic.json").read_text())
        lag, c = po.offset(d["onsets"], d["motion_stops"])
        self.assertTrue(633 <= lag <= 733, f"lag found {lag} ms")
        self.assertGreater(c, 0.25)

    def test_corrected_clap_returns_to_zero(self):
        """The same clap with the sound delayed by 680 ms: almost no offset must remain."""
        import json
        d = json.loads((Path(__file__).parent / "clap-synthetic.json").read_text())
        shifted = [0.0] * round(0.68 * 30) + d["onsets"][:-round(0.68 * 30)]
        lag, _ = po.offset(shifted, d["motion_stops"])
        self.assertTrue(-50 <= lag <= 50, f"remaining offset {lag} ms")

    def test_file_too_short(self):
        self.assertEqual(po.measured_latency("/nonexistent/none.mp4")[0], None)


class Restart(unittest.TestCase):
    def test_backoff_after_three_restarts_without_picture(self):
        self.assertEqual(po.restart_pause(0), 15)
        self.assertEqual(po.restart_pause(3), 60)


if __name__ == "__main__":
    unittest.main()
