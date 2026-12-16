import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from . import paths
from .common import parse_age

LABEL = "com.chat-hygiene.purge"
UNIT = "chat-hygiene-purge"
INTERVALS = {"hourly": 3600, "daily": 86400, "weekly": 604800}


def interval_seconds(spec):
    spec = str(spec).strip().lower()
    if spec in INTERVALS:
        return INTERVALS[spec]
    match = re.fullmatch(r"(\d+)\s*([mhdw])", spec)
    if not match:
        raise SystemExit(f"invalid --every {spec!r}; use hourly, daily, weekly, or e.g. 6h, 2d")
    value = int(match.group(1)) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[match.group(2)]
    if value < 900:
        raise SystemExit("--every must be at least 15m")
    return value


def command(age):
    parse_age(age)
    executable = Path(sys.executable).resolve()
    script = paths.SHARE / "bin" / "chat-hygiene"
    if not script.is_file():
        script = Path(__file__).resolve().parent.parent.parent / "bin" / "chat-hygiene"
    return [str(executable), str(script), "purge", "--older-than", age, "--wait", "--quiet"]


def log_path():
    return paths.SHARE / "runs" / "schedule.log"


def mac_plist_path():
    return paths.HOME / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def mac_plist(argv, seconds):
    args = "".join(f"\n      <string>{escape(a)}</string>" for a in argv)
    log = escape(str(log_path()))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
  <dict>
    <key>Label</key>
    <string>{LABEL}</string>
    <key>ProgramArguments</key>
    <array>{args}
    </array>
    <key>StartInterval</key>
    <integer>{seconds}</integer>
    <key>RunAtLoad</key>
    <false/>
    <key>ProcessType</key>
    <string>Background</string>
    <key>LowPriorityIO</key>
    <true/>
    <key>Nice</key>
    <integer>10</integer>
    <key>StandardOutPath</key>
    <string>{log}</string>
    <key>StandardErrorPath</key>
    <string>{log}</string>
  </dict>
</plist>
"""


def systemd_dir():
    return Path(os.environ.get("XDG_CONFIG_HOME", paths.HOME / ".config")) / "systemd" / "user"


def systemd_units(argv, seconds):
    exec_line = " ".join(shell_quote(a) for a in argv)
    service = f"""[Unit]
Description=chat-hygiene scheduled purge

[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
ExecStart={exec_line}
"""
    timer = f"""[Unit]
Description=Run chat-hygiene purge every {seconds} seconds

[Timer]
OnBootSec=15min
OnUnitActiveSec={seconds}s
Persistent=true

[Install]
WantedBy=timers.target
"""
    return service, timer


def shell_quote(text):
    if re.fullmatch(r"[A-Za-z0-9_./:=@+-]+", text):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def run_quiet(argv):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return result.returncode, (result.stdout + result.stderr).strip()


def install(age, every):
    seconds = interval_seconds(every)
    argv = command(age)
    log_path().parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        plist = mac_plist_path()
        plist.parent.mkdir(parents=True, exist_ok=True)
        domain = f"gui/{os.getuid()}"
        run_quiet(["launchctl", "bootout", f"{domain}/{LABEL}"])
        plist.write_text(mac_plist(argv, seconds), encoding="utf-8")
        code, out = run_quiet(["launchctl", "bootstrap", domain, str(plist)])
        if code != 0:
            code, out = run_quiet(["launchctl", "load", "-w", str(plist)])
        return {"ok": code == 0, "where": str(plist), "detail": out, "seconds": seconds, "argv": argv}
    if shutil.which("systemctl"):
        folder = systemd_dir()
        folder.mkdir(parents=True, exist_ok=True)
        service, timer = systemd_units(argv, seconds)
        (folder / f"{UNIT}.service").write_text(service, encoding="utf-8")
        (folder / f"{UNIT}.timer").write_text(timer, encoding="utf-8")
        run_quiet(["systemctl", "--user", "daemon-reload"])
        code, out = run_quiet(["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"])
        return {"ok": code == 0, "where": str(folder / f"{UNIT}.timer"), "detail": out, "seconds": seconds, "argv": argv}
    return {"ok": False, "where": "", "detail": "no launchd or systemd user session found", "seconds": seconds, "argv": argv}


def remove():
    if sys.platform == "darwin":
        plist = mac_plist_path()
        run_quiet(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"])
        existed = plist.exists()
        if existed:
            plist.unlink()
        return {"ok": True, "removed": existed, "where": str(plist)}
    folder = systemd_dir()
    existed = False
    if shutil.which("systemctl"):
        run_quiet(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"])
    for name in (f"{UNIT}.service", f"{UNIT}.timer"):
        item = folder / name
        if item.exists():
            existed = True
            item.unlink()
    if shutil.which("systemctl"):
        run_quiet(["systemctl", "--user", "daemon-reload"])
    return {"ok": True, "removed": existed, "where": str(folder)}


def status():
    if sys.platform == "darwin":
        plist = mac_plist_path()
        code, out = run_quiet(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"])
        return {
            "installed": plist.exists(),
            "loaded": code == 0,
            "where": str(plist),
            "detail": plist.read_text(encoding="utf-8") if plist.exists() else "",
        }
    timer = systemd_dir() / f"{UNIT}.timer"
    loaded = False
    detail = ""
    if shutil.which("systemctl"):
        code, detail = run_quiet(["systemctl", "--user", "list-timers", f"{UNIT}.timer", "--no-pager"])
        loaded = code == 0 and UNIT in detail
    return {"installed": timer.exists(), "loaded": loaded, "where": str(timer), "detail": detail}
