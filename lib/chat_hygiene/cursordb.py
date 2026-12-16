import json
import os
import re
import sqlite3
import time
from array import array
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import paths

BLOB_PREFIX = "agentKv:blob:"
BLOB_END = "agentKv:blob;"
BLOB_PREFIX_B = BLOB_PREFIX.encode()
HEX64 = re.compile(rb"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
HEX_ONLY = re.compile(rb"[0-9a-f]+")
HEX64_TEXT = re.compile(r"[0-9a-f]{64}")
UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
GLOBAL_OWNER = "(global)"
INDEX_VERSION = 1
FULL_REBUILD_DROP = 0.05
REQUIRED_TABLES = {"cursorDiskKV": {"key", "value"}, "ItemTable": {"key", "value"}}
HEADER_COLUMNS = {"composerId", "createdAt", "lastUpdatedAt", "isArchived", "isSubagent", "value"}
TIMESTAMP_FIELDS = ("lastUpdatedAt", "conversationCheckpointLastUpdatedAt", "createdAt")
PROTECT_KEYS = ("cursor/pinnedComposers", "composer.composerData")
PANE_PREFIX = "workbench.panel.composerChatViewPane."
FILE_LINK_RE = re.compile(
    r"/\.cursor/projects/([^/\s\"'\\]+)/(agent-tools|assets|uploads|attachments|canvases)/([^\s\"'\\)\]>,]+)"
)


def sqlite_uri(path, mode="ro"):
    return f"file:{quote(str(path))}?mode={mode}"


def connect_ro(path, binary=False):
    conn = sqlite3.connect(sqlite_uri(path, "ro"), uri=True, timeout=30, isolation_level=None)
    conn.execute("PRAGMA query_only=1")
    if binary:
        conn.text_factory = bytes
    return conn


def connect_rw(path):
    conn = sqlite3.connect(sqlite_uri(path, "rw"), uri=True, timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def length_sql():
    return "octet_length" if sqlite3.sqlite_version_info >= (3, 43, 0) else "length"


def as_bytes(value):
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode("utf-8", "surrogateescape")
    return str(value).encode()


def as_text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "surrogateescape")
    return "" if value is None else str(value)


def table_columns(conn):
    tables = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        name = as_text(name)
        cols = {as_text(row[1]) for row in conn.execute(f'PRAGMA table_info("{name}")').fetchall()}
        tables[name] = cols
    return tables


def schema_status(conn):
    tables = table_columns(conn)
    for table, cols in REQUIRED_TABLES.items():
        if table not in tables:
            return {"ok": False, "reason": f"table {table} missing", "headers": False, "tables": tables}
        if not cols <= tables[table]:
            return {"ok": False, "reason": f"table {table} lacks {sorted(cols - tables[table])}", "headers": False, "tables": tables}
    headers = "composerHeaders" in tables and HEADER_COLUMNS <= tables["composerHeaders"]
    return {"ok": True, "reason": "", "headers": headers, "tables": tables}


def db_files(db):
    db = Path(db)
    return [db, Path(str(db) + "-wal"), Path(str(db) + "-shm")]


def file_size(path):
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def db_info(db):
    db = Path(db)
    info = {
        "path": str(db),
        "exists": db.is_file(),
        "size": file_size(db),
        "wal": file_size(str(db) + "-wal"),
    }
    if not db.is_file():
        return info
    conn = connect_ro(db)
    try:
        for pragma in ("page_size", "page_count", "freelist_count", "auto_vacuum", "journal_mode"):
            info[pragma] = conn.execute(f"PRAGMA {pragma}").fetchone()[0]
        info["schema"] = schema_status(conn)
    finally:
        conn.close()
    info["free_inside"] = info["freelist_count"] * info["page_size"]
    info["live_bytes"] = (info["page_count"] - info["freelist_count"]) * info["page_size"]
    return info


def looks_json(data):
    return data[:1] in (b"{", b"[", b'"')


def raw_refs(data, known, found):
    find = data.find
    limit = len(data) - 32
    i = find(b" ")
    while 0 <= i < limit:
        candidate = data[i + 1:i + 33]
        if candidate in known:
            found.add(candidate)
        i = find(b" ", i + 1)


def hex_candidates(data):
    return {m.group() for m in HEX64.finditer(data)}


def needs_raw_scan(data):
    if not data:
        return False
    if not looks_json(data):
        return True
    return len(data) % 2 == 0 and HEX_ONLY.fullmatch(data) is not None


def extract_refs(value, known):
    data = as_bytes(value)
    found = set()
    if not data:
        return found
    for candidate in HEX64.finditer(data):
        digest = bytes.fromhex(candidate.group().decode())
        if digest in known:
            found.add(digest)
    if not looks_json(data):
        raw_refs(data, known, found)
    if len(data) % 2 == 0 and HEX_ONLY.fullmatch(data):
        raw_refs(bytes.fromhex(data.decode()), known, found)
    return found


def blob_digest(key):
    suffix = key[len(BLOB_PREFIX_B):] if isinstance(key, bytes) else key[len(BLOB_PREFIX):].encode()
    if len(suffix) != 64 or not HEX_ONLY.fullmatch(suffix):
        return None
    return bytes.fromhex(suffix.decode())


def attribute(key, chat_ids):
    parts = key.split(":", 4)
    for i in (1, 2):
        if i < len(parts) and parts[i] in chat_ids:
            return parts[i], ":".join(parts[:i]), ":".join(parts[:i + 1])
    return None, family_label(key), None


UUID_SUFFIX = re.compile(r"(-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})+$")


def family_label(key):
    if ":" in key:
        head = key.split(":", 2)
        if head[0] == "agentKv" and len(head) > 1:
            return "agentKv:" + head[1]
        return UUID_SUFFIX.sub("", head[0]) or "(empty)"
    parts = key.split(".")
    label = ".".join(parts[:2]) if len(parts) > 1 else key
    return UUID_SUFFIX.sub("", label) or label


def parent_of(meta):
    info = meta.get("subagentInfo")
    nested = info.get("parentComposerId") if isinstance(info, dict) else None
    return meta.get("parentComposerId") or nested


def ms_or_none(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def newest_ms(*values):
    present = [v for v in (ms_or_none(x) for x in values) if v]
    return max(present) if present else None


def parse_json_safely(value, limit=64 * 1024 * 1024):
    data = as_bytes(value)
    if not data or len(data) > limit or not looks_json(data):
        return None
    try:
        parsed = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def empty_chat(chat_id):
    return {
        "id": chat_id,
        "parent": None,
        "workspace": None,
        "created": None,
        "updated": None,
        "archived": 0,
        "subagent": 0,
        "header": 0,
        "has_data": 0,
        "name": "",
        "subagent_type": "",
    }


def load_header_chats(conn, status):
    chats = {}
    if status["headers"]:
        cols = status["tables"]["composerHeaders"]
        extra = ", checkpointAt" if "checkpointAt" in cols else ", NULL"
        sub_type = ", subagentTypeName" if "subagentTypeName" in cols else ", NULL"
        workspace = ", workspaceId" if "workspaceId" in cols else ", NULL"
        rows = conn.execute(
            "SELECT composerId, createdAt, lastUpdatedAt, isArchived, isSubagent, value"
            f"{extra}{sub_type}{workspace} FROM composerHeaders"
        ).fetchall()
        for chat_id, created, updated, archived, subagent, value, checkpoint, sub_name, ws in rows:
            chat_id = as_text(chat_id)
            meta = parse_json_safely(value) or {}
            chat = empty_chat(chat_id)
            chat.update(
                {
                    "parent": parent_of(meta),
                    "workspace": as_text(ws) if ws is not None else None,
                    "created": ms_or_none(created) or ms_or_none(meta.get("createdAt")),
                    "updated": newest_ms(updated, checkpoint, created, *(meta.get(f) for f in TIMESTAMP_FIELDS)),
                    "archived": 1 if archived or meta.get("isArchived") else 0,
                    "subagent": 1 if subagent else 0,
                    "header": 1,
                    "name": (meta.get("name") or "").replace("\n", " ")[:200],
                    "subagent_type": as_text(sub_name) if sub_name else "",
                }
            )
            chats[chat_id] = chat
    else:
        row = conn.execute("SELECT value FROM ItemTable WHERE key='composer.composerHeaders'").fetchone()
        meta = parse_json_safely(row[0]) if row else None
        for entry in (meta or {}).get("allComposers", []) or []:
            if not isinstance(entry, dict) or not entry.get("composerId"):
                continue
            chat = empty_chat(str(entry["composerId"]))
            chat.update(
                {
                    "created": ms_or_none(entry.get("createdAt")),
                    "updated": newest_ms(*(entry.get(f) for f in TIMESTAMP_FIELDS)),
                    "archived": 1 if entry.get("isArchived") else 0,
                    "header": 1,
                    "name": (entry.get("name") or "").replace("\n", " ")[:200],
                }
            )
            chats[chat["id"]] = chat
    for (key,) in conn.execute(
        "SELECT key FROM cursorDiskKV WHERE key >= 'composerData:' AND key < 'composerData;'"
    ).fetchall():
        chat_id = as_text(key)[len("composerData:"):]
        if not chat_id:
            continue
        chats.setdefault(chat_id, empty_chat(chat_id))["has_data"] = 1
    return chats


def rollup_root(chat_id, chats):
    seen = set()
    current = chat_id
    while True:
        chat = chats.get(current)
        parent = chat.get("parent") if chat else None
        if not parent or parent in seen or parent not in chats:
            return current
        seen.add(current)
        current = parent


class Progress:
    def __init__(self, callback=None):
        self.callback = callback

    def __call__(self, phase, done, total=None, unit="rows", note=""):
        if self.callback:
            self.callback(phase, done, total, unit, note)


class BlobTable:
    def __init__(self):
        self.index = {}
        self.digests = []
        self.rowids = array("q")
        self.sizes = array("q")

    def add(self, digest, rowid, size):
        pos = self.index.get(digest)
        if pos is None:
            pos = len(self.digests)
            self.index[digest] = pos
            self.digests.append(digest)
            self.rowids.append(rowid)
            self.sizes.append(size or 0)
        else:
            self.rowids[pos] = rowid
            self.sizes[pos] = size or 0
        return pos

    def __contains__(self, digest):
        return digest in self.index

    def __len__(self):
        return len(self.digests)


class GraphWalker:
    def __init__(self, conn, blobs, progress):
        self.conn = conn
        self.blobs = blobs
        self.edges = {}
        self.progress = progress
        self.expanded = 0
        self.expanded_bytes = 0

    def children(self, pos):
        cached = self.edges.get(pos)
        if cached is not None:
            return cached
        row = self.conn.execute(
            "SELECT value FROM cursorDiskKV WHERE rowid=?", (self.blobs.rowids[pos],)
        ).fetchone()
        result = ()
        if row and row[0]:
            refs = extract_refs(row[0], self.blobs.index)
            result = tuple(p for p in (self.blobs.index[d] for d in refs) if p != pos)
            self.expanded_bytes += len(row[0])
        self.edges[pos] = result
        self.expanded += 1
        if self.expanded % 2000 == 0:
            self.progress("graph", self.expanded, None, "blobs", f"{self.expanded_bytes} bytes read")
        return result

    def reach(self, starts):
        seen = set()
        stack = list(starts)
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(child for child in self.children(current) if child not in seen)
        return seen


def scan_other_tables(conn, status, chats, known, roots):
    chat_ids = set(chats)
    for table in status["tables"]:
        if table == "cursorDiskKV" or table.startswith("sqlite_"):
            continue
        for row in conn.execute(f'SELECT * FROM "{table}"'):
            if table == "composerHeaders":
                owner = as_text(row[0])
            else:
                text_key = as_text(row[0]) if row else ""
                hits = [u for u in UUID_TEXT.findall(text_key) if u in chat_ids]
                owner = hits[0] if hits else GLOBAL_OWNER
            for value in row:
                if isinstance(value, (bytes, str)):
                    refs = extract_refs(value, known)
                    if refs:
                        roots[owner].update(refs)


class ScanState:
    def __init__(self, chats):
        self.chats = chats
        self.chat_ids = set(chats)
        self.blobs = BlobTable()
        self.families = {}
        self.unattributed = {}
        self.hex_cands = defaultdict(set)
        self.deferred = []
        self.rows = 0
        self.bytes = 0
        self.touched = set()

    def add_row(self, rowid, key_b, size, value):
        self.rows += 1
        size = size or 0
        self.bytes += size
        if key_b.startswith(BLOB_PREFIX_B):
            digest = blob_digest(key_b)
            if digest is not None:
                self.blobs.add(digest, rowid, size)
                return
        key = key_b.decode("utf-8", "surrogateescape")
        chat, family, prefix = attribute(key, self.chat_ids)
        if chat is None:
            agg = self.unattributed.setdefault(family, [0, 0])
            agg[0] += 1
            agg[1] += size
            owner = GLOBAL_OWNER
        else:
            agg = self.families.setdefault((chat, prefix), [family, 0, 0])
            agg[1] += 1
            agg[2] += size
            self.touched.add((chat, prefix))
            owner = chat
            if family == "composerData" and prefix == key:
                self.absorb_composer_data(chat, value)
        if value:
            for candidate in HEX64.finditer(value):
                self.hex_cands[owner].add(candidate.group())
            if needs_raw_scan(value):
                self.deferred.append((rowid, owner))

    def absorb_composer_data(self, chat_id, value):
        chat = self.chats[chat_id]
        if chat["header"] and chat["updated"]:
            return
        meta = parse_json_safely(value)
        if not meta:
            return
        chat["created"] = chat["created"] or ms_or_none(meta.get("createdAt"))
        chat["updated"] = newest_ms(chat["updated"], *(meta.get(f) for f in TIMESTAMP_FIELDS))
        if not chat["name"]:
            chat["name"] = (meta.get("name") or "").replace("\n", " ")[:200]
        if not chat["parent"] and parent_of(meta):
            chat["parent"] = parent_of(meta)
        if meta.get("isArchived"):
            chat["archived"] = 1

    def resolve_roots(self, conn, known):
        roots = defaultdict(set)
        for owner, candidates in self.hex_cands.items():
            for candidate in candidates:
                digest = bytes.fromhex(candidate.decode())
                if digest in known:
                    roots[owner].add(digest)
        for rowid, owner in self.deferred:
            row = conn.execute("SELECT value FROM cursorDiskKV WHERE rowid=?", (rowid,)).fetchone()
            if row and row[0]:
                roots[owner].update(extract_refs(row[0], known))
        return roots


def row_query(lower_rowid, upper_rowid):
    return (
        f"SELECT rowid, key, {length_sql()}(value), "
        "CASE WHEN key >= ? AND key < ? THEN NULL ELSE value END "
        "FROM cursorDiskKV WHERE rowid > ? AND rowid <= ?",
        (BLOB_PREFIX, BLOB_END, lower_rowid, upper_rowid),
    )


def scan_rows(conn, state, lower, upper, total, progress):
    sql, params = row_query(lower, upper)
    started = time.time()
    for rowid, key, size, value in conn.execute(sql, params):
        state.add_row(rowid, key if isinstance(key, bytes) else as_bytes(key), size, value)
        if state.rows % 20000 == 0:
            progress("scan", state.rows, total, "rows", f"{state.bytes} bytes")
    progress("scan", state.rows, total, "rows", f"{state.bytes} bytes")
    return time.time() - started


def owner_groups(roots, chats):
    grouped = defaultdict(set)
    for owner, digests in roots.items():
        key = owner if owner == GLOBAL_OWNER else rollup_root(owner, chats)
        grouped[key].update(digests)
    return grouped


INDEX_SCHEMA = """
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE chats (
  id TEXT PRIMARY KEY, parent TEXT, root TEXT, workspace TEXT, created INTEGER, updated INTEGER,
  archived INTEGER, subagent INTEGER, header INTEGER, has_data INTEGER, name TEXT, subagent_type TEXT,
  rows INTEGER DEFAULT 0, row_bytes INTEGER DEFAULT 0
);
CREATE TABLE families (chat TEXT, prefix TEXT, family TEXT, rows INTEGER, bytes INTEGER, PRIMARY KEY (chat, prefix));
CREATE TABLE unattributed (family TEXT PRIMARY KEY, rows INTEGER, bytes INTEGER);
CREATE TABLE blobs (hash BLOB PRIMARY KEY, rowid_src INTEGER, bytes INTEGER, owners INTEGER DEFAULT 0) WITHOUT ROWID;
CREATE TABLE blob_owner (hash BLOB, owner TEXT, PRIMARY KEY (hash, owner)) WITHOUT ROWID;
CREATE INDEX blob_owner_by_owner ON blob_owner (owner);
CREATE TABLE chat_blobs (owner TEXT PRIMARY KEY, unique_count INTEGER, unique_bytes INTEGER, shared_count INTEGER, shared_bytes INTEGER);
CREATE TABLE checkpoints (at REAL PRIMARY KEY, watermark INTEGER);
"""


def write_chats(out, chats):
    out.execute("DELETE FROM chats")
    out.executemany(
        "INSERT INTO chats (id, parent, root, workspace, created, updated, archived, subagent, header, has_data, name, subagent_type) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            (
                c["id"], c["parent"], rollup_root(c["id"], chats), c["workspace"], c["created"], c["updated"],
                c["archived"], c["subagent"], c["header"], c["has_data"], c["name"], c["subagent_type"],
            )
            for c in chats.values()
        ),
    )


def refresh_chat_totals(out):
    out.execute(
        "UPDATE chats SET rows = coalesce((SELECT sum(rows) FROM families f WHERE f.chat = chats.id), 0), "
        "row_bytes = coalesce((SELECT sum(bytes) FROM families f WHERE f.chat = chats.id), 0)"
    )
    out.execute("DELETE FROM chat_blobs")
    out.execute(
        "INSERT INTO chat_blobs SELECT o.owner, "
        "sum(b.owners = 1), sum(CASE WHEN b.owners = 1 THEN b.bytes ELSE 0 END), "
        "sum(b.owners > 1), sum(CASE WHEN b.owners > 1 THEN b.bytes ELSE 0 END) "
        "FROM blob_owner o JOIN blobs b ON b.hash = o.hash GROUP BY o.owner"
    )


def set_meta(out, values):
    out.executemany(
        "INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)",
        ((k, json.dumps(v)) for k, v in values.items()),
    )


def read_meta(conn):
    meta = {}
    for k, v in conn.execute("SELECT k, v FROM meta"):
        try:
            meta[k] = json.loads(v)
        except ValueError:
            meta[k] = v
    return meta


def snapshot_bounds(conn):
    watermark = conn.execute("SELECT coalesce(max(rowid), 0) FROM cursorDiskKV").fetchone()[0]
    count = conn.execute("SELECT count(*) FROM cursorDiskKV").fetchone()[0]
    return watermark, count


def db_identity(db):
    st = Path(db).stat()
    return {"db_path": str(Path(db).resolve()), "inode": st.st_ino, "device": st.st_dev}


def build_index(db, index_file=None, callback=None):
    progress = Progress(callback)
    index_file = Path(index_file or paths.index_path())
    index_file.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    src = connect_ro(db, binary=True)
    try:
        src.execute("BEGIN")
        status = schema_status(src)
        if not status["ok"]:
            raise SchemaError(status["reason"])
        progress("snapshot", 0, None, "rows", "opening a consistent snapshot")
        watermark, count = snapshot_bounds(src)
        page_size = src.execute("PRAGMA page_size").fetchone()[0]
        chats = load_header_chats(src, status)
        state = ScanState(chats)
        scan_seconds = scan_rows(src, state, 0, watermark, count, progress)
        known = state.blobs.index
        progress("refs", 0, len(state.deferred), "rows", "resolving references")
        roots = state.resolve_roots(src, known)
        scan_other_tables(src, status, chats, known, roots)
        grouped = owner_groups(roots, chats)
        walker = GraphWalker(src, state.blobs, progress)
        owners = array("i", bytes(4 * len(state.blobs)))
        pairs = []
        for owner, digests in grouped.items():
            reached = walker.reach(known[d] for d in digests)
            for pos in reached:
                owners[pos] += 1
                pairs.append((pos, owner))
        progress("graph", walker.expanded, walker.expanded, "blobs", f"{walker.expanded_bytes} bytes read")
        src.execute("COMMIT")
    finally:
        src.close()
    progress("write", 0, None, "rows", "writing index")
    tmp = index_file.with_name(index_file.name + ".tmp")
    for leftover in (tmp, Path(str(tmp) + "-journal")):
        if leftover.exists():
            leftover.unlink()
    out = sqlite3.connect(str(tmp), isolation_level=None)
    try:
        out.execute("PRAGMA journal_mode=OFF")
        out.execute("PRAGMA synchronous=OFF")
        out.executescript(INDEX_SCHEMA)
        out.execute("BEGIN")
        write_chats(out, chats)
        out.executemany(
            "INSERT INTO families (chat, prefix, family, rows, bytes) VALUES (?,?,?,?,?)",
            ((chat, prefix, agg[0], agg[1], agg[2]) for (chat, prefix), agg in state.families.items()),
        )
        out.executemany(
            "INSERT INTO unattributed (family, rows, bytes) VALUES (?,?,?)",
            ((family, agg[0], agg[1]) for family, agg in state.unattributed.items()),
        )
        blobs = state.blobs
        out.executemany(
            "INSERT INTO blobs (hash, rowid_src, bytes, owners) VALUES (?,?,?,?)",
            ((blobs.digests[i], blobs.rowids[i], blobs.sizes[i], owners[i]) for i in range(len(blobs))),
        )
        out.executemany(
            "INSERT OR IGNORE INTO blob_owner (hash, owner) VALUES (?,?)",
            ((blobs.digests[pos], owner) for pos, owner in pairs),
        )
        refresh_chat_totals(out)
        elapsed = time.time() - started
        out.execute("INSERT INTO checkpoints (at, watermark) VALUES (?, ?)", (started, watermark))
        meta = dict(db_identity(db))
        meta.update(
            {
                "version": INDEX_VERSION,
                "watermark": watermark,
                "row_count": count,
                "page_size": page_size,
                "built_at": time.time(),
                "refreshed_at": time.time(),
                "build_seconds": elapsed,
                "scan_seconds": scan_seconds,
                "bytes_scanned": state.bytes,
                "graph_bytes": walker.expanded_bytes,
                "read_rate": (state.bytes / scan_seconds) if scan_seconds > 0 else 0,
                "headers": status["headers"],
            }
        )
        set_meta(out, meta)
        out.execute("COMMIT")
    finally:
        out.close()
    os.replace(tmp, index_file)
    return index_file


class SchemaError(Exception):
    pass


def open_index(index_file=None):
    index_file = Path(index_file or paths.index_path())
    if not index_file.is_file():
        return None
    conn = sqlite3.connect(str(index_file), isolation_level=None, timeout=30)
    try:
        meta = read_meta(conn)
    except sqlite3.DatabaseError:
        conn.close()
        return None
    if meta.get("version") != INDEX_VERSION:
        conn.close()
        return None
    return conn


def index_state(db, index_file=None):
    conn = open_index(index_file)
    if conn is None:
        return {"state": "missing"}
    try:
        meta = read_meta(conn)
    finally:
        conn.close()
    try:
        identity = db_identity(db)
    except OSError:
        return {"state": "missing", "meta": meta}
    if identity["db_path"] != meta.get("db_path") or identity["inode"] != meta.get("inode"):
        return {"state": "stale", "reason": "database file changed", "meta": meta}
    return {"state": "present", "meta": meta}


def refresh_index(db, index_file=None, callback=None, force_full=False):
    progress = Progress(callback)
    index_file = Path(index_file or paths.index_path())
    current = index_state(db, index_file)
    if force_full or current["state"] != "present":
        build_index(db, index_file, callback)
        return "built"
    meta = current["meta"]
    src = connect_ro(db, binary=True)
    out = open_index(index_file)
    outcome = "refreshed"
    try:
        src.execute("BEGIN")
        status = schema_status(src)
        if not status["ok"]:
            raise SchemaError(status["reason"])
        watermark, count = snapshot_bounds(src)
        previous = int(meta.get("watermark") or 0)
        if count < int(meta.get("row_count") or 0) * (1 - FULL_REBUILD_DROP):
            outcome = "rebuild"
        elif watermark <= previous:
            set_meta(out, {"row_count": count, "refreshed_at": time.time()})
            outcome = "fresh"
        else:
            apply_new_rows(src, out, status, previous, watermark, count, progress)
        src.execute("COMMIT")
    finally:
        src.close()
        out.close()
    if outcome == "rebuild":
        build_index(db, index_file, callback)
        return "built"
    return outcome


def apply_new_rows(src, out, status, previous, watermark, count, progress):
    chats = load_header_chats(src, status)
    state = ScanState(chats)
    new_total = src.execute("SELECT count(*) FROM cursorDiskKV WHERE rowid > ?", (previous,)).fetchone()[0]
    scan_rows(src, state, previous, watermark, new_total, progress)
    progress("refs", 0, None, "blobs", "loading known blobs")
    known = {}
    for digest, rowid_src in out.execute("SELECT hash, rowid_src FROM blobs"):
        known[digest] = rowid_src
    for i, digest in enumerate(state.blobs.digests):
        known[digest] = state.blobs.rowids[i]
    roots = state.resolve_roots(src, known)
    grouped = owner_groups(roots, chats)
    reach = incremental_reach(src, grouped, known, progress)
    out.execute("BEGIN")
    write_chats(out, chats)
    out.executemany(
        "INSERT OR REPLACE INTO blobs (hash, rowid_src, bytes, owners) "
        "VALUES (?, ?, ?, coalesce((SELECT owners FROM blobs WHERE hash = ?), 0))",
        (
            (state.blobs.digests[i], state.blobs.rowids[i], state.blobs.sizes[i], state.blobs.digests[i])
            for i in range(len(state.blobs))
        ),
    )
    affected = set()
    for owner, digests in reach.items():
        for digest in digests:
            cur = out.execute("INSERT OR IGNORE INTO blob_owner (hash, owner) VALUES (?, ?)", (digest, owner))
            if cur.rowcount:
                affected.add(digest)
    out.executemany(
        "UPDATE blobs SET owners = (SELECT count(*) FROM blob_owner o WHERE o.hash = blobs.hash) WHERE hash = ?",
        ((d,) for d in affected),
    )
    recount_families(src, out, state.touched)
    for family, agg in state.unattributed.items():
        out.execute(
            "INSERT INTO unattributed (family, rows, bytes) VALUES (?,?,?) "
            "ON CONFLICT(family) DO UPDATE SET rows = rows + excluded.rows, bytes = bytes + excluded.bytes",
            (family, agg[0], agg[1]),
        )
    refresh_chat_totals(out)
    out.execute("INSERT OR REPLACE INTO checkpoints (at, watermark) VALUES (?, ?)", (time.time(), watermark))
    set_meta(out, {"watermark": watermark, "row_count": count, "refreshed_at": time.time()})
    out.execute("COMMIT")


def incremental_reach(src, grouped, known, progress):
    edges = {}
    reach = {}
    expanded = 0
    for owner, digests in grouped.items():
        seen = set()
        stack = list(digests)
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            children = edges.get(current)
            if children is None:
                row = src.execute(
                    "SELECT value FROM cursorDiskKV WHERE key=?", (BLOB_PREFIX + current.hex(),)
                ).fetchone()
                children = tuple(extract_refs(row[0], known) - {current}) if row and row[0] else ()
                edges[current] = children
                expanded += 1
                if expanded % 2000 == 0:
                    progress("graph", expanded, None, "blobs")
            stack.extend(c for c in children if c not in seen)
        reach[owner] = seen
    return reach


def recount_families(src, out, touched):
    L = length_sql()
    for chat, prefix in touched:
        rows, size = src.execute(
            f"SELECT count(*), coalesce(sum({L}(value)), 0) FROM cursorDiskKV "
            "WHERE key = ? OR (key > ? AND key < ?)",
            (prefix, prefix + ":", prefix + ";"),
        ).fetchone()
        family = prefix[: -(len(chat) + 1)]
        if rows:
            out.execute(
                "INSERT OR REPLACE INTO families (chat, prefix, family, rows, bytes) VALUES (?,?,?,?,?)",
                (chat, prefix, family, rows, size),
            )
        else:
            out.execute("DELETE FROM families WHERE chat=? AND prefix=?", (chat, prefix))


def settled_watermark(conn, grace_seconds, now=None):
    now = time.time() if now is None else now
    row = conn.execute(
        "SELECT max(watermark) FROM checkpoints WHERE at <= ?", (now - grace_seconds,)
    ).fetchone()
    return row[0] if row and row[0] is not None else None


def next_settle_time(conn, grace_seconds):
    row = conn.execute("SELECT min(at) FROM checkpoints").fetchone()
    if not row or row[0] is None:
        return None
    return row[0] + grace_seconds


def workspace_folders():
    folders = {}
    root = paths.workspace_storage_dir()
    if not root.is_dir():
        return folders
    for child in root.iterdir():
        meta_file = child / "workspace.json"
        if not meta_file.is_file():
            continue
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        uri = data.get("folder") or data.get("workspace") or ""
        if uri.startswith("file://"):
            folders[child.name] = unquote(urlparse(uri).path)
    return folders


def protected_from_storage(global_db=None):
    flags = defaultdict(set)
    databases = []
    root = paths.workspace_storage_dir()
    if root.is_dir():
        databases.extend(sorted(root.glob("*/state.vscdb")))
    if global_db:
        databases.append(Path(global_db))
    for db in databases:
        try:
            conn = connect_ro(db)
        except sqlite3.Error:
            continue
        try:
            rows = conn.execute(
                "SELECT key, value FROM ItemTable WHERE key IN (?, ?) OR (key >= ? AND key < ?)",
                (PROTECT_KEYS[0], PROTECT_KEYS[1], PANE_PREFIX, PANE_PREFIX[:-1] + "/"),
            ).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            conn.close()
        for key, value in rows:
            label = "pinned" if key == "cursor/pinnedComposers" else "open"
            for chat_id in UUID_TEXT.findall(as_text(value)):
                flags[chat_id].add(label)
    return flags


def chat_files(chat_id, project_dirs=None):
    project_dirs = project_dirs if project_dirs is not None else (
        [p for p in paths.CURSOR_PROJECTS.iterdir() if p.is_dir()] if paths.CURSOR_PROJECTS.is_dir() else []
    )
    result = {"transcript": None, "transcript_bytes": 0, "files": []}
    seen = set()
    for project in project_dirs:
        folder = project / "agent-transcripts" / chat_id
        if not folder.is_dir():
            continue
        result["transcript"] = folder
        for item in folder.rglob("*"):
            if item.is_file():
                result["transcript_bytes"] += file_size(item)
                if item.suffix == ".jsonl":
                    try:
                        text = item.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    for slug, kind, rest in FILE_LINK_RE.findall(text):
                        rest = rest.rstrip(".`")
                        candidate = paths.CURSOR_PROJECTS / slug / kind / rest
                        if candidate in seen:
                            continue
                        seen.add(candidate)
                        if candidate.is_file():
                            result["files"].append((candidate, file_size(candidate)))
    return result
