# camera-studio

<p align="center"><img src="docs/banner.svg" alt="camera-studio: a recording studio in your browser, on Linux" width="640"></p>

**Film yourself playing or talking on Linux, and keep every microphone and loop as its own track.** For webcams, or an
Android phone inside OBS.

- **One page to record.** Up to two cameras, side by side or picture in picture, horizontal or vertical. No OBS needed.
- **Play over yourself.** A loop station with count-in, metronome, undo and latency calibration.
- **A phone camera that comes back.** The OBS half watches the Android camera and the microphone and reconnects them
  when they stop.

## Install

No Python environment is created: the app uses the system Python, which provides PyGObject.

```sh
git clone https://github.com/emoubarak/camera-studio && cd camera-studio
mkdir -p ~/.local/bin
ln -s "$PWD/camera-studio" ~/.local/bin/camera-studio
camera-studio install            # config and user units, nothing started
camera-studio doctor
```

```text
$ camera-studio doctor
[ok] python: 3.14
[ok] config: ~/.config/camera-studio/config.toml
[ok] ffmpeg: takes and phone stream
[ok] gcc: builds the loop engine
[ok] adb: phone camera
[ok] pw-cli: PipeWire
[ok] python modules: aiohttp, gi, numpy, websockets
```

```sh
camera-studio install --enable   # start the Camera app on http://127.0.0.1:8728/
```

`app/install.sh` does the same for the Camera app in one go and builds the engine. With `--tailscale` it also records the tailnet name and serves the page over HTTPS:

```sh
app/install.sh               # or: app/install.sh --tailscale
```

## Requirements

- Linux with PipeWire and Python 3.12 or later. Package names below are Fedora's.
- Camera app: `gcc pipewire-devel python3-gobject python3-numpy python3-aiohttp gstreamer1-plugins-base gstreamer1-plugins-good gstreamer1-plugins-bad-free gstreamer1-plugin-libav gstreamer1-plugin-openh264 pulseaudio-utils pipewire-utils v4l-utils ffmpeg`
- OBS half: OBS Studio with obs-websocket, `android-tools` (adb), `ffmpeg`, `python3-websockets`, `python3-numpy`, `curl`; `python3-pyqt6-webengine` for the panel window (a browser also works); `socat` for the optional adb relay.
- Phone: Android with USB webcam mode for the USB path, or adb over USB or wireless debugging for the Wi-Fi path. Tested on a Pixel 8 Pro.

## Features

Two parts share the repository and can be installed separately.

| Part | What it is | Page |
| --- | --- | --- |
| `app/` | Camera app: films with up to two cameras, records takes, loop station. No OBS needed. | `http://127.0.0.1:8728/` |
| `bin/`, `obs/` | `pixel-obs` service and `pixel-cam`: puts an Android phone camera into OBS and keeps it there. | `http://127.0.0.1:8726/` |

Camera app:

- One or two cameras, side by side or picture in picture, horizontal or vertical.
- Takes written as `.mov` (H.264, 30 fps, 24-bit PCM) or `.wav` in `~/Videos/Camera`, with each microphone and the loops also saved as separate tracks.
- Markers during a take (key `K`), pause, trash.
- Sound presets: as recorded, music (-14 LUFS), podcast (-16 LUFS).
- Loop station: free or tempo mode, count-in, metronome, undo, saved loops in `~/Music/Guitar Looper`, recovery of unsaved loops after a crash.
- Latency calibration with chirps (sound round trip) and with five hand claps (picture against sound).

OBS half:

- Vertical or horizontal phone camera, over USB (Android webcam mode) or Wi-Fi (scrcpy server over adb).
- Microphone selection, gain, noise suppression and limiter applied to OBS.
- Watches the camera and the microphone and reconnects them when they stop.
- A Lua script for OBS that keeps the latency of the Wi-Fi source constant.

## Configuration

`~/.config/camera-studio/config.toml` (`CAMERA_STUDIO_HOME` moves the folder, `CAMERA_STUDIO_CONFIG` names the file) holds `port`, `origins`, `frames`, `labels`, `mic_gain` and `obs` (also install the `pixel-obs` service). The variables below win over it. They can be set in `~/.config/camera.env` (then `systemctl --user restart camera`):

| Variable | Effect |
| --- | --- |
| `CAMERA_ORIGINS` | Extra origins allowed to open the page's WebSocket (your HTTPS address). |
| `CAMERA_FRAMES` | Origins allowed to frame the page, for a dashboard (`app/install.sh <origin>` sets it). The frame may also set the theme: the page posts `{hub: "ready"}`, the frame answers `{hub: "theme", theme: "light" or "dark" or "auto"}`. |
| `CAMERA_LABELS` | Camera names in the list: `part of the V4L2 name=Label;...` |
| `CAMERA_MIC_GAIN` | `part of the device name=60;...`: show that microphone's preamp gain (volume in dB + 60). |

## Use

`camera-studio serve` runs the Camera app in a terminal; `camera-studio --help` lists every verb. Open `http://127.0.0.1:8728/`.

OBS half:

```sh
./install.sh          # --no-obs, --relays, --relay-to, --expose-https: see the top of the script
```

It links `pixel-obs` and `pixel-cam` into `~/.local/bin`, writes `~/.config/pixel-camera/config.json` if there is none, and enables the service when OBS is running. Open `http://127.0.0.1:8726/` and pick the phone, camera and microphone.

```sh
pixel-obs vertical    # vertical | horizontal | rotate | flip | mirror | off | measure | state
pixel-obs migrate     # renamed config keys and state file of an earlier version (also automatic)
pixel-cam doctor      # which adb path to the phone is fastest
```

Every setting and its default is in `config/example-config.json` and `bin/pixelcommon.py`.

## Scope

- Owns recording, the loop station, and keeping the phone camera and microphone connected in OBS.
- Does not edit video, stream or publish.
- The camera app needs no OBS. The OBS half needs OBS with obs-websocket.

## Data sources

Links checked 2026-12-24.

- Cameras and microphones: local V4L2 and PipeWire devices.
- Android camera: the phone over USB (webcam mode) or [adb](https://developer.android.com/tools/adb), with the [scrcpy](https://github.com/Genymobile/scrcpy) server over Wi-Fi.
- OBS state and control: local [obs-websocket](https://github.com/obsproject/obs-websocket).
- scrcpy server file: downloaded from its GitHub release on first use.

## Works with

- Works with a phone over `adb` if present; without it, the camera app uses webcams.
- Works with OBS Studio and obs-websocket if present; without it, the camera app is unaffected.
- Works with Tailscale if present, to serve the pages over HTTPS; without it, they stay on `127.0.0.1`.
- Works with a dashboard that frames the pages (`frames`); without one, the pages stand alone.

## Tests

```sh
python3 -m unittest discover -s tests    # OBS, the phone and adb are simulated
python3 app/tests/test_pixel.py          # who stops the phone stream, simulated
```

`tests/test_clip_frames.py` needs PyGObject, GStreamer and ffmpeg and is skipped without them.

The other scripts in `app/tests/` use a real PipeWire session with virtual devices and are run by hand: `test_engine.py`, `web.py OUTDIR`, `sync.py`, `endurance.py`.

## Design choices

- **The loop engine is in C** (`app/engine.c`), one PipeWire filter that reads the microphones and plays the loops on the same clock. A layer is placed using the measured round trip delay, so layers stay on the grid with any headphones. The audio callback works in preallocated buffers; a separate thread writes the take to disk. Python loads it with ctypes and builds it on first run.
- **Sound and picture are recorded apart** and joined at the end from their timestamps on the same system clock. Each camera has its own GStreamer pipeline, so a camera that stops does not stop the other one or the recording.
- **The page captures nothing.** The computer owns the devices; the browser receives a preview and sends commands over a WebSocket that checks the `Origin` header.
- **Bluetooth microphones are not listed**, because opening one turns Bluetooth headphones into a mono headset.
- **OBS is driven from outside** through obs-websocket, so a problem in the service does not freeze OBS. A Lua script calling the frontend from a timer did.
- **The one Lua script** forces a single FFmpeg decoder thread and no frame queue on the Wi-Fi source: otherwise each network hiccup added delay that was not recovered.

## Known limits

- Linux only. Written for one user per machine; neither page has a login. Keep them on `127.0.0.1` or on a private network you trust.
- The Lua script sets the FFmpeg thread count for the whole OBS process, for decoders opened after it.
- `pixel-cam` downloads the scrcpy server from its GitHub release on first use and does not verify a checksum.
- Wireless adb gives full control of the phone to whoever can reach it; the optional relay listens on one address that you choose.
- Freeing or resizing a loop buffer waits 60 ms for the audio thread instead of using a handshake.

## License

MIT, see `LICENSE`. The Inter font in `app/web/fonts` and `obs/fonts` is under the SIL Open Font License (`OFL.txt` next to it). scrcpy (Apache 2.0) is downloaded at run time and not included.
