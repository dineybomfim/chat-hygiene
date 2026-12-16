import os
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

from . import compact, cursordb, dbpurge, paths
from .chats import cursor_project_dir_for
from .common import (
    atomic_write_json,
    human_bytes,
    human_duration,
    load_config,
    pid_alive,
    read_json,
)
from .ledger import Ledger

BIN = Path(__file__).resolve().parent.parent.parent / "bin" / "chat-hygiene"
WORKER_FLAG = "__worker"
FINAL_STATES = ("done", "failed", "interrupted", "restored")
GUARD_INTERVAL_SECONDS = 5


class Run:
    def __init__(self, data):
        self.data = data
        self.last_save = 0.0

    @classmethod
    def create(cls, kind, spec):
        paths.ensure_dirs()
        run_id = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
        data = {
            "id": run_id,
            "kind": kind,
            "state": "queued",
            "pid": None,
            "created": time.time(),
            "started": None,
            "updated": time.time(),
            "finished": None,
            "spec": spec,
            "phases": [],
            "ledger": [],
            "messages": [],
            "error": None,
        }
        run = cls(data)
        run.save(force=True)
        return run

    @classmethod
    def load(cls, run_id):
        data = read_json(paths.RUNS_DIR / f"{run_id}.json")
        return cls(data) if data else None

    @property
    def id(self):
        return self.data["id"]

    @property
    def path(self):
        return paths.RUNS_DIR / f"{self.id}.json"

    def save(self, force=False):
        now = time.time()
        if not force and now - self.last_save < 1.0:
            return
        self.data["updated"] = now
        atomic_write_json(self.path, self.data)
        self.last_save = now

    def start(self):
        self.data["state"] = "running"
        self.data["pid"] = os.getpid()
        self.data["started"] = time.time()
        self.save(force=True)

    def current(self):
        phases = self.data["phases"]
        return phases[-1] if phases and phases[-1]["state"] == "running" else None

    def phase(self, name, note=""):
        cur = self.current()
        if cur and cur["name"] == name:
            return cur
        self.end_phase()
        entry = {
            "name": name, "state": "running", "started": time.time(), "finished": None,
            "done": 0, "total": None, "unit": "", "note": note, "rate": None, "eta": None,
        }
        self.data["phases"].append(entry)
        self.save(force=True)
        return entry

    def progress(self, name, done, total=None, unit="", note=""):
        entry = self.phase(name)
        entry["done"] = done
        entry["total"] = total
        entry["unit"] = unit
        if note:
            entry["note"] = note
        elapsed = time.time() - entry["started"]
        if done and elapsed > 2:
            entry["rate"] = done / elapsed
            if total:
                entry["eta"] = max(0.0, (total - done) / entry["rate"])
        self.save()

    def end_phase(self, state="done"):
        cur = self.current()
        if cur:
            cur["state"] = state
            cur["finished"] = time.time()
            cur["eta"] = 0 if state == "done" else cur.get("eta")

    def log(self, message):
        self.data["messages"].append({"at": time.time(), "text": message})
        self.data["messages"] = self.data["messages"][-80:]
        self.save(force=True)

    def set_ledger(self, ledger):
        self.data["ledger"] = ledger.to_list()
        self.save(force=True)

    def finish(self, state="done", error=None):
        self.end_phase("done" if state == "done" else state)
        self.data["state"] = state
        self.data["finished"] = time.time()
        if error:
            self.data["error"] = error
        self.save(force=True)


def all_runs():
    if not paths.RUNS_DIR.is_dir():
        return []
    runs = []
    for item in sorted(paths.RUNS_DIR.glob("*.json")):
        data = read_json(item)
        if data and data.get("id"):
            runs.append(Run(data))
    runs.sort(key=lambda r: r.data.get("created") or 0)
    return runs


def reconcile_runs():
    for run in all_runs():
        if run.data["state"] in ("running", "queued", "waiting") and not pid_alive(run.data.get("pid")):
            if run.data["state"] == "queued" and time.time() - (run.data.get("created") or 0) < 30:
                continue
            run.data["state"] = "interrupted"
            run.data["finished"] = run.data.get("finished") or time.time()
            run.save(force=True)


def lock_file(name):
    return paths.LOCKS_DIR / f"{name}.lock"


def lock_holder(name):
    data = read_json(lock_file(name))
    if data and pid_alive(data.get("pid")):
        return data
    return None


def acquire_lock(name, run_id, pid=None):
    paths.ensure_dirs()
    holder = lock_holder(name)
    if holder and holder.get("run") != run_id:
        return False
    atomic_write_json(lock_file(name), {"pid": pid or os.getpid(), "run": run_id, "at": time.time()})
    return True


def release_lock(name, run_id):
    data = read_json(lock_file(name))
    if data and data.get("run") == run_id and lock_file(name).exists():
        lock_file(name).unlink()


def spawn(run, lock_name=None):
    paths.ensure_dirs()
    log_path = paths.RUNS_DIR / f"{run.id}.log"
    env = dict(os.environ)
    env["CHAT_HYGIENE_DETACHED"] = "1"
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            [sys.executable, str(BIN), WORKER_FLAG, run.id],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
            cwd=str(paths.HOME),
            env=env,
        )
    run.data["pid"] = proc.pid
    run.save(force=True)
    if lock_name:
        acquire_lock(lock_name, run.id, proc.pid)
    return proc.pid


def notify(title, message):
    if os.environ.get("CHAT_HYGIENE_NO_NOTIFY"):
        return
    try:
        if sys.platform == "darwin" and shutil.which("osascript"):
            safe_title = title.replace('"', "'")
            safe_message = message.replace('"', "'")
            subprocess.run(
                ["osascript", "-e", f'display notification "{safe_message}" with title "{safe_title}"'],
                capture_output=True,
                timeout=10,
            )
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def latest_run(kind=None):
    runs = [r for r in all_runs() if kind is None or r.data["kind"] == kind]
    return runs[-1] if runs else None


def previous_purged_chats():
    for run in reversed(all_runs()):
        if run.data["kind"] == "purge" and run.data["state"] == "done" and run.data.get("purged_chats"):
            return run.data["purged_chats"]
    return []


def workspace_filter_for(path):
    if not path:
        return None, None
    target = str(paths.expand(path))
    ids = {wid for wid, folder in cursordb.workspace_folders().items() if str(Path(folder).resolve()) == target}
    project = cursor_project_dir_for(paths.expand(path))
    chat_ids = set()
    if project and (project / "agent-transcripts").is_dir():
        chat_ids = {p.name for p in (project / "agent-transcripts").iterdir() if p.is_dir()}
    return ids, chat_ids


def run_job(run_id):
    run = Run.load(run_id)
    if run is None:
        return 1
    run.start()
    lock_name = "compact" if run.data["kind"] == "compact-wait" else "purge"
    acquire_lock(lock_name, run.id)
    try:
        if run.data["kind"] == "purge":
            purge_job(run)
        elif run.data["kind"] == "index":
            index_job(run)
        elif run.data["kind"] == "compact-wait":
            compact_wait_job(run)
        if run.data["state"] == "running":
            run.finish("done")
        return 0
    except Exception as exc:
        run.log(traceback.format_exc())
        run.finish("failed", error=f"{type(exc).__name__}: {exc}")
        notify("chat-hygiene", f"{run.data['kind']} failed: {exc}")
        return 1
    finally:
        release_lock(lock_name, run.id)


def index_job(run):
    db = paths.global_db_path()
    run.phase("index", "building the chat index")
    outcome = cursordb.refresh_index(db, callback=run.progress)
    run.log(f"index {outcome}")
    run.finish("done")
    if os.environ.get("CHAT_HYGIENE_DETACHED"):
        notify("chat-hygiene", "Chat index ready: run chat-hygiene report --db")


def db_scopes(spec):
    return [s for s in spec.get("scopes", []) if s in ("chats", "blobs")]


def purge_job(run):
    cfg = load_config()
    spec = run.data["spec"]
    db = Path(spec.get("db") or paths.global_db_path())
    ledger = Ledger(run.data.get("ledger"))
    dry_run = bool(spec.get("dry_run"))
    if not dry_run:
        for name, size in dbpurge.expire_trash(cfg["db_trash_days"]):
            ledger.add("quarantine expired", disk_now=size)
            run.log(f"expired quarantine {name} ({human_bytes(size)})")
        verified = compact.verify_swap(db)
        if verified and verified.get("state") == "verified":
            ledger.add("previous state.vscdb copy", disk_now=verified["freed"])
            run.log("the compacted database is healthy; removed the previous copy")
        elif verified and verified.get("state") == "unhealthy":
            run.log(f"compacted database check failed: {verified['reason']}; previous copy kept at {verified['backup']}")
    run.set_ledger(ledger)
    scopes = db_scopes(spec)
    if not scopes:
        return
    if not db.is_file():
        run.log(f"no Cursor database at {db}; database scopes skipped")
        return
    conn = cursordb.connect_ro(db)
    try:
        status = cursordb.schema_status(conn)
    finally:
        conn.close()
    if not status["ok"]:
        run.log(f"unknown database layout ({status['reason']}); database scopes skipped, nothing guessed")
        return
    back = dbpurge.reverted_chats(db, previous_purged_chats()) if not dry_run else []
    if back:
        run.log(f"{len(back)} purged chat(s) came back (Cursor rewrote them while loaded); retrying them now")
        run.data["reverted"] = back
    run.phase("index", "reading the database snapshot")
    outcome = cursordb.refresh_index(db, callback=run.progress)
    run.log(f"index {outcome}")
    grace = max(0, int(cfg["blob_grace_minutes"])) * 60
    index = cursordb.open_index()
    try:
        meta = cursordb.read_meta(index)
        settled = cursordb.settled_watermark(index, grace)
        if dry_run:
            settled = meta["watermark"]
        elif "blobs" in scopes and settled is None:
            wait_until = cursordb.next_settle_time(index, grace) or time.time()
            index.close()
            index = None
            wait_for(run, wait_until, f"letting Cursor finish writing ({grace // 60} min grace for new blobs)")
            cursordb.refresh_index(db, callback=run.progress)
            index = cursordb.open_index()
            meta = cursordb.read_meta(index)
            settled = cursordb.settled_watermark(index, grace)
        if not dry_run and "blobs" in scopes and settled is not None and settled < meta["watermark"]:
            run.log(f"blobs written in the last {grace // 60} min are kept until the next run")
        cutoff_ms = int(spec["cutoff"] * 1000)
        flags = cursordb.protected_from_storage(db)
        ws_ids, project_ids = workspace_filter_for(spec.get("path"))
        run.phase("plan", "choosing what to delete")
        plan = dbpurge.build_plan(index, scopes, cutoff_ms, settled, flags, ws_ids, project_ids)
        if spec.get("path") and "blobs" in scopes:
            run.log("orphan blobs belong to no project; --path skips the blobs scope")
        if plan["skipped"]:
            parts = ", ".join(f"{n} {k}" for k, n in sorted(plan["skipped"].items()))
            run.log(f"chats kept: {parts}")
        before = dbpurge.measure(db)
        read_rate = meta.get("read_rate") or None
        if dry_run:
            if plan["orphans"] and compact.holders(db, exclude_self=True):
                run.log("Cursor has the database open: blobs would be deleted the next time Cursor is closed")
            forecast(run, ledger, plan, before, read_rate, cfg)
            return
        execute(run, ledger, plan, db, index, meta, settled, cutoff_ms, before, read_rate, cfg)
    finally:
        if index is not None:
            index.close()


def wait_for(run, until, note):
    run.data["state"] = "waiting"
    run.phase("settle", note)
    total = max(1, int(until - time.time()))
    while time.time() < until:
        remaining = until - time.time()
        run.progress("settle", total - int(remaining), total, "s", note)
        time.sleep(min(5, max(0.1, remaining)))
    run.data["state"] = "running"
    run.end_phase()
    run.save(force=True)


def plan_rows(ledger, plan, purged_override=None):
    stats = purged_override or {}
    groups = len(plan["groups"])
    if groups or "chats" in stats:
        count = stats.get("chats", groups)
        ledger.add(f"chat rows ({count} chats)", purged=stats.get("chat_row_bytes", plan["chat_row_bytes"]))
        ledger.add("chat blobs", purged=stats.get("chat_blob_bytes", plan["chat_blob_bytes"]))
    if plan["orphans"] or "orphans" in stats:
        count = stats.get("orphans", len(plan["orphans"]))
        ledger.add(f"orphan blobs ({count:,})", purged=stats.get("orphan_bytes", plan["orphan_bytes"]))


def forecast(run, ledger, plan, before, read_rate, cfg):
    plan_rows(ledger, plan)
    purged = plan["chat_row_bytes"] + plan["chat_blob_bytes"] + plan["orphan_bytes"]
    if before["auto_vacuum"] == 2:
        ledger.set("state.vscdb", purged=None, disk_now=purged, inside_db=None, on_close=None, note="")
    else:
        reclaim = before["free_inside"] + purged
        seconds = (before["live_bytes"] - purged) / read_rate if read_rate else None
        ledger.set(
            "state.vscdb", purged=None, disk_now=None, inside_db=purged, on_close=reclaim,
            note=f"~{human_duration(seconds)}" if seconds else "",
        )
    if cfg["db_trash_days"] > 0 and purged:
        ledger.set(
            "quarantine (zlib)", purged=None, disk_now=-int(purged / 3.5), inside_db=None, on_close=None,
            note=f"kept {cfg['db_trash_days']} days",
        )
    run.set_ledger(ledger)
    run.log("dry run: nothing was deleted")


def blobs_pending_path():
    return paths.SHARE / "blobs-pending.json"


def mark_blobs_pending(db, reason):
    atomic_write_json(blobs_pending_path(), {"db": str(db), "since": time.time(), "reason": reason})


def blobs_pending():
    return read_json(blobs_pending_path(), None)


def clear_blobs_pending():
    if blobs_pending_path().exists():
        blobs_pending_path().unlink()


def other_holder_guard(db):
    checked = [0.0]

    def guard():
        now = time.monotonic()
        if now - checked[0] < GUARD_INTERVAL_SECONDS:
            return None
        checked[0] = now
        return "Cursor has the database open" if compact.holders(db, exclude_self=True) else None

    return guard


def disk_shortfall(db, plan, trash_days):
    undo = plan["chat_row_bytes"] / 3 if trash_days > 0 else 0
    needed = int(undo + dbpurge.DISK_RESERVE_BYTES)
    free = shutil.disk_usage(str(db.parent)).free
    return needed - free if free < needed else 0


def execute(run, ledger, plan, db, index, meta, settled, cutoff_ms, before, read_rate, cfg):
    trash_days = int(cfg["db_trash_days"])
    short = disk_shortfall(db, plan, trash_days)
    if short:
        run.finish("failed", error=f"not enough free disk: {human_bytes(short)} more is needed; nothing was deleted")
        return
    quarantine = dbpurge.Quarantine(paths.TRASH_DIR / f"{run.id}.sqlite", db) if trash_days > 0 else None
    quarantine_orphans = quarantine is not None and dbpurge.quarantine_affordable(
        paths.TRASH_DIR, plan["orphan_bytes"]
    )
    if quarantine is not None and plan["orphans"] and not quarantine_orphans:
        run.log("not enough free disk for an undo copy of orphan blobs; they are deleted without one (chats keep theirs)")
    total = plan["chat_row_bytes"] + plan["chat_blob_bytes"] + plan["orphan_bytes"]
    run.phase("delete", "deleting in small batches while Cursor keeps running")

    def report(stats):
        run.progress("delete", stats["done_bytes"], total, "bytes")

    deleter = dbpurge.LiveDeleter(
        db, quarantine, meta["watermark"], settled if settled is not None else 0,
        batch_rows=cfg["db_batch_rows"], progress=report, quarantine_orphans=quarantine_orphans,
        blob_guard=other_holder_guard(db),
    )
    try:
        stats = deleter.run(plan, cutoff_ms)
    finally:
        deleter.close()
    if deleter.stopped:
        run.log(f"stopped early: {deleter.stopped}; the next run continues")
    if deleter.blobs_held and (plan["orphans"] or any(g["blobs"] for g in plan["groups"])):
        mark_blobs_pending(db, deleter.blobs_held)
        run.log(
            f"blobs kept: {deleter.blobs_held} and can still reuse them; "
            "they are deleted the next time Cursor is closed"
        )
        ensure_waiter()
    elif "blobs" in run.data["spec"].get("scopes", []) and not deleter.stopped:
        clear_blobs_pending()
    run.data["purged_chats"] = [m for g in plan["groups"] for m in g["members"] if f"composerData:{m}" in deleter.deleted_keys]
    if stats["skipped_chats"] or stats["skipped_blobs"]:
        run.log(
            f"kept at the last moment: {stats['skipped_chats']} chat(s) and {stats['skipped_blobs']} blob(s) "
            "that Cursor touched during the run"
        )
    run.phase("verify", "checking that nothing points at a deleted blob")
    dangling = dbpurge.dangling_after(db, deleter.deleted_blobs, meta["watermark"])
    if dangling:
        if quarantine is not None:
            quarantine.close()
            restored = dbpurge.restore_trash(db, quarantine.path)
            run.log(f"{len(dangling)} new reference(s) to deleted blobs; restored the whole run ({restored} rows)")
        else:
            run.log(f"{len(dangling)} new reference(s) to deleted blobs and no undo copy was kept")
        run.finish("restored")
        notify("chat-hygiene", "Database purge was undone: Cursor referenced deleted data.")
        return
    forget_deleted(index, deleter, plan)
    remove_chat_files(ledger, run.data["purged_chats"])
    after = dbpurge.measure(db)
    plan_rows(ledger, plan, stats)
    inside = max(0, (after["freelist"] - before["freelist"]) * after["page_size"])
    ledger.set("state.vscdb", purged=None, disk_now=None, inside_db=inside, on_close=None, note="")
    run.set_ledger(ledger)
    compaction(run, ledger, db, after, read_rate)
    if quarantine is not None:
        quarantine.close()
        expires = datetime.fromtimestamp(time.time() + trash_days * 86400).strftime("%Y-%m-%d")
        ledger.set(
            "quarantine (zlib)", purged=None, disk_now=-quarantine.size(), inside_db=None, on_close=None,
            note=f"expires {expires}",
        )
        run.data["trash"] = str(quarantine.path)
    run.set_ledger(ledger)
    run.finish("done")
    notify("chat-hygiene", "Database purge done: " + ledger.summary())


def remove_chat_files(ledger, chat_ids):
    if not chat_ids:
        return
    projects = [p for p in paths.CURSOR_PROJECTS.iterdir() if p.is_dir()] if paths.CURSOR_PROJECTS.is_dir() else []
    transcripts = 0
    linked = 0
    for chat_id in chat_ids:
        found = cursordb.chat_files(chat_id, projects)
        for path, size in found["files"]:
            try:
                path.unlink()
                linked += size
            except OSError:
                pass
        if found["transcript"] is not None:
            try:
                shutil.rmtree(found["transcript"])
                transcripts += found["transcript_bytes"]
            except OSError:
                pass
    if transcripts:
        ledger.add("transcripts", purged=transcripts, disk_now=transcripts)
    if linked:
        ledger.add("tools", purged=linked, disk_now=linked)


def forget_deleted(index, deleter, plan):
    deleted = list(deleter.deleted_blobs)
    index.execute("BEGIN")
    for start in range(0, len(deleted), 500):
        part = deleted[start:start + 500]
        marks = ",".join("?" for _ in part)
        index.execute(f"DELETE FROM blobs WHERE hash IN ({marks})", part)
        index.execute(f"DELETE FROM blob_owner WHERE hash IN ({marks})", part)
    for group in plan["groups"]:
        if any(f"composerData:{m}" in deleter.deleted_keys for m in group["members"]):
            for member in group["members"]:
                index.execute("DELETE FROM families WHERE chat = ?", (member,))
                index.execute("DELETE FROM chats WHERE id = ?", (member,))
            index.execute("DELETE FROM blob_owner WHERE owner = ?", (group["root"],))
            index.executemany(
                "UPDATE blobs SET owners = (SELECT count(*) FROM blob_owner o WHERE o.hash = blobs.hash) WHERE hash = ?",
                ((d,) for d, _s in group["blobs"] if d not in deleter.deleted_blobs),
            )
    cursordb.refresh_chat_totals(index)
    conn = cursordb.connect_ro(deleter.db)
    try:
        count = conn.execute("SELECT count(*) FROM cursorDiskKV").fetchone()[0]
    finally:
        conn.close()
    cursordb.set_meta(index, {"row_count": count})
    index.execute("COMMIT")


def compaction(run, ledger, db, after, read_rate):
    run.phase("compact", "returning space")
    if after["auto_vacuum"] == 2:
        result = compact.incremental_vacuum(db, run.progress)
        if result:
            final = dbpurge.measure(db)
            ledger.set(
                "state.vscdb", disk_now=result["freed"],
                inside_db=max(0, final["free_inside"]), on_close=None, note="",
            )
        return
    if not compact.holders(db):
        result = compact.convert(db, run.progress, read_rate)
        if result["state"] == "done":
            ledger.set("state.vscdb", disk_now=result["freed"], inside_db=None, on_close=None, note="")
            ledger.set("previous state.vscdb copy", disk_now=-compact.backup_usage(db), note="removed after the next check")
            return
        run.log(f"compaction postponed: {result.get('reason', result['state'])}")
    est = compact.estimate(db, read_rate) or {}
    compact.mark_pending(db, read_rate)
    ledger.set(
        "state.vscdb", on_close=est.get("reclaim"),
        note=f"~{human_duration(est.get('seconds'))}" if est.get("seconds") else "",
    )
    ensure_waiter()


def ensure_waiter():
    if os.environ.get("CHAT_HYGIENE_NO_WAITER"):
        return None
    if lock_holder("compact"):
        return None
    run = Run.create("compact-wait", {"db": str(paths.global_db_path())})
    return spawn(run, "compact")


def purge_blobs_while_closed(run, db):
    spec = {"scopes": ["blobs"], "cutoff": time.time(), "path": None, "dry_run": False, "db": str(db)}
    sub = Run.create("purge", spec)
    sub.start()
    try:
        purge_job(sub)
    except Exception as exc:
        sub.finish("failed", error=str(exc))
    if sub.data["state"] == "running":
        sub.finish("done")
    if sub.data["state"] != "done" or not compact.holders(db):
        clear_blobs_pending()
    run.log(f"blob cleanup while Cursor was closed: run {sub.data['id']} {sub.data['state']}")


def compact_wait_job(run):
    cfg = load_config()
    db = Path(run.data["spec"].get("db") or paths.global_db_path())
    deadline = time.time() + max(1, int(cfg["compact_wait_hours"])) * 3600
    run.data["state"] = "waiting"
    run.phase("wait", "waiting for Cursor to close to return the space to disk")
    while time.time() < deadline:
        pending = compact.pending_state()
        rebuild = bool(pending and pending.get("state") == "pending")
        if not rebuild and not blobs_pending():
            run.log("nothing pending")
            run.finish("done")
            return
        if blobs_pending() and not compact.holders(db):
            purge_blobs_while_closed(run, db)
            continue
        if rebuild and not compact.holders(db):
            run.data["state"] = "running"
            index = cursordb.open_index()
            rate = None
            if index is not None:
                rate = cursordb.read_meta(index).get("read_rate")
                index.close()
            result = compact.convert(db, run.progress, rate)
            if result["state"] == "done":
                ledger = Ledger()
                ledger.set("state.vscdb", disk_now=result["freed"])
                ledger.set("previous state.vscdb copy", disk_now=-compact.backup_usage(db), note="removed after the next check")
                run.set_ledger(ledger)
                run.finish("done")
                notify(
                    "chat-hygiene",
                    f"Disk space returned: state.vscdb {human_bytes(result['before'])} to {human_bytes(result['after'])}.",
                )
                return
            if result["state"] == "postponed":
                notify("chat-hygiene", "Rebuild postponed, nothing changed: " + result.get("reason", ""))
                run.log("rebuild postponed: " + result.get("reason", ""))
            elif result["state"] in ("failed", "missing"):
                run.finish("failed", error=result.get("reason", result["state"]))
                return
            run.data["state"] = "waiting"
            run.phase("wait", "waiting for Cursor to close")
        remaining = deadline - time.time()
        run.progress("wait", int(time.time() - run.data["started"]), None, "s")
        time.sleep(min(30, max(1, remaining)))
    run.log("stopped waiting; the scheduled job or chat-hygiene compact finishes it later")
    run.finish("done")


def render_phase(phase):
    done = phase.get("done") or 0
    total = phase.get("total")
    unit = phase.get("unit") or ""
    bits = [f"{phase['name']:<9}", f"{phase['state']:<8}"]
    if unit == "bytes":
        amount = lambda n: human_bytes(n)
        unit = ""
    else:
        amount = lambda n: f"{n:,}"
    if total:
        pct = 100.0 * done / total if total else 0
        bits.append(f"{pct:5.1f}%  {amount(done)}/{amount(total)} {unit}".rstrip())
    elif done:
        bits.append(f"{amount(done)} {unit}".rstrip())
    if phase["state"] == "running" and phase.get("eta") is not None:
        bits.append(f"~{human_duration(phase['eta'])} left")
    if phase["state"] != "running" and phase.get("finished"):
        bits.append(f"took {human_duration(phase['finished'] - phase['started'])}")
    if phase.get("note"):
        bits.append(f"- {phase['note']}")
    return "  ".join(bits)


def render_run(run):
    data = run.data
    lines = [f"Run {data['id']} ({data['kind']}): {data['state']}"]
    if data.get("started"):
        lines.append(f"Started {datetime.fromtimestamp(data['started']):%Y-%m-%d %H:%M:%S}")
    if data.get("finished"):
        lines.append(f"Finished {datetime.fromtimestamp(data['finished']):%Y-%m-%d %H:%M:%S}")
    spec = data.get("spec") or {}
    if spec.get("older_than"):
        lines.append(f"Older than {spec['older_than']}, scopes: {', '.join(spec.get('scopes', []))}"
                     + (" (dry run)" if spec.get("dry_run") else ""))
    if data["phases"]:
        lines.append("")
        lines.extend(render_phase(p) for p in data["phases"])
    ledger = Ledger(data.get("ledger"))
    if not ledger.is_empty():
        lines.append("")
        lines.append(ledger.render())
    pending = compact.pending_state()
    if pending and pending.get("state") == "pending":
        est = pending.get("estimate") or {}
        lines.append("")
        lines.append(
            f"Pending: {human_bytes(est.get('reclaim', 0))} goes back to disk the next time Cursor is closed"
            + (f" (about {human_duration(est.get('seconds'))})" if est.get("seconds") else "")
        )
    if data.get("messages"):
        lines.append("")
        for message in data["messages"][-8:]:
            lines.append(f"- {message['text'].strip().splitlines()[-1]}")
    if data.get("error"):
        lines.append("")
        lines.append(f"Error: {data['error']}")
    return "\n".join(lines)


def main_worker(argv):
    if len(argv) < 1:
        return 2
    return run_job(argv[0])
