# Camera (app/)
- `server.py` page and WebSocket (own thread), `core.py` state, cameras, takes (GLib loop owns it, the web thread only `post`s),
  `loop.py` loop station, `video.py` cameras, layout, preview and file, `engine.c` sound, `devices.py` device lists, `sync.py`
  clap measure, `web/` the page (`ui.css` generated, never edited). A command the page may send: `COMMANDS` in `server.py`.
- The page captures nothing: sound and picture stay on this PC, the preview is JPEG, newest picture only.
- The engine owns the only audio clock: input n = timeline n - t0, output n = timeline n - t0 + L (L = measured headphone delay).
- Two inputs (`in`, `in2`) are summed into the loops; a take's raw file holds 3 interleaved channels (microphone, second
  microphone, loops) that `video.mux` mixes, levels (`SOUND`) and, when useful, keeps apart in `<take> tracks/`.
  Loudness is measured on the stereo file as delivered (two identical channels read 3 dB louder than one).
- No malloc, lock or file access in `on_process`. Never open `bluez_input.*` (it drops the headphones to phone quality).
- Never touch the default devices or OBS; the microphone gain only moves when the user moves the slider.
- Never cut a Pixel stream the app did not start, never switch the phone's USB mode over the air.
- Interface in English. Before committing: `tests/test_pixel.py`, `tests/test_engine.py` (also with `0.3`), `tests/web.py OUT`, `tests/sync.py single|side|pause|layer`;
  `tests/web.py OUT serve` gives a page with fake cameras on 8799 (`CAMERA_TEST_PORT` to change it); `tests/endurance.py CAMERA MINUTES [CAMERA2]` films for real
  (warn the user first). After a change: `systemctl --user restart camera` (finishes a running take and saves unsaved loops).
