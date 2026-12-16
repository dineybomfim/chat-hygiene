import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SANDBOX = Path(tempfile.mkdtemp(prefix="chat-hygiene-tests-"))
os.environ["HOME"] = str(SANDBOX / "home")
os.environ["CHAT_HYGIENE_NO_NOTIFY"] = "1"
os.environ["CHAT_HYGIENE_NO_WAITER"] = "1"
(SANDBOX / "home").mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / "lib"))

GLOBAL_SCHEMA = """
CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB);
CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB);
CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT, createdAt INTEGER, lastUpdatedAt INTEGER,
  isArchived INTEGER, isSubagent INTEGER, recency INTEGER, checkpointAt INTEGER, value TEXT, subagentTypeName TEXT);
CREATE INDEX idx_composerHeaders_0 ON composerHeaders (workspaceId, isSubagent, isArchived, recency);
CREATE TABLE remoteAgentHeaders (sessionId TEXT PRIMARY KEY, hostKey TEXT, updatedAtMs INTEGER, value TEXT);
"""

DAY_MS = 86400 * 1000


def now_ms():
    return int(time.time() * 1000)


def uid(n):
    return f"{n:08x}-0000-4000-8000-{n:012x}"


class FakeCursor:
    def __init__(self, name):
        self.root = SANDBOX / name
        self.app = self.root / "Cursor"
        os.environ["CHAT_HYGIENE_CURSOR_DIR"] = str(self.app)
        (self.app / "User" / "globalStorage").mkdir(parents=True, exist_ok=True)
        self.db = self.app / "User" / "globalStorage" / "state.vscdb"
        conn = sqlite3.connect(str(self.db))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(GLOBAL_SCHEMA)
        conn.commit()
        conn.close()
        self.workspaces = {}

    def connect(self):
        conn = sqlite3.connect(str(self.db), timeout=30)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def add_blob(self, content, children=(), conn=None):
        payload = b"".join(b"\x0a\x20" + bytes.fromhex(c) for c in children)
        payload += b"\x12" + bytes([min(len(content), 127)]) + content
        digest = hashlib.sha256(payload).hexdigest()
        self.put(f"agentKv:blob:{digest}", payload, conn)
        return digest

    def put(self, key, value, conn=None):
        own = conn is None
        conn = conn or self.connect()
        conn.execute("INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)", (key, value))
        if own:
            conn.commit()
            conn.close()

    def add_chat(self, chat_id, updated_ms, blobs=(), parent=None, header=True, subagent=False,
                 bubbles=3, name="chat", workspace="ws1", conn=None):
        own = conn is None
        conn = conn or self.connect()
        meta = {"composerId": chat_id, "name": name, "createdAt": updated_ms - 1000, "lastUpdatedAt": updated_ms}
        if parent:
            meta["subagentInfo"] = {"subagentType": 3, "parentComposerId": parent, "rootParentConversationId": parent}
        conn.execute(
            "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)", (f"composerData:{chat_id}", json.dumps(meta))
        )
        for i in range(bubbles):
            body = {"text": f"bubble {i} of {chat_id} " + "x" * 200, "refs": list(blobs) if i == 0 else []}
            conn.execute(
                "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
                (f"bubbleId:{chat_id}:{uid(1000 + i)}", json.dumps(body)),
            )
        conn.execute(
            "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
            (f"checkpointId:{chat_id}:{uid(5000)}", json.dumps({"files": []})),
        )
        if header:
            head = dict(meta, type="head")
            conn.execute(
                "INSERT INTO composerHeaders (composerId, workspaceId, createdAt, lastUpdatedAt, isArchived, isSubagent, value, subagentTypeName) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (chat_id, workspace, updated_ms - 1000, updated_ms, 0, 1 if subagent else 0, json.dumps(head),
                 "explore" if subagent else None),
            )
        conn.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            (f"composerTabState.{chat_id}", json.dumps({"open": False})),
        )
        if own:
            conn.commit()
            conn.close()

    def workspace(self, wid, folder, pinned=(), selected=(), open_views=()):
        path = self.app / "User" / "workspaceStorage" / wid
        path.mkdir(parents=True, exist_ok=True)
        (path / "workspace.json").write_text(json.dumps({"folder": f"file://{folder}"}), encoding="utf-8")
        conn = sqlite3.connect(str(path / "state.vscdb"))
        conn.execute("CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        conn.execute("INSERT INTO ItemTable VALUES ('cursor/pinnedComposers', ?)", (json.dumps(list(pinned)),))
        conn.execute(
            "INSERT INTO ItemTable VALUES ('composer.composerData', ?)",
            (json.dumps({"selectedComposerIds": list(selected), "lastFocusedComposerIds": []}),),
        )
        views = {f"workbench.panel.aichat.view.{v}": {"collapsed": False} for v in open_views}
        conn.execute(
            "INSERT INTO ItemTable VALUES ('workbench.panel.composerChatViewPane.abc', ?)", (json.dumps(views),)
        )
        conn.commit()
        conn.close()

    def keys(self):
        conn = self.connect()
        try:
            return {r[0] for r in conn.execute("SELECT key FROM cursorDiskKV")}
        finally:
            conn.close()

    def snapshot(self):
        conn = self.connect()
        try:
            kv = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT key, typeof(value), value FROM cursorDiskKV")}
            items = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM ItemTable")}
            headers = {r[0]: r for r in conn.execute("SELECT * FROM composerHeaders")}
            return kv, items, headers
        finally:
            conn.close()


def standard_world(name):
    world = FakeCursor(name)
    old = now_ms() - 60 * DAY_MS
    fresh = now_ms() - 1 * DAY_MS
    shared = world.add_blob(b"shared content")
    leaf = world.add_blob(b"leaf of old chat")
    old_root = world.add_blob(b"old chat state", children=[leaf])
    sub_blob = world.add_blob(b"subagent only")
    keep_blob = world.add_blob(b"kept chat content")
    orphan_child = world.add_blob(b"orphan child")
    orphan = world.add_blob(b"orphan parent", children=[orphan_child])
    lonely = world.add_blob(b"lonely orphan")
    world.add_chat(uid(1), old, blobs=[old_root, shared], name="old chat")
    world.add_chat(uid(2), old, blobs=[sub_blob], parent=uid(1), subagent=True, name="old subagent")
    world.add_chat(uid(3), fresh, blobs=[keep_blob, shared], name="fresh chat")
    world.add_chat(uid(4), old, name="pinned old chat")
    world.add_chat(uid(5), old, name="open old chat")
    world.add_chat(uid(6), old, header=False, name="hidden old chat")
    world.add_chat(uid(7), old, blobs=[], parent=uid(4), subagent=True, name="subagent of pinned")
    world.workspace("ws1", "/tmp/project-one", pinned=[uid(4)], open_views=[uid(5)])
    world.blobs = {
        "shared": shared, "leaf": leaf, "old_root": old_root, "sub": sub_blob, "keep": keep_blob,
        "orphan": orphan, "orphan_child": orphan_child, "lonely": lonely,
    }
    return world


def write_config(**values):
    from chat_hygiene import paths

    paths.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lines = [f"{k} = {v}" if isinstance(v, int) else f'{k} = "{v}"' for k, v in values.items()]
    paths.CONFIG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
