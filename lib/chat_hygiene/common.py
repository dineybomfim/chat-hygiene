import json
import os
import re
import tempfile
from pathlib import Path

from . import paths

SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|secret|token|password|authorization|bearer)\s*[:=]\s*\S+"
)
AGE_UNITS = {"h": 3600, "d": 86400, "w": 604800}

CONFIG_DEFAULTS = {
    "folder_threshold_bytes": 2097152,
    "jsonl_threshold_bytes": 1048576,
    "backup_root": str(paths.HOME / "Documents" / "chat-archives"),
    "summary_root": str(paths.SHARE / "summaries"),
    "top_n": 10,
    "extract_head_turns": 8,
    "extract_tail_turns": 12,
    "db_trash_days": 7,
    "db_batch_rows": 2000,
    "blob_grace_minutes": 10,
    "compact_wait_hours": 12,
    "schedule_age": "30d",
    "schedule_interval": "daily",
}


def load_config():
    cfg = dict(CONFIG_DEFAULTS)
    if not paths.CONFIG_PATH.is_file():
        return cfg
    for line in paths.CONFIG_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        key = key.strip()
        raw = raw.strip().strip('"').strip("'")
        if key not in CONFIG_DEFAULTS:
            continue
        if isinstance(CONFIG_DEFAULTS[key], int):
            try:
                cfg[key] = int(raw)
            except ValueError:
                continue
        else:
            cfg[key] = raw
    return cfg


def set_config_value(key, value):
    paths.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    rendered = str(value) if isinstance(value, int) else f'"{value}"'
    lines = []
    if paths.CONFIG_PATH.is_file():
        lines = paths.CONFIG_PATH.read_text(encoding="utf-8").splitlines()
    replaced = False
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == key:
            lines[i] = f"{key} = {rendered}"
            replaced = True
    if not replaced:
        lines.append(f"{key} = {rendered}")
    paths.CONFIG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_state():
    if not paths.STATE_PATH.is_file():
        return {"dismissed": {}}
    try:
        data = json.loads(paths.STATE_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        data = {"dismissed": {}}
    if "dismissed" not in data or not isinstance(data["dismissed"], dict):
        data["dismissed"] = {}
    return data


def save_state(state):
    paths.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    paths.STATE_PATH.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def atomic_write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True, default=str)
        fh.write("\n")
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def human_bytes(n):
    negative = n < 0
    n = abs(float(n))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024.0 or unit == "TB":
            text = f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            return "-" + text if negative else text
        n /= 1024.0
    return f"{n:.1f} TB"


def human_duration(seconds):
    if seconds is None:
        return "?"
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


def approx_tokens(nbytes):
    return int(nbytes) // 4


def dir_size(path):
    total = 0
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    for root, _dirs, files in os.walk(path):
        for name in files:
            fp = Path(root) / name
            try:
                total += fp.stat().st_size
            except OSError:
                pass
    return total


def short_ref(chat_id, n=8):
    chat_id = str(chat_id)
    if len(chat_id) <= n:
        return chat_id
    return chat_id[:n] + "…"


def md_cell(text):
    return str(text).replace("|", "/").replace("\n", " ").strip()


def redact(text):
    return SECRET_RE.sub(r"\1=[redacted]", text)


def parse_age(spec):
    match = re.fullmatch(r"(\d+)\s*([hdw]?)", str(spec).strip().lower())
    if not match:
        raise SystemExit(f"invalid --older-than {spec!r}; use e.g. 14d, 2w or 48h")
    return int(match.group(1)) * AGE_UNITS[match.group(2) or "d"]


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True
