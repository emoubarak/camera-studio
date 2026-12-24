"""Common verbs (install, uninstall, doctor, config, status), config and units of the convention.

Copied from saddlery template/mytool and adapted; this copy belongs to this tool. Standard library only.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field


@dataclass
class Tool:
    name: str
    command: str                                      # absolute path of the executable
    template: str                                     # config.toml written by install, everything commented
    defaults: dict = field(default_factory=dict)
    units: dict = field(default_factory=dict)         # file name -> text without the stamp
    enable: tuple = ()                                # unit names that `install --enable` enables
    checks: object = None                             # function(config) -> [(status, name, detail)]
    prepare: object = None                            # function(config), run by install before the units
    cleanup: object = None                            # function(), run by uninstall
    shown: object = None                              # function(config) -> what `config` prints

    def variable(self, suffix):
        return self.name.upper().replace("-", "_") + suffix

    def config_path(self):
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        home = os.environ.get(self.variable("_HOME")) or os.path.join(base, self.name)
        return os.environ.get(self.variable("_CONFIG")) or os.path.join(os.path.expanduser(home), "config.toml")

    def load_config(self):
        cfg = dict(self.defaults)
        path = self.config_path()
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    user = tomllib.load(f)
            except (tomllib.TOMLDecodeError, OSError) as error:
                raise SystemExit(f"{self.name}: cannot read {path}: {error}") from error
            unknown = set(user) - set(cfg)
            if unknown:
                raise SystemExit(f"{self.name}: unknown keys in {path}: {', '.join(sorted(unknown))}")
            cfg.update(user)
        return cfg

    # units ----------------------------------------------------------------------------------------------------------

    def mark(self):
        return "# written by `" + self.name + " install`, sha256="

    def stamped(self):
        keep = "".join(f'Environment="{v}={os.path.abspath(os.environ[v])}"\n'
                       for v in (self.variable("_HOME"), self.variable("_CONFIG")) if os.environ.get(v))
        out = {}
        for name, text in self.units.items():
            if keep and name.endswith(".service"):
                text = text.replace("[Service]\n", "[Service]\n" + keep, 1)
            out[name] = self.mark() + hashlib.sha256(text.encode()).hexdigest() + "\n" + text
        return out

    def untouched(self, path):
        if os.path.islink(path) or not os.path.isfile(path):
            return False
        with open(path, encoding="utf-8") as f:
            first, rest = f.readline(), f.read()
        return first.startswith(self.mark()) and first.strip()[len(self.mark()):] == hashlib.sha256(
            rest.encode()).hexdigest()


def unit_folder():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "systemd", "user")


def systemctl(*arguments):
    """`systemctl --user`, or None without a systemctl or a user manager."""
    if not shutil.which("systemctl"):
        return None
    done = subprocess.run(["systemctl", "--user", *arguments], capture_output=True, text=True)
    return None if "Failed to connect to" in done.stderr else done


def install(tool, enable):
    path = tool.config_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8") as f:
            f.write(tool.template)
        print(f"config written: {path}")
    except FileExistsError:
        print(f"config kept: {path}")
    if tool.prepare:
        tool.prepare(tool.load_config())
    for name, text in tool.stamped().items():
        target = os.path.join(unit_folder(), name)
        if os.path.lexists(target) and not tool.untouched(target):
            print(f"unit kept (edited or not written by {tool.name}): {target}")
            continue
        os.makedirs(unit_folder(), exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"unit written: {target}")
    if not tool.units:
        return 0
    if systemctl("daemon-reload") is None:
        print("No systemd user manager here: nothing was scheduled.")
        return 1 if enable else 0
    if not enable:
        print(f"Not enabled. To start it: {tool.name} install --enable")
        return 0
    done = systemctl("enable", "--now", *tool.enable)
    if done is None or done.returncode != 0:
        print(f"enable failed: {done.stderr.strip() if done else 'no answer'}", file=sys.stderr)
        return 1
    return 0


def uninstall(tool, purge):
    folder = unit_folder()
    ours = [n for n in tool.units if tool.untouched(os.path.join(folder, n))]
    enabled = [n for n in tool.enable if n in ours]
    if enabled:
        systemctl("disable", "--now", *enabled)
    for name in ours:
        os.unlink(os.path.join(folder, name))
        print(f"unit removed: {name}")
    if ours:
        systemctl("daemon-reload")
    if tool.cleanup:
        tool.cleanup()
    path = tool.config_path()
    if purge and os.path.exists(path):
        os.unlink(path)
        print(f"config removed: {path}")
    elif os.path.exists(path):
        print(f"config kept: {path} (--purge removes it)")
    return 0


def doctor(tool, as_json):
    version = sys.version_info
    results = [("ok" if version >= (3, 11) else "failure", "python", f"{version.major}.{version.minor}")]
    cfg = None
    try:
        cfg = tool.load_config()
        results.append(("ok", "config", tool.config_path() if os.path.exists(tool.config_path())
                        else "defaults (no file)"))
    except SystemExit as error:
        results.append(("failure", "config", str(error)))
    if tool.checks and cfg is not None:
        try:
            results += tool.checks(cfg)
        except Exception as error:  # a crashing check is a failure, never a traceback
            results.append(("failure", "checks", f"{type(error).__name__}: {error}"))
    if as_json:
        print(json.dumps([{"status": s, "name": n, "detail": d} for s, n, d in results]))
    else:
        for status, name, detail in results:
            print(f"[{status}] {name}: {detail}")
    return 1 if any(s == "failure" for s, _, _ in results) else 0


def status(tool, as_json):
    rows = []
    for unit in tool.enable:
        active, enabled = systemctl("is-active", unit), systemctl("is-enabled", unit)
        rows.append({"unit": unit, "enabled": enabled.stdout.strip() if enabled else "unknown",
                     "active": active.stdout.strip() if active else "unknown"})
    data = {"tool": tool.name, "config": tool.config_path(), "units": rows}
    if as_json:
        print(json.dumps(data))
    else:
        print(f"config: {data['config']}")
        for row in rows:
            print(f"{row['unit']}: {row['enabled']}, {row['active']}")
    return 0


def add_common_verbs(sub):
    p = sub.add_parser("install", help="write the config (never over yours) and the systemd user units")
    p.add_argument("--enable", action="store_true", help="also enable and start the units")
    p = sub.add_parser("uninstall", help="disable and remove the units written by install")
    p.add_argument("--purge", action="store_true", help="also delete the config file")
    p = sub.add_parser("doctor", help="check the installation; exit 1 only on a failure")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("config", help="show the effective configuration")
    p.add_argument("--path", action="store_true", help="print the file's path only")
    p = sub.add_parser("status", help="config file and units")
    p.add_argument("--json", action="store_true")


def run_common_verb(tool, a):
    """Exit status of a common verb, or None when the verb is the tool's own."""
    try:
        if a.command == "install":
            return install(tool, a.enable)
        if a.command == "uninstall":
            return uninstall(tool, a.purge)
        if a.command == "doctor":
            return doctor(tool, a.json)
        if a.command == "status":
            return status(tool, a.json)
        if a.command == "config":
            if a.path:
                print(tool.config_path())
            else:
                cfg = tool.load_config()
                print(json.dumps(tool.shown(cfg) if tool.shown else cfg, indent=2))
            return 0
    except SystemExit as error:
        print(error, file=sys.stderr)
        return 2
    return None
