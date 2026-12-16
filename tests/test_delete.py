import json
import sqlite3
import threading
import time
import unittest

from helpers import SANDBOX, DAY_MS, now_ms, standard_world, uid

from chat_hygiene import cursordb, dbpurge
from chat_hygiene.cursordb import connect_rw


def plan_for(world, index_file):
    cursordb.build_index(world.db, index_file)
    index = cursordb.open_index(index_file)
    meta = cursordb.read_meta(index)
    flags = cursordb.protected_from_storage(world.db)
    plan = dbpurge.build_plan(index, ["chats", "blobs"], now_ms() - 30 * DAY_MS, meta["watermark"], flags)
    return index, meta, plan


class DeleteTests(unittest.TestCase):
    def setUp(self):
        self.world = standard_world(self.id().split(".")[-1])
        self.index_file = SANDBOX / f"{self.id()}.index.sqlite"

    def integrity(self):
        conn = self.world.connect()
        try:
            return conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()

    def test_deletes_old_chats_and_orphans_keeps_protected(self):
        index, meta, plan = plan_for(self.world, self.index_file)
        index.close()
        trash = SANDBOX / f"{self.id()}.trash.sqlite"
        quarantine = dbpurge.Quarantine(trash, self.world.db)
        deleter = dbpurge.LiveDeleter(self.world.db, quarantine, meta["watermark"], meta["watermark"], batch_rows=2)
        stats = deleter.run(plan, now_ms() - 30 * DAY_MS)
        deleter.close()
        quarantine.close()
        keys = self.world.keys()
        self.assertEqual(stats["chats"], 2)
        for gone in (uid(1), uid(2), uid(6)):
            self.assertFalse(any(gone in k for k in keys), gone)
        for kept in (uid(3), uid(4), uid(5), uid(7)):
            self.assertIn(f"composerData:{kept}", keys)
        blobs = self.world.blobs
        for name in ("orphan", "orphan_child", "lonely", "old_root", "leaf", "sub"):
            self.assertNotIn(f"agentKv:blob:{blobs[name]}", keys, name)
        for name in ("shared", "keep"):
            self.assertIn(f"agentKv:blob:{blobs[name]}", keys, name)
        self.assertEqual(self.integrity(), "ok")
        self.assertEqual(dbpurge.dangling_after(self.world.db, deleter.deleted_blobs, meta["watermark"]), set())

    def test_quarantine_round_trip(self):
        before_kv, before_items, before_headers = self.world.snapshot()
        index, meta, plan = plan_for(self.world, self.index_file)
        index.close()
        trash = SANDBOX / f"{self.id()}.trash.sqlite"
        quarantine = dbpurge.Quarantine(trash, self.world.db)
        deleter = dbpurge.LiveDeleter(self.world.db, quarantine, meta["watermark"], meta["watermark"])
        deleter.run(plan, now_ms() - 30 * DAY_MS)
        deleter.close()
        quarantine.close()
        self.assertLess(len(self.world.keys()), len(before_kv))
        dbpurge.restore_trash(self.world.db, trash)
        after_kv, after_items, after_headers = self.world.snapshot()
        self.assertEqual(after_kv, before_kv)
        self.assertEqual(after_items, before_items)
        self.assertEqual(after_headers, before_headers)

    def test_concurrent_writer_keeps_referenced_blobs(self):
        index, meta, plan = plan_for(self.world, self.index_file)
        index.close()
        lonely = self.world.blobs["lonely"]
        orphan = self.world.blobs["orphan"]
        stop = threading.Event()
        written = []

        def writer():
            conn = self.world.connect()
            n = 0
            try:
                while not stop.is_set():
                    n += 1
                    refs = [lonely] if n == 1 else []
                    conn.execute(
                        "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
                        (f"bubbleId:{uid(3)}:{uid(9000 + n)}", json.dumps({"text": "live", "refs": refs})),
                    )
                    written.append(self.world.add_blob(f"live blob {n}".encode(), conn=conn))
                    conn.commit()
                    time.sleep(0.002)
            finally:
                conn.close()

        thread = threading.Thread(target=writer)
        thread.start()
        time.sleep(0.05)
        try:
            deleter = dbpurge.LiveDeleter(self.world.db, None, meta["watermark"], meta["watermark"], batch_rows=1)
            deleter.run(plan, now_ms() - 30 * DAY_MS)
            deleter.close()
        finally:
            stop.set()
            thread.join()
        keys = self.world.keys()
        self.assertIn(f"agentKv:blob:{lonely}", keys)
        self.assertNotIn(f"agentKv:blob:{orphan}", keys)
        for digest in written:
            self.assertIn(f"agentKv:blob:{digest}", keys)
        for kept in (uid(3), uid(4), uid(5)):
            self.assertIn(f"composerData:{kept}", keys)
        self.assertEqual(self.integrity(), "ok")
        self.assertEqual(dbpurge.dangling_after(self.world.db, deleter.deleted_blobs, meta["watermark"]), set())

    def test_chat_written_during_run_is_kept(self):
        index, meta, plan = plan_for(self.world, self.index_file)
        index.close()
        self.world.put(f"bubbleId:{uid(1)}:{uid(7777)}", json.dumps({"text": "came back to life"}))
        deleter = dbpurge.LiveDeleter(self.world.db, None, meta["watermark"], meta["watermark"])
        stats = deleter.run(plan, now_ms() - 30 * DAY_MS)
        deleter.close()
        self.assertIn(f"composerData:{uid(1)}", self.world.keys())
        self.assertEqual(stats["skipped_chats"], 1)

    def test_reverted_chats_are_detected(self):
        self.assertEqual(dbpurge.reverted_chats(self.world.db, [uid(1), uid(99)]), [uid(1)])

    def test_blobs_kept_while_another_process_holds_the_file(self):
        index, meta, plan = plan_for(self.world, self.index_file)
        index.close()
        deleter = dbpurge.LiveDeleter(
            self.world.db, None, meta["watermark"], meta["watermark"], blob_guard=lambda: "Cursor has the database open"
        )
        stats = deleter.run(plan, now_ms() - 30 * DAY_MS)
        deleter.close()
        keys = self.world.keys()
        self.assertEqual(stats["chats"], 2)
        self.assertNotIn(f"composerData:{uid(1)}", keys)
        self.assertEqual(deleter.deleted_blobs, set())
        for name in ("orphan", "orphan_child", "lonely", "old_root", "leaf", "sub"):
            self.assertIn(f"agentKv:blob:{self.world.blobs[name]}", keys, name)
        self.assertEqual(deleter.blobs_held, "Cursor has the database open")

    def test_low_disk_stops_before_deleting(self):
        keys = self.world.keys()
        index, meta, plan = plan_for(self.world, self.index_file)
        index.close()
        deleter = dbpurge.LiveDeleter(self.world.db, None, meta["watermark"], meta["watermark"], disk_reserve=1 << 60)
        stats = deleter.run(plan, now_ms() - 30 * DAY_MS)
        deleter.close()
        self.assertEqual(self.world.keys(), keys)
        self.assertEqual(stats["chats"], 0)
        self.assertIn("free disk", deleter.stopped)

    def test_long_writes_leave_room_for_cursor(self):
        def slow_statements():
            for i in range(30):
                time.sleep(0.05)
                yield "INSERT OR IGNORE INTO cursorDiskKV (key, value) VALUES (?, ?)", (f"slow:{i}", "x")

        def restore_like():
            writer = connect_rw(self.world.db)
            try:
                dbpurge.write_in_short_transactions(writer, slow_statements())
            finally:
                writer.close()

        thread = threading.Thread(target=restore_like)
        thread.start()
        cursor_like = sqlite3.connect(str(self.world.db), timeout=1.0, isolation_level=None)
        failures = []
        n = 0
        try:
            while thread.is_alive():
                n += 1
                try:
                    cursor_like.execute("INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)", (f"cursor:{n}", "y"))
                except sqlite3.OperationalError as exc:
                    failures.append(str(exc))
                time.sleep(0.02)
        finally:
            thread.join()
            cursor_like.close()
        self.assertEqual(failures, [])
        self.assertIn("slow:29", self.world.keys())


if __name__ == "__main__":
    unittest.main()
