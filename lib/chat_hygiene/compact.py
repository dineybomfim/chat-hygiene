import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from . import cursordb, paths
from .common import atomic_write_json, read_json

BACKUP_SUFFIX = ".chat-hygiene.bak"
STAGING_SUFFIX = ".chat-hygiene.new"
VACUUM_CHUNK_BYTES = 100 * 1024 * 1024
FREE_FACTOR = 1.1
DEFAULT_READ_RATE = 150 * 1024 * 1024


def pending_path():
    return paths.SHARE / "compact-pending.json"


def holders(db, exclude_self=False):
    targets = [str(p) for p in cursordb.db_files(db) if p.exists()]
    pids = set()
    if not targets:
        return pids
    if shutil.which("lsof"):
        try:
            out = subprocess.run(
                ["lsof", "-t", "--"] + targets, capture_output=True, text=True, timeout=60
            ).stdout
            pids = {int(p) for p in out.split() if p.strip().isdigit()}
        except (OSError, subprocess.SubprocessError):
            pids = proc_holders(targets)
    else:
        pids = proc_holders(targets)
    if exclude_self:
        pids.discard(os.getpid())
    return pids


def proc_holders(targets):
    pids = set()
    proc = Path("/proc")
    if not proc.is_dir():
        return pids
    wanted = {os.path.realpath(t) for t in targets}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        fd_dir = entry / "fd"
        try:
            for fd in fd_dir.iterdir():
                try:
                    if os.path.realpath(os.readlink(fd)) in wanted:
                        pids.add(int(entry.name))
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return pids


def estimate(db, read_rate=None):
    info = cursordb.db_info(db)
    if not info.get("exists"):
        return None
    rate = read_rate or DEFAULT_READ_RATE
    live = info["live_bytes"]
    return {
        "size": info["size"] + info["wal"],
        "live_bytes": live,
        "reclaim": max(0, info["size"] - live),
        "seconds": live / rate if rate else None,
        "auto_vacuum": info["auto_vacuum"],
        "free_inside": info["free_inside"],
    }


def incremental_vacuum(db, progress=None):
    info = cursordb.db_info(db)
    if info.get("auto_vacuum") != 2:
        return None
    before = info["size"]
    pages = max(1, VACUUM_CHUNK_BYTES // info["page_size"])
    conn = cursordb.connect_rw(db)
    released = 0
    try:
        while True:
            free = conn.execute("PRAGMA freelist_count").fetchone()[0]
            if free <= 0:
                break
            conn.execute(f"PRAGMA incremental_vacuum({min(pages, free)})").fetchall()
            released += min(pages, free)
            if progress:
                progress("compact", released, released + free, "pages")
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    finally:
        conn.close()
    after = cursordb.file_size(db)
    return {"before": before, "after": after, "freed": max(0, before - after)}


def mark_pending(db, read_rate=None):
    est = estimate(db, read_rate) or {}
    data = read_json(pending_path(), {}) or {}
    data.update({"db": str(db), "state": "pending", "since": data.get("since") or time.time(), "estimate": est})
    atomic_write_json(pending_path(), data)
    return data


def clear_pending():
    if pending_path().exists():
        pending_path().unlink()


def pending_state():
    return read_json(pending_path(), None)


def table_counts(conn, schema="main"):
    counts = {}
    for (name,) in conn.execute(
        f"SELECT name FROM {schema}.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall():
        counts[name] = conn.execute(f'SELECT count(*) FROM {schema}."{name}"').fetchone()[0]
    return counts


def file_signature(db):
    sig = []
    for p in cursordb.db_files(db)[:2]:
        try:
            st = Path(p).stat()
            sig.append((st.st_size, st.st_mtime_ns))
        except OSError:
            sig.append(None)
    return sig


class Postponed(Exception):
    pass


def convert(db, progress=None, read_rate=None):
    db = Path(db)
    info = cursordb.db_info(db)
    if not info.get("exists"):
        return {"state": "missing"}
    if info["auto_vacuum"] == 2:
        clear_pending()
        return {"state": "already", "result": incremental_vacuum(db, progress)}
    busy = holders(db)
    if busy:
        mark_pending(db, read_rate)
        return {"state": "postponed", "reason": f"file open by pid(s) {sorted(busy)}"}
    free = shutil.disk_usage(str(db.parent)).free
    if free < info["live_bytes"] * FREE_FACTOR:
        mark_pending(db, read_rate)
        return {"state": "postponed", "reason": f"needs {info['live_bytes'] * FREE_FACTOR:.0f} bytes free, has {free}"}
    staging = Path(str(db) + STAGING_SUFFIX)
    for leftover in (staging, Path(str(staging) + "-journal"), Path(str(staging) + "-wal")):
        if leftover.exists():
            leftover.unlink()
    signature = file_signature(db)
    before_size = info["size"] + info["wal"]
    started = time.time()
    last_check = [time.time()]

    def guard():
        if time.time() - last_check[0] < 5:
            return 0
        last_check[0] = time.time()
        if holders(db, exclude_self=True):
            return 1
        return 0

    out = sqlite3.connect(cursordb.sqlite_uri(staging, "rwc"), uri=True, isolation_level=None)
    try:
        out.execute(f"PRAGMA page_size={int(info['page_size'])}")
        out.execute("PRAGMA auto_vacuum=INCREMENTAL")
        out.execute("PRAGMA journal_mode=OFF")
        out.execute("PRAGMA synchronous=OFF")
        out.execute("ATTACH DATABASE ? AS old", (cursordb.sqlite_uri(db, "ro"),))
        schema = out.execute(
            "SELECT type, name, sql FROM old.sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END"
        ).fetchall()
        out.set_progress_handler(guard, 200000)
        out.execute("BEGIN")
        tables = [(name, sql) for kind, name, sql in schema if kind == "table"]
        for i, (name, sql) in enumerate(tables, 1):
            out.execute(sql)
            columns = [r[1] for r in out.execute(f'PRAGMA old.table_info("{name}")').fetchall()]
            names = ",".join(f'"{c}"' for c in columns)
            if "WITHOUT ROWID" in sql.upper():
                out.execute(f'INSERT INTO main."{name}" ({names}) SELECT {names} FROM old."{name}"')
            else:
                out.execute(f'INSERT INTO main."{name}" (rowid, {names}) SELECT rowid, {names} FROM old."{name}"')
            if progress:
                progress("compact", i, len(tables), "tables", f"copied {name}")
        for kind, name, sql in schema:
            if kind != "table":
                out.execute(sql)
        version = out.execute("PRAGMA old.user_version").fetchone()[0]
        out.execute(f"PRAGMA main.user_version={int(version)}")
        out.execute("COMMIT")
        out.set_progress_handler(None, 0)
        source_counts = table_counts(out, "old")
        out.execute("DETACH DATABASE old")
        new_counts = table_counts(out)
        check = out.execute("PRAGMA quick_check").fetchone()[0]
        out.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError as exc:
        out.close()
        discard(staging)
        if "interrupted" in str(exc).lower():
            mark_pending(db, read_rate)
            return {"state": "postponed", "reason": "Cursor opened the database during the rebuild; nothing changed"}
        raise
    out.close()
    if check != "ok" or source_counts != new_counts:
        discard(staging)
        mark_pending(db, read_rate)
        return {"state": "failed", "reason": f"verification failed (quick_check={check})"}
    if holders(db) or file_signature(db) != signature:
        discard(staging)
        mark_pending(db, read_rate)
        return {"state": "postponed", "reason": "the database changed or was opened during the rebuild; nothing changed"}
    backup = Path(str(db) + BACKUP_SUFFIX)
    for suffix in ("", "-wal", "-shm"):
        old = Path(str(backup) + suffix)
        if old.exists():
            old.unlink()
    os.replace(db, backup)
    for suffix in ("-wal", "-shm"):
        side = Path(str(db) + suffix)
        if side.exists():
            os.replace(side, Path(str(backup) + suffix))
    os.replace(staging, db)
    after_size = cursordb.file_size(db)
    atomic_write_json(
        pending_path(),
        {
            "db": str(db),
            "state": "swapped",
            "swapped_at": time.time(),
            "counts": new_counts,
            "before": before_size,
            "after": after_size,
            "backup": str(backup),
        },
    )
    return {
        "state": "done",
        "before": before_size,
        "after": after_size,
        "freed": max(0, before_size - after_size),
        "seconds": time.time() - started,
        "backup": str(backup),
    }


def discard(staging):
    for suffix in ("", "-journal", "-wal", "-shm"):
        p = Path(str(staging) + suffix)
        if p.exists():
            p.unlink()


def backup_usage(db):
    backup = Path(str(db) + BACKUP_SUFFIX)
    return sum(cursordb.file_size(str(backup) + s) for s in ("", "-wal", "-shm"))


def verify_swap(db):
    state = pending_state()
    if not state or state.get("state") != "swapped":
        return None
    backup = Path(state.get("backup") or str(db) + BACKUP_SUFFIX)
    try:
        conn = cursordb.connect_ro(db)
        try:
            auto = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
            counts = table_counts(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"state": "unhealthy", "reason": str(exc), "backup": str(backup)}
    expected = state.get("counts") or {}
    healthy = auto == 2 and all(name in counts for name in expected)
    if not healthy:
        return {"state": "unhealthy", "reason": "new file failed verification", "backup": str(backup)}
    freed = 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(backup) + suffix)
        if p.exists():
            freed += cursordb.file_size(p)
            p.unlink()
    clear_pending()
    return {"state": "verified", "freed": freed}
