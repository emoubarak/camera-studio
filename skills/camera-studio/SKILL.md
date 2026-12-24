---
name: camera-studio
description: Record video and sound from webcams or an Android phone on Linux, run the loop station, or keep a phone camera connected in OBS. Use for installing, diagnosing or driving camera-studio from the command line.
---

# camera-studio

- Is it set up: `camera-studio doctor --json`, then `camera-studio status --json`. Neither touches a device.
- Install: `camera-studio install` (writes config and units), `camera-studio install --enable` (starts them).
- Settings: `camera-studio config` (effective), `camera-studio config --path`.
- Camera app without a service: `camera-studio serve`, page on http://127.0.0.1:8728/.
- OBS half: `camera-studio obs state` | `vertical` | `horizontal` | `off` | `measure`.
- Phone path: `camera-studio cam doctor` (this one does talk to the phone: ask first).

Never start a recording, or open a camera or microphone, without the user asking for it.
