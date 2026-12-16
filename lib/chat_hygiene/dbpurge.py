import json
import os
import shutil
import sqlite3
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import cursordb, paths
from .cursordb import BLOB_PREFIX, as_text, connect_ro, connect_rw, extract_refs

SQL_LIST_LIMIT = 500
LOCK_BUDGET_SECONDS = 0.2
LOCK_PAUSE_SECONDS = 0.05
DISK_RESERVE_BYTES = 2 << 30
STAT_BYTES = {"chat_blobs": "chat_blob_bytes", "orphans": "orphan_bytes"}
KIND_NULL, KIND_TEXT, KIND_BLOB, KIND_OTHER = 0, 1, 2, 3
TRASH_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (tbl TEXT, key TEXT, kind INTEGER, data BLOB, raw_bytes INTEGER, UNIQUE (tbl, key));
CREATE TABLE IF NOT EXISTS headers (composerId TEXT PRIMARY KEY, cols TEXT, data BLOB);
CREATE TABLE IF NOT EXISTS info (k TEXT PRIMARY KEY, v TEXT);
"""


def kind_of(type_name):
    type_name = as_text(type_name)
    return {"null": KIND_NULL, "text": KIND_TEXT, "blob": KIND_BLOB}.get(type_name, KIND_OTHER)


def compress_all(pool, payloads):
    return list(pool.map(lambda data: zlib.compress(data, 6), payloads, chunksize=32))


class Quarantine:
    def __init__(self, path, db):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.pool = ThreadPoolExecutor(max(1, os.cpu_count() or 1))
        self.conn = sqlite3.connect(str(self.path), isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(TRASH_SCHEMA)
        self.conn.execute("INSERT OR REPLACE INTO info (k, v) VALUES ('db', ?)", (str(db),))
        self.conn.execute("INSERT OR IGNORE INTO info (k, v) VALUES ('created', ?)", (str(time.time()),))

    def add_kv(self, rows, table="cursorDiskKV"):
        raw = [cursordb.as_bytes(value) if value is not None else b"" for _key, _type, value in rows]
        packed = compress_all(self.pool, raw)
        payload = [
            (table, as_text(key), kind_of(type_name), packed[i], len(raw[i]))
            for i, (key, type_name, _value) in enumerate(rows)
        ]
        self.conn.execute("BEGIN")
        self.conn.executemany("INSERT OR IGNORE INTO kv VALUES (?,?,?,?,?)", payload)
        self.conn.execute("COMMIT")

    def add_headers(self, columns, rows):
        self.conn.execute("BEGIN")
        for row in rows:
            record = [cursordb.as_text(v) if isinstance(v, bytes) else v for v in row]
            self.conn.execute(
                "INSERT OR IGNORE INTO headers VALUES (?,?,?)",
                (record[0], json.dumps(columns), zlib.compress(json.dumps(record).encode(), 6)),
            )
        self.conn.execute("COMMIT")

    def size(self):
        total = 0
        for suffix in ("", "-wal", "-shm"):
            total += cursordb.file_size(str(self.path) + suffix)
        return total

    def close(self):
        self.pool.shutdown(wait=True)
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        self.conn.close()


def yield_lock(conn):
    try:
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    except sqlite3.Error:
        pass
    time.sleep(LOCK_PAUSE_SECONDS)


def restore_statements(trash, only_keys):
    for table, key, kind, data in trash.execute("SELECT tbl, key, kind, data FROM kv"):
        if only_keys is not None and key not in only_keys:
            continue
        value = zlib.decompress(data)
        if kind == KIND_NULL:
            yield f'INSERT OR IGNORE INTO "{table}" (key, value) VALUES (?, NULL)', (key,)
        elif kind == KIND_TEXT:
            yield f'INSERT OR IGNORE INTO "{table}" (key, value) VALUES (?, CAST(? AS TEXT))', (key, value)
        else:
            yield f'INSERT OR IGNORE INTO "{table}" (key, value) VALUES (?, ?)', (key, value)
    if only_keys is None:
        for _cid, cols, data in trash.execute("SELECT composerId, cols, data FROM headers"):
            columns = json.loads(cols)
            record = json.loads(zlib.decompress(data).decode())
            marks = ",".join("?" for _ in columns)
            names = ",".join(f'"{c}"' for c in columns)
            yield f"INSERT OR IGNORE INTO composerHeaders ({names}) VALUES ({marks})", record


def write_in_short_transactions(conn, statements):
    written = 0
    conn.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    try:
        for sql, params in statements:
            conn.execute(sql, params)
            written += 1
            if time.monotonic() - started > LOCK_BUDGET_SECONDS:
                conn.execute("COMMIT")
                yield_lock(conn)
                conn.execute("BEGIN IMMEDIATE")
                started = time.monotonic()
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    return written


def restore_trash(db, trash_file, only_keys=None):
    trash = sqlite3.connect(str(trash_file))
    rw = connect_rw(db)
    try:
        return write_in_short_transactions(rw, restore_statements(trash, only_keys))
    finally:
        rw.close()
        trash.close()


def expire_trash(days, now=None):
    now = time.time() if now is None else now
    removed = []
    if not paths.TRASH_DIR.is_dir():
        return removed
    for item in paths.TRASH_DIR.glob("*.sqlite"):
        try:
            age = now - item.stat().st_mtime
        except OSError:
            continue
        if days <= 0 or age > days * 86400:
            size = sum(cursordb.file_size(str(item) + s) for s in ("", "-wal", "-shm"))
            for suffix in ("", "-wal", "-shm"):
                target = Path(str(item) + suffix)
                if target.exists():
                    target.unlink()
            removed.append((item.name, size))
    return removed


def trash_usage():
    total = 0
    oldest = None
    if not paths.TRASH_DIR.is_dir():
        return 0, None
    for item in paths.TRASH_DIR.glob("*.sqlite*"):
        total += cursordb.file_size(item)
        if item.suffix == ".sqlite":
            mtime = item.stat().st_mtime
            oldest = mtime if oldest is None else min(oldest, mtime)
    return total, oldest


def protected_chats(index, cutoff_ms, storage_flags, workspace_filter=None, project_chat_ids=None):
    chats = {}
    for row in index.execute(
        "SELECT id, parent, root, workspace, updated, header, archived, subagent, name FROM chats"
    ):
        chats[row[0]] = {
            "id": row[0], "parent": row[1], "root": row[2] or row[0], "workspace": row[3],
            "updated": row[4], "header": row[5], "archived": row[6], "subagent": row[7], "name": row[8],
        }
    groups = {}
    for chat in chats.values():
        groups.setdefault(chat["root"], []).append(chat["id"])
    reasons = {}
    for root, members in groups.items():
        why = []
        for member in members:
            chat = chats[member]
            flags = storage_flags.get(member, set())
            if "pinned" in flags:
                why.append("pinned")
            if "open" in flags:
                why.append("open")
            if not chat["updated"]:
                why.append("no timestamp")
            elif chat["updated"] >= cutoff_ms:
                why.append("recent")
        if workspace_filter is not None:
            inside = any(
                chats[m]["workspace"] in workspace_filter or m in (project_chat_ids or set())
                for m in members
            )
            if not inside:
                why.append("other project")
        if why:
            reasons[root] = sorted(set(why))
    return chats, groups, reasons


def group_prefixes(index, members):
    rows = []
    for member in members:
        rows.extend(
            index.execute(
                "SELECT chat, prefix, family, rows, bytes FROM families WHERE chat = ?", (member,)
            ).fetchall()
        )
    return rows


def group_unique_blobs(index, root, settled):
    return index.execute(
        "SELECT b.hash, b.bytes FROM blob_owner o JOIN blobs b ON b.hash = o.hash "
        "WHERE o.owner = ? AND b.owners = 1 AND b.rowid_src <= ?",
        (root, settled),
    ).fetchall()


def build_plan(index, scopes, cutoff_ms, settled, storage_flags, workspace_filter=None, project_chat_ids=None):
    plan = {"groups": [], "orphans": [], "skipped": {}, "chat_row_bytes": 0, "chat_blob_bytes": 0, "orphan_bytes": 0}
    if "chats" in scopes:
        chats, groups, reasons = protected_chats(index, cutoff_ms, storage_flags, workspace_filter, project_chat_ids)
        for root, members in groups.items():
            if root in reasons:
                for reason in reasons[root]:
                    plan["skipped"][reason] = plan["skipped"].get(reason, 0) + 1
                continue
            prefixes = group_prefixes(index, members)
            blobs = group_unique_blobs(index, root, settled) if settled is not None else []
            row_bytes = sum(p[4] for p in prefixes)
            blob_bytes = sum(b[1] for b in blobs)
            plan["groups"].append(
                {
                    "root": root,
                    "members": members,
                    "name": chats[root]["name"],
                    "headers": [m for m in members if chats[m]["header"]],
                    "prefixes": [p[1] for p in prefixes],
                    "rows": sum(p[3] for p in prefixes),
                    "row_bytes": row_bytes,
                    "blobs": blobs,
                    "blob_bytes": blob_bytes,
                    "families": {p[2]: (p[3], p[4]) for p in prefixes},
                }
            )
            plan["chat_row_bytes"] += row_bytes
            plan["chat_blob_bytes"] += blob_bytes
    if "blobs" in scopes and settled is not None and workspace_filter is None:
        plan["orphans"] = index.execute(
            "SELECT hash, bytes FROM blobs WHERE owners = 0 AND rowid_src <= ?", (settled,)
        ).fetchall()
        plan["orphan_bytes"] = sum(b[1] for b in plan["orphans"])
    return plan


def chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


class LiveDeleter:
    def __init__(
        self, db, quarantine, watermark, settled, batch_rows=2000, progress=None, quarantine_orphans=True,
        blob_guard=None, disk_reserve=DISK_RESERVE_BYTES,
    ):
        self.db = db
        self.blob_guard = blob_guard or (lambda: None)
        self.disk_reserve = disk_reserve
        self.blobs_held = None
        self.stopped = None
        self.quarantine = quarantine
        self.watermark = watermark
        self.settled = settled
        self.scanned_upto = watermark
        self.batch_rows = max(50, int(batch_rows))
        self.progress = progress or (lambda *a, **k: None)
        self.quarantine_orphans = quarantine_orphans and quarantine is not None
        self.rw = connect_rw(db)
        self.rw.text_factory = bytes
        self.ro = connect_ro(db, binary=True)
        self.targets = set()
        self.protected_blobs = set()
        self.protected_chats = set()
        self.chat_ids = set()
        self.deleted_blobs = set()
        self.deleted_keys = []
        self.stats = {
            "chats": 0, "chat_rows": 0, "chat_row_bytes": 0, "chat_blobs": 0, "chat_blob_bytes": 0,
            "orphans": 0, "orphan_bytes": 0, "skipped_chats": 0, "skipped_blobs": 0, "headers": 0, "items": 0,
            "done_bytes": 0,
        }

    def close(self):
        for conn in (self.rw, self.ro):
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def rescan_new_rows(self):
        rows = self.rw.execute(
            "SELECT rowid, key, value FROM cursorDiskKV WHERE rowid > ? ORDER BY rowid", (self.scanned_upto,)
        ).fetchall()
        fresh_refs = set()
        for rowid, key, value in rows:
            self.scanned_upto = max(self.scanned_upto, rowid)
            text_key = as_text(key)
            parts = text_key.split(":", 4)
            for i in (1, 2):
                if i < len(parts) and parts[i] in self.chat_ids:
                    self.protected_chats.add(parts[i])
            if value and self.targets:
                fresh_refs |= extract_refs(value, self.targets)
        if fresh_refs:
            self.protect_blobs(fresh_refs)

    def protect_blobs(self, digests):
        stack = [d for d in digests if d not in self.protected_blobs]
        while stack:
            digest = stack.pop()
            if digest in self.protected_blobs:
                continue
            self.protected_blobs.add(digest)
            row = self.rw.execute(
                "SELECT value FROM cursorDiskKV WHERE key = ?", (BLOB_PREFIX + digest.hex(),)
            ).fetchone()
            if row and row[0]:
                stack.extend(d for d in extract_refs(row[0], self.targets) if d not in self.protected_blobs)

    def read_blob_rows(self, digests):
        rows = []
        keys = [BLOB_PREFIX + d.hex() for d in digests]
        for part in chunks(keys, SQL_LIST_LIMIT):
            marks = ",".join("?" for _ in part)
            rows.extend(
                self.ro.execute(
                    f"SELECT key, rowid, typeof(value), value FROM cursorDiskKV WHERE key IN ({marks})", part
                ).fetchall()
            )
        return rows

    def low_disk(self):
        free = shutil.disk_usage(str(Path(self.db).parent)).free
        if free < self.disk_reserve:
            self.stopped = f"free disk fell below {self.disk_reserve >> 30} GB"
        return self.stopped is not None

    def blobs_allowed(self):
        if self.blobs_held is None:
            self.blobs_held = self.blob_guard()
        return self.blobs_held is None and not self.low_disk()

    def delete_blobs(self, entries, label, quarantine):
        sizes = {d: s for d, s in entries}
        for batch in chunks(list(sizes), self.batch_rows):
            if not self.blobs_allowed():
                return
            self.stats["done_bytes"] += sum(sizes[d] for d in batch)
            batch = [d for d in batch if d not in self.protected_blobs]
            if not batch:
                self.progress(self.stats)
                continue
            if quarantine and self.quarantine is not None:
                rows = self.read_blob_rows(batch)
                self.quarantine.add_kv(
                    [(k, t, v) for k, rowid, t, v in rows if rowid <= self.settled]
                )
            self.rw.execute("BEGIN IMMEDIATE")
            try:
                self.rescan_new_rows()
                started = time.monotonic()
                removed = 0
                removed_bytes = 0
                for digest in batch:
                    if time.monotonic() - started > LOCK_BUDGET_SECONDS:
                        self.rw.execute("COMMIT")
                        yield_lock(self.rw)
                        self.rw.execute("BEGIN IMMEDIATE")
                        self.rescan_new_rows()
                        started = time.monotonic()
                    if digest in self.protected_blobs:
                        self.stats["skipped_blobs"] += 1
                        continue
                    cur = self.rw.execute(
                        "DELETE FROM cursorDiskKV WHERE key = ? AND rowid <= ?",
                        (BLOB_PREFIX + digest.hex(), self.settled),
                    )
                    if cur.rowcount:
                        removed += 1
                        removed_bytes += sizes[digest]
                        self.deleted_blobs.add(digest)
                self.rw.execute("COMMIT")
            except Exception:
                self.rw.execute("ROLLBACK")
                raise
            self.stats[label] += removed
            self.stats[STAT_BYTES[label]] += removed_bytes
            self.stats["items"] += len(batch)
            self.checkpoint()
            self.progress(self.stats)

    def checkpoint(self):
        yield_lock(self.rw)

    def delete_group(self, group, cutoff_ms):
        if self.low_disk():
            return False
        members = group["members"]
        self.stats["done_bytes"] += group["row_bytes"]
        if any(m in self.protected_chats for m in members):
            self.stats["skipped_chats"] += 1
            self.stats["done_bytes"] += sum(s for _d, s in group["blobs"])
            self.progress(self.stats)
            return False
        if self.quarantine is not None:
            rows = []
            for prefix in group["prefixes"]:
                rows.extend(
                    self.ro.execute(
                        "SELECT key, typeof(value), value FROM cursorDiskKV WHERE key = ? OR (key > ? AND key < ?)",
                        (prefix, prefix + ":", prefix + ";"),
                    ).fetchall()
                )
            for start in range(0, len(rows), self.batch_rows):
                self.quarantine.add_kv(rows[start:start + self.batch_rows])
            items = self.item_rows(members)
            if items:
                self.quarantine.add_kv(items, table="ItemTable")
            if group["headers"]:
                columns, header_rows = self.header_rows(group["headers"])
                self.quarantine.add_headers(columns, header_rows)
        self.rw.execute("BEGIN IMMEDIATE")
        try:
            self.rescan_new_rows()
            if any(m in self.protected_chats for m in members) or self.recently_updated(members, cutoff_ms):
                self.rw.execute("ROLLBACK")
                self.stats["skipped_chats"] += 1
                self.stats["done_bytes"] += sum(s for _d, s in group["blobs"])
                self.progress(self.stats)
                return False
            removed_rows = 0
            for prefix in group["prefixes"]:
                cur = self.rw.execute(
                    "DELETE FROM cursorDiskKV WHERE (key = ? OR (key > ? AND key < ?)) AND rowid <= ?",
                    (prefix, prefix + ":", prefix + ";", self.scanned_upto),
                )
                removed_rows += max(cur.rowcount, 0)
            for member in members:
                self.rw.execute("DELETE FROM ItemTable WHERE key LIKE ?", (f"%{member}%",))
            if group["headers"] and self.has_headers():
                marks = ",".join("?" for _ in group["headers"])
                cur = self.rw.execute(f"DELETE FROM composerHeaders WHERE composerId IN ({marks})", group["headers"])
                self.stats["headers"] += max(cur.rowcount, 0)
            self.rw.execute("COMMIT")
        except Exception:
            self.rw.execute("ROLLBACK")
            raise
        self.stats["chats"] += 1
        self.stats["chat_rows"] += removed_rows
        self.stats["chat_row_bytes"] += group["row_bytes"]
        self.deleted_keys.extend(f"composerData:{m}" for m in members)
        self.checkpoint()
        if group["blobs"]:
            self.targets.update(d for d, _s in group["blobs"])
            self.delete_blobs(group["blobs"], "chat_blobs", True)
        self.progress(self.stats)
        return True

    def has_headers(self):
        row = self.rw.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='composerHeaders'").fetchone()
        return bool(row)

    def recently_updated(self, members, cutoff_ms):
        if not self.has_headers():
            return False
        marks = ",".join("?" for _ in members)
        rows = self.rw.execute(
            f"SELECT lastUpdatedAt FROM composerHeaders WHERE composerId IN ({marks})", members
        ).fetchall()
        return any(r[0] and int(r[0]) >= cutoff_ms for r in rows)

    def item_rows(self, members):
        rows = []
        for member in members:
            rows.extend(
                self.ro.execute(
                    "SELECT key, typeof(value), value FROM ItemTable WHERE key LIKE ?", (f"%{member}%",)
                ).fetchall()
            )
        return rows

    def header_rows(self, ids):
        if not self.has_headers():
            return [], []
        marks = ",".join("?" for _ in ids)
        cur = self.ro.execute(f"SELECT * FROM composerHeaders WHERE composerId IN ({marks})", ids)
        columns = [d[0] for d in cur.description]
        return columns, cur.fetchall()

    def run(self, plan, cutoff_ms):
        self.chat_ids = set()
        for group in plan["groups"]:
            self.chat_ids.update(group["members"])
        self.targets = {d for d, _s in plan["orphans"]}
        for group in plan["groups"]:
            self.targets.update(d for d, _s in group["blobs"])
        for group in plan["groups"]:
            if self.stopped:
                break
            self.delete_group(group, cutoff_ms)
        if plan["orphans"] and not self.stopped:
            self.delete_blobs(plan["orphans"], "orphans", self.quarantine_orphans)
        return self.stats


def dangling_after(db, deleted, since_rowid):
    if not deleted:
        return set()
    conn = connect_ro(db, binary=True)
    found = set()
    try:
        for (value,) in conn.execute("SELECT value FROM cursorDiskKV WHERE rowid > ?", (since_rowid,)):
            if value:
                found |= extract_refs(value, deleted)
    finally:
        conn.close()
    return found


def reverted_chats(db, chat_ids):
    if not chat_ids:
        return []
    conn = connect_ro(db)
    back = []
    try:
        for chat_id in chat_ids:
            if conn.execute("SELECT 1 FROM cursorDiskKV WHERE key = ?", (f"composerData:{chat_id}",)).fetchone():
                back.append(chat_id)
    finally:
        conn.close()
    return back


def quarantine_affordable(target_dir, raw_bytes, ratio=3.0, reserve=1 << 30):
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(str(target_dir)).free
    return free > raw_bytes / ratio * 1.5 + reserve


def chat_rows_for_archive(db, prefixes, members):
    conn = connect_ro(db, binary=True)
    try:
        rows = []
        for prefix in prefixes:
            rows.extend(
                conn.execute(
                    "SELECT key, typeof(value), value FROM cursorDiskKV WHERE key = ? OR (key > ? AND key < ?)",
                    (prefix, prefix + ":", prefix + ";"),
                ).fetchall()
            )
        items = []
        for member in members:
            items.extend(
                conn.execute(
                    "SELECT key, typeof(value), value FROM ItemTable WHERE key LIKE ?", (f"%{member}%",)
                ).fetchall()
            )
        status = cursordb.schema_status(conn)
        columns, headers = [], []
        if status["headers"]:
            marks = ",".join("?" for _ in members)
            cur = conn.execute(f"SELECT * FROM composerHeaders WHERE composerId IN ({marks})", members)
            columns = [d[0] for d in cur.description]
            headers = cur.fetchall()
        return rows, items, columns, headers
    finally:
        conn.close()


def discover_prefixes(db, members, index=None):
    families = set(KNOWN_FAMILIES)
    if index is not None:
        families |= {row[0] for row in index.execute("SELECT DISTINCT family FROM families")}
    conn = connect_ro(db)
    prefixes = []
    try:
        for member in members:
            for family in sorted(families):
                prefix = f"{family}:{member}"
                hit = conn.execute(
                    "SELECT 1 FROM cursorDiskKV WHERE key = ? OR (key > ? AND key < ?) LIMIT 1",
                    (prefix, prefix + ":", prefix + ";"),
                ).fetchone()
                if hit:
                    prefixes.append(prefix)
    finally:
        conn.close()
    return prefixes


KNOWN_FAMILIES = (
    "composerData", "bubbleId", "checkpointId", "composerConvHeaders", "messageRequestContext",
    "codeBlockDiff", "codeBlockPartialInlineDiffFates", "ofsContent", "composerRootWriterDiagnostic",
    "composerTranscriptHeightTailIde", "composerDraft", "agentKv:bubbleCheckpoint", "agentKv:checkpoint",
)


def reachable_blobs_for_rows(db, rows, index=None):
    conn = connect_ro(db, binary=True)
    try:
        if index is not None:
            known = {h: None for (h,) in index.execute("SELECT hash FROM blobs")}
        else:
            known = {}
            for (key,) in conn.execute(
                "SELECT key FROM cursorDiskKV WHERE key >= ? AND key < ?", (BLOB_PREFIX, cursordb.BLOB_END)
            ):
                digest = cursordb.blob_digest(key)
                if digest is not None:
                    known[digest] = None
        seen = set()
        stack = []
        for _key, _type, value in rows:
            if value:
                stack.extend(extract_refs(value, known))
        while stack:
            digest = stack.pop()
            if digest in seen:
                continue
            seen.add(digest)
            row = conn.execute(
                "SELECT value FROM cursorDiskKV WHERE key = ?", (BLOB_PREFIX + digest.hex(),)
            ).fetchone()
            if row and row[0]:
                stack.extend(d for d in extract_refs(row[0], known) if d not in seen)
        blob_rows = []
        for digest in seen:
            row = conn.execute(
                "SELECT key, typeof(value), value FROM cursorDiskKV WHERE key = ?", (BLOB_PREFIX + digest.hex(),)
            ).fetchone()
            if row:
                blob_rows.append(row)
        return blob_rows
    finally:
        conn.close()


def measure(db):
    info = cursordb.db_info(db)
    return {
        "size": info.get("size", 0),
        "wal": info.get("wal", 0),
        "page_size": info.get("page_size", 4096),
        "page_count": info.get("page_count", 0),
        "freelist": info.get("freelist_count", 0),
        "auto_vacuum": info.get("auto_vacuum", 0),
        "free_inside": info.get("free_inside", 0),
        "live_bytes": info.get("live_bytes", 0),
    }
