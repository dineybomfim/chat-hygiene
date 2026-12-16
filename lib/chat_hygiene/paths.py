import os
import sys
from pathlib import Path

HOME = Path.home()
SHARE = HOME / ".local" / "share" / "chat-hygiene"
CONFIG_DIR = HOME / ".config" / "chat-hygiene"
CONFIG_PATH = CONFIG_DIR / "config.toml"
STATE_PATH = CONFIG_DIR / "state.json"
CURSOR_HOME = HOME / ".cursor"
CURSOR_PROJECTS = CURSOR_HOME / "projects"
CLAUDE_PROJECTS = HOME / ".claude" / "projects"
CODEX_SESSIONS = HOME / ".codex" / "sessions"
INDEX_DIR = SHARE / "index"
RUNS_DIR = SHARE / "runs"
TRASH_DIR = SHARE / "trash"
LOCKS_DIR = SHARE / "locks"
HELP_PATH = Path(__file__).resolve().parents[2] / "HELP.md"


def expand(path_str):
    return Path(os.path.expanduser(str(path_str))).resolve()


def cursor_app_dir():
    override = os.environ.get("CHAT_HYGIENE_CURSOR_DIR")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return HOME / "Library" / "Application Support" / "Cursor"
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", HOME / "AppData" / "Roaming")) / "Cursor"
    return Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config")) / "Cursor"


def global_db_path():
    return cursor_app_dir() / "User" / "globalStorage" / "state.vscdb"


def workspace_storage_dir():
    return cursor_app_dir() / "User" / "workspaceStorage"


def index_path():
    return INDEX_DIR / "cursor-global.sqlite"


def ensure_dirs():
    for folder in (SHARE, INDEX_DIR, RUNS_DIR, TRASH_DIR, LOCKS_DIR):
        folder.mkdir(parents=True, exist_ok=True)
