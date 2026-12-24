"""Startup settings of the Camera app, from config.toml of camera-studio. A variable already set (the unit's
camera.env, the shell) wins over the file."""
import os
import tomllib

KEYS = {"port": "CAMERA_PORT", "origins": "CAMERA_ORIGINS", "frames": "CAMERA_FRAMES", "labels": "CAMERA_LABELS",
        "mic_gain": "CAMERA_MIC_GAIN"}


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    home = os.environ.get("CAMERA_STUDIO_HOME") or os.path.join(base, "camera-studio")
    return os.environ.get("CAMERA_STUDIO_CONFIG") or os.path.join(os.path.expanduser(home), "config.toml")


def apply(environ=os.environ):
    try:
        with open(config_path(), "rb") as f:
            cfg = tomllib.load(f)
    except FileNotFoundError:
        return
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise SystemExit(f"camera-studio: cannot read {config_path()}: {error}") from error
    for key, variable in KEYS.items():
        if key in cfg and not environ.get(variable):
            environ[variable] = str(cfg[key])
