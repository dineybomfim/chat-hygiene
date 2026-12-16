import unittest

from helpers import SANDBOX, standard_world, uid, now_ms, DAY_MS

from chat_hygiene import cursordb, dbpurge


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.world = standard_world(self.id().split(".")[-1])
        self.index_file = SANDBOX / f"{self.id()}.index.sqlite"
        cursordb.build_index(self.world.db, self.index_file)
        self.index = cursordb.open_index(self.index_file)

    def tearDown(self):
        self.index.close()

    def blob_owners(self, name):
        digest = bytes.fromhex(self.world.blobs[name])
        return self.index.execute("SELECT owners FROM blobs WHERE hash = ?", (digest,)).fetchone()[0]

    def test_chats_and_hidden_chat(self):
        chats = {r[0]: r for r in self.index.execute("SELECT id, header, updated, root FROM chats")}
        self.assertEqual(len(chats), 7)
        self.assertEqual(chats[uid(6)][1], 0)
        self.assertIsNotNone(chats[uid(6)][2])
        self.assertEqual(chats[uid(2)][3], uid(1))

    def test_families_are_attributed(self):
        families = {r[0] for r in self.index.execute("SELECT family FROM families WHERE chat = ?", (uid(1),))}
        self.assertEqual(families, {"composerData", "bubbleId", "checkpointId"})

    def test_blob_ownership(self):
        self.assertEqual(self.blob_owners("orphan"), 0)
        self.assertEqual(self.blob_owners("orphan_child"), 0)
        self.assertEqual(self.blob_owners("lonely"), 0)
        self.assertEqual(self.blob_owners("shared"), 2)
        self.assertEqual(self.blob_owners("leaf"), 1)
        self.assertEqual(self.blob_owners("sub"), 1)
        owner = self.index.execute(
            "SELECT owner FROM blob_owner WHERE hash = ?", (bytes.fromhex(self.world.blobs["sub"]),)
        ).fetchone()[0]
        self.assertEqual(owner, uid(1))

    def test_incremental_refresh_picks_up_new_rows(self):
        self.index.close()
        new_blob = self.world.add_blob(b"brand new")
        self.world.add_chat(uid(9), now_ms(), blobs=[new_blob, self.world.blobs["lonely"]], name="new chat")
        outcome = cursordb.refresh_index(self.world.db, self.index_file)
        self.assertEqual(outcome, "refreshed")
        self.index = cursordb.open_index(self.index_file)
        self.assertEqual(self.blob_owners("lonely"), 1)
        row = self.index.execute("SELECT owners FROM blobs WHERE hash = ?", (bytes.fromhex(new_blob),)).fetchone()
        self.assertEqual(row[0], 1)
        self.assertIsNotNone(self.index.execute("SELECT 1 FROM chats WHERE id = ?", (uid(9),)).fetchone())

    def test_plan_respects_protection(self):
        flags = cursordb.protected_from_storage(self.world.db)
        self.assertIn("pinned", flags[uid(4)])
        self.assertIn("open", flags[uid(5)])
        meta = cursordb.read_meta(self.index)
        cutoff = now_ms() - 30 * DAY_MS
        plan = dbpurge.build_plan(self.index, ["chats", "blobs"], cutoff, meta["watermark"], flags)
        roots = {g["root"] for g in plan["groups"]}
        self.assertEqual(roots, {uid(1), uid(6)})
        old_group = next(g for g in plan["groups"] if g["root"] == uid(1))
        self.assertEqual(set(old_group["members"]), {uid(1), uid(2)})
        unique = {d.hex() for d, _s in old_group["blobs"]}
        self.assertEqual(unique, {self.world.blobs[n] for n in ("old_root", "leaf", "sub")})
        orphans = {d.hex() for d, _s in plan["orphans"]}
        self.assertEqual(orphans, {self.world.blobs[n] for n in ("orphan", "orphan_child", "lonely")})
        self.assertGreaterEqual(plan["skipped"].get("pinned", 0), 1)
        self.assertGreaterEqual(plan["skipped"].get("recent", 0), 1)

    def test_schema_guard(self):
        import sqlite3

        bogus = SANDBOX / f"{self.id()}.bogus.sqlite"
        conn = sqlite3.connect(str(bogus))
        conn.execute("CREATE TABLE other (a, b)")
        conn.commit()
        conn.close()
        with self.assertRaises(cursordb.SchemaError):
            cursordb.build_index(bogus, SANDBOX / f"{self.id()}.bogus-index.sqlite")


if __name__ == "__main__":
    unittest.main()
