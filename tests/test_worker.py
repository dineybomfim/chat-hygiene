import io
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from helpers import DAY_MS, now_ms, standard_world, uid, write_config

from chat_hygiene import cli, compact, cursordb, dbpurge, paths, worker
from chat_hygiene.ledger import Ledger


def purge_spec(world, dry_run=False):
    return {
        "scopes": ["chats", "blobs"],
        "older_than": "30d",
        "cutoff": time.time() - 30 * 86400,
        "path": None,
        "dry_run": dry_run,
        "db": str(world.db),
    }


def run_inline(spec):
    run = worker.Run.create("purge", spec)
    run.start()
    worker.purge_job(run)
    if run.data["state"] == "running":
        run.finish("done")
    return run


def reset_state():
    for folder in (paths.INDEX_DIR, paths.RUNS_DIR, paths.LOCKS_DIR, paths.TRASH_DIR):
        if folder.is_dir():
            for item in folder.iterdir():
                if item.is_file():
                    item.unlink()
    compact.clear_pending()
    worker.clear_blobs_pending()


HOLDER_SCRIPT = (
    "import sqlite3, sys, time\n"
    "conn = sqlite3.connect(sys.argv[1])\n"
    "conn.execute('SELECT 1 FROM cursorDiskKV LIMIT 1').fetchone()\n"
    "print('ready', flush=True)\n"
    "time.sleep(120)\n"
)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        reset_state()
        write_config(blob_grace_minutes=0, db_trash_days=7, db_batch_rows=2)
        self.world = standard_world(self.id().split(".")[-1])

    def test_purge_job_ledger_and_compaction(self):
        run = run_inline(purge_spec(self.world))
        self.assertEqual(run.data["state"], "done", run.data.get("error"))
        ledger = Ledger(run.data["ledger"])
        locations = [r["location"] for r in ledger.rows]
        self.assertIn("chat rows (2 chats)", locations)
        self.assertIn("orphan blobs (3)", locations)
        self.assertLess(ledger.find("quarantine (zlib)")["disk_now"], 0)
        totals = ledger.totals()
        self.assertEqual(totals["purged"], sum(r["purged"] or 0 for r in ledger.rows))
        self.assertEqual(totals["disk_now"], sum(r["disk_now"] or 0 for r in ledger.rows))
        self.assertEqual(cursordb.db_info(self.world.db)["auto_vacuum"], 2)
        self.assertIsNotNone(ledger.find("state.vscdb")["disk_now"])
        self.assertTrue(Path(run.data["trash"]).is_file())

    def test_inside_db_matches_freelist_when_cursor_holds_the_file(self):
        holder = sqlite3.connect(str(self.world.db))
        holder.execute("SELECT 1 FROM cursorDiskKV LIMIT 1").fetchone()
        try:
            before = dbpurge.measure(self.world.db)
            run = run_inline(purge_spec(self.world))
            after = dbpurge.measure(self.world.db)
        finally:
            holder.close()
        row = Ledger(run.data["ledger"]).find("state.vscdb")
        self.assertEqual(row["inside_db"], (after["freelist"] - before["freelist"]) * after["page_size"])
        self.assertIsNotNone(row["on_close"])
        self.assertEqual(compact.pending_state()["state"], "pending")

    def test_blobs_wait_for_cursor_to_close(self):
        holder = subprocess.Popen(
            [sys.executable, "-c", HOLDER_SCRIPT, str(self.world.db)], stdout=subprocess.PIPE, text=True
        )
        try:
            self.assertEqual(holder.stdout.readline().strip(), "ready")
            run = run_inline(purge_spec(self.world))
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
        self.assertEqual(run.data["state"], "done", run.data.get("error"))
        keys = self.world.keys()
        self.assertNotIn(f"composerData:{uid(1)}", keys)
        for name in ("orphan", "lonely", "old_root", "sub"):
            self.assertIn(f"agentKv:blob:{self.world.blobs[name]}", keys, name)
        self.assertIsNotNone(worker.blobs_pending())
        closed = worker.Run.create("compact-wait", {"db": str(self.world.db)})
        closed.start()
        worker.purge_blobs_while_closed(closed, self.world.db)
        keys = self.world.keys()
        for name in ("orphan", "lonely", "old_root", "sub"):
            self.assertNotIn(f"agentKv:blob:{self.world.blobs[name]}", keys, name)
        self.assertIn(f"agentKv:blob:{self.world.blobs['keep']}", keys)
        self.assertIsNone(worker.blobs_pending())

    def test_dry_run_changes_nothing(self):
        keys = self.world.keys()
        run = run_inline(purge_spec(self.world, dry_run=True))
        self.assertEqual(self.world.keys(), keys)
        ledger = Ledger(run.data["ledger"])
        self.assertIsNotNone(ledger.find("orphan blobs (3)"))

    def test_second_purge_attaches(self):
        worker.acquire_lock("purge", "running-run", pid=os.getpid())
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["purge", "--older-than", "30d", "--scope", "blobs"])
        worker.release_lock("purge", "running-run")
        self.assertIn("already running", out.getvalue())
        self.assertEqual(len([r for r in worker.all_runs() if r.data["kind"] == "purge"]), 0)

    def test_killed_worker_is_marked_and_rerun_deletes_nothing_twice(self):
        dead = subprocess.Popen(["true"])
        dead.wait()
        ghost = worker.Run.create("purge", purge_spec(self.world))
        ghost.data["state"] = "running"
        ghost.data["pid"] = dead.pid
        ghost.save(force=True)
        worker.reconcile_runs()
        self.assertEqual(worker.Run.load(ghost.id).data["state"], "interrupted")
        first = run_inline(purge_spec(self.world))
        second = run_inline(purge_spec(self.world))
        self.assertEqual(first.data["state"], "done")
        self.assertEqual(second.data["state"], "done")
        self.assertIsNone(Ledger(second.data["ledger"]).find("chat rows (2 chats)"))
        self.assertIn(f"composerData:{uid(3)}", self.world.keys())

    def test_status_reads_a_journal_mid_run(self):
        run = worker.Run.create("purge", purge_spec(self.world))
        run.start()
        run.phase("delete")
        run.data["phases"][-1]["started"] -= 10
        run.progress("delete", 500, 2000, "items")
        run.save(force=True)
        text = worker.render_run(worker.Run.load(run.id))
        self.assertIn("delete", text)
        self.assertIn("25.0%", text)
        self.assertIn("left", text)

    def test_detached_worker_finishes(self):
        run = worker.Run.create("purge", purge_spec(self.world, dry_run=True))
        worker.spawn(run, "purge")
        deadline = time.time() + 60
        while time.time() < deadline:
            state = worker.Run.load(run.id).data["state"]
            if state in worker.FINAL_STATES:
                break
            time.sleep(0.2)
        loaded = worker.Run.load(run.id)
        self.assertEqual(loaded.data["state"], "done", loaded.data.get("error"))
        self.assertIsNone(worker.lock_holder("purge"))


class LedgerTests(unittest.TestCase):
    def test_totals_and_render(self):
        ledger = Ledger()
        ledger.add("transcripts", purged=100, disk_now=100)
        ledger.add("orphan blobs (2)", purged=900)
        ledger.set("state.vscdb", inside_db=900, on_close=800, note="~1 min")
        ledger.set("quarantine (zlib)", disk_now=-250, note="expires 2099-01-01")
        totals = ledger.totals()
        self.assertEqual(totals, {"purged": 1000, "disk_now": -150, "inside_db": 900, "on_close": 800})
        text = ledger.render()
        self.assertIn("On disk now", text)
        self.assertIn("expires 2099-01-01", text)

    def test_file_purge_matches_lstat(self):
        reset_state()
        project = paths.CURSOR_PROJECTS / "proj" / "agent-transcripts" / uid(42)
        project.mkdir(parents=True, exist_ok=True)
        files = []
        for i in range(3):
            f = project / f"part{i}.jsonl"
            f.write_bytes(b"z" * (1000 * (i + 1)))
            os.utime(f, (time.time() - 90 * 86400, time.time() - 90 * 86400))
            files.append(f)
        expected = sum(f.lstat().st_size for f in files)
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["purge", "--older-than", "30d", "--scope", "transcripts"])
        self.assertFalse(project.exists())
        self.assertIn("transcripts", out.getvalue())
        from chat_hygiene.common import human_bytes

        self.assertIn(human_bytes(expected), out.getvalue())


if __name__ == "__main__":
    unittest.main()
