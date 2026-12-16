import os
import shutil
import stat
from pathlib import Path

from . import paths
from .chats import cursor_project_dir_for

APP_CACHE_FOLDERS = ("Cache", "CachedData", "Code Cache", "GPUCache")


def purge_projects(path):
    if path:
        project = cursor_project_dir_for(paths.expand(path))
        return [project] if project and project.is_dir() else []
    if not paths.CURSOR_PROJECTS.is_dir():
        return []
    return [
        child
        for child in sorted(paths.CURSOR_PROJECTS.iterdir())
        if child.is_dir() and not child.is_symlink()
    ]


def tree_stats(path):
    try:
        top = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(top.st_mode):
        return None
    if not stat.S_ISDIR(top.st_mode):
        return top.st_size, 1, top.st_mtime
    total = 0
    files = 0
    newest = 0.0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                info = (Path(root) / name).lstat()
            except OSError:
                continue
            total += info.st_size
            files += 1
            newest = max(newest, info.st_mtime)
    if not files:
        newest = top.st_mtime
    return total, files, newest


def whole_units(scope, root, cutoff):
    units = []
    if not root.is_dir() or root.is_symlink():
        return units
    for child in sorted(root.iterdir()):
        stats = tree_stats(child)
        if stats and stats[2] < cutoff:
            units.append(
                {"scope": scope, "path": child, "bytes": stats[0], "files": stats[1], "root": None}
            )
    return units


def file_units(scope, root, cutoff, prune):
    units = []
    if not root.is_dir() or root.is_symlink():
        return units
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            fp = Path(dirpath) / name
            try:
                info = fp.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                units.append(
                    {
                        "scope": scope,
                        "path": fp,
                        "bytes": info.st_size,
                        "files": 1,
                        "root": root if prune else None,
                    }
                )
    return units


def scope_transcripts(cutoff, projects, everything):
    units = []
    for project in projects:
        for unit in whole_units("transcripts", project / "agent-transcripts", cutoff):
            unit["chat_key"] = f"cursor:{unit['path'].name}"
            units.append(unit)
    if everything:
        for unit in file_units("transcripts", paths.CLAUDE_PROJECTS, cutoff, False):
            if unit["path"].suffix == ".jsonl":
                unit["chat_key"] = f"claude:{unit['path'].stem}"
                units.append(unit)
        for unit in file_units("transcripts", paths.CODEX_SESSIONS, cutoff, False):
            if unit["path"].suffix in (".jsonl", ".json"):
                unit["chat_key"] = f"codex:{unit['path'].stem}"
                units.append(unit)
    return units


def scope_assets(cutoff, projects, everything):
    units = []
    for project in projects:
        for folder in ("assets", "uploads", "attachments"):
            units.extend(file_units("assets", project / folder, cutoff, True))
    return units


def scope_tools(cutoff, projects, everything):
    units = []
    for project in projects:
        for folder in ("agent-tools", "canvases"):
            units.extend(file_units("tools", project / folder, cutoff, True))
    return units


def scope_logs(cutoff, projects, everything):
    return file_units("logs", paths.CURSOR_HOME / "browser-logs", cutoff, True)


def scope_appcache(cutoff, projects, everything):
    units = []
    for folder in APP_CACHE_FOLDERS:
        units.extend(file_units("appcache", paths.cursor_app_dir() / folder, cutoff, False))
    return units


def scope_workspace(cutoff, projects, everything):
    return whole_units("workspace", paths.workspace_storage_dir(), cutoff)


def scope_history(cutoff, projects, everything):
    return whole_units("history", paths.cursor_app_dir() / "User" / "History", cutoff)


FILE_SCOPES = {
    "transcripts": scope_transcripts,
    "assets": scope_assets,
    "tools": scope_tools,
    "logs": scope_logs,
    "appcache": scope_appcache,
    "workspace": scope_workspace,
    "history": scope_history,
}

LEDGER_NAMES = {
    "transcripts": "transcripts",
    "assets": "assets",
    "tools": "tools",
    "logs": "logs",
    "appcache": "app cache",
    "workspace": "workspace storage",
    "history": "history",
}


def delete_unit(unit):
    path = unit["path"]
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError:
        return False
    return True


def prune_empty_dirs(root):
    for dirpath, _dirs, _names in os.walk(root, topdown=False):
        if Path(dirpath) == root:
            continue
        try:
            os.rmdir(dirpath)
        except OSError:
            pass


def delete_units(units):
    freed = 0
    removed = 0
    failed = 0
    purged_keys = []
    roots = []
    by_scope = {}
    for unit in units:
        if delete_unit(unit):
            removed += 1
            freed += unit["bytes"]
            by_scope[unit["scope"]] = by_scope.get(unit["scope"], 0) + unit["bytes"]
            if unit.get("chat_key"):
                purged_keys.append(unit["chat_key"])
            if unit["root"] is not None and unit["root"] not in roots:
                roots.append(unit["root"])
        else:
            failed += 1
    for root in roots:
        prune_empty_dirs(root)
    return {
        "freed": freed,
        "removed": removed,
        "failed": failed,
        "purged_keys": purged_keys,
        "by_scope": by_scope,
    }
