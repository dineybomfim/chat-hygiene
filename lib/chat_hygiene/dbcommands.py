import os
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import compact, cursordb, dbpurge, paths, schedule, worker
from .chats import UUID_RE, collect_chats
from .common import human_bytes, human_duration, load_config, md_cell, set_config_value, short_ref
from .ledger import Ledger


class InlineProgress:
    def __init__(self, stream=None):
        self.stream = stream or sys.stderr
        self.last = 0.0
        self.started = {}

    def __call__(self, phase, done, total=None, unit="", note=""):
        now = time.time()
        self.started.setdefault(phase, now)
        if now - self.last < 2 and not (total and done >= total):
            return
        self.last = now
        text = f"{phase}: {done:,}"
        if total:
            text += f"/{total:,} {unit} ({100.0 * done / total:.0f}%)"
            elapsed = now - self.started[phase]
            if done and elapsed > 2:
                text += f", ~{human_duration((total - done) * elapsed / done)} left"
        elif unit:
            text += f" {unit}"
        print(text, file=self.stream, flush=True)


def ms_date(value):
    if not value:
        return "-"
    try:
        return datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "-"


def chat_flags(row, storage):
    flags = []
    marks = storage.get(row["id"], set())
    if "pinned" in marks:
        flags.append("pinned")
    if "open" in marks:
        flags.append("open")
    if row["archived"]:
        flags.append("archived")
    if not row["header"]:
        flags.append("hidden")
    if row["subagent"]:
        flags.append("subagent")
    return ", ".join(flags) or "-"


def index_rows(index):
    index.row_factory = sqlite3.Row
    rows = {}
    for row in index.execute(
        "SELECT c.*, coalesce(b.unique_count, 0) AS unique_count, coalesce(b.unique_bytes, 0) AS unique_bytes, "
        "coalesce(b.shared_count, 0) AS shared_count, coalesce(b.shared_bytes, 0) AS shared_bytes, "
        "(SELECT count(*) FROM chats s WHERE s.root = c.id AND s.id != c.id) AS subagents "
        "FROM chats c LEFT JOIN chat_blobs b ON b.owner = c.id"
    ):
        rows[row["id"]] = dict(row)
    index.row_factory = None
    return rows


def describe_index(meta):
    built = meta.get("refreshed_at") or meta.get("built_at")
    when = datetime.fromtimestamp(built).strftime("%Y-%m-%d %H:%M") if built else "?"
    return f"index refreshed {when}"


def report_db_columns(chats, args):
    db = paths.global_db_path()
    state = cursordb.index_state(db)
    if state["state"] != "present":
        print()
        print("- Database columns: no chat index yet. Build it with `chat-hygiene report --db`.")
        return None
    index = cursordb.open_index()
    try:
        rows = index_rows(index)
    finally:
        index.close()
    storage = cursordb.protected_from_storage(db)
    print()
    print(f"- Database columns from the {describe_index(state['meta'])}; `report --db --refresh` updates it.")
    return rows, storage


def ensure_index(args, db):
    state = cursordb.index_state(db)
    if state["state"] == "present" and not args.refresh:
        return True
    if state["state"] == "present" or args.wait:
        cursordb.refresh_index(db, callback=InlineProgress(), force_full=False)
        return True
    holder = worker.lock_holder("purge")
    if holder:
        print(f"A database job is already running (run {holder['run']}). Track it with `chat-hygiene status --watch`.")
        return False
    run = worker.Run.create("index", {"db": str(db)})
    worker.spawn(run, "purge")
    print(f"Building the chat index in the background (run {run.id}).")
    print("Track it with `chat-hygiene status --watch`; you get a notification when it is ready.")
    print("Or run `chat-hygiene report --db --wait` to build it in the foreground.")
    return False


def cmd_report_db(args):
    cfg = load_config()
    db = paths.global_db_path()
    print("# Cursor database")
    print()
    info = cursordb.db_info(db)
    if not info.get("exists"):
        print(f"No Cursor database at `{db}`.")
        return
    print(f"- File: `{db}`")
    print(f"- Size: {human_bytes(info['size'])} (+ {human_bytes(info['wal'])} write-ahead log)")
    print(
        f"- Pages: {info['page_count']:,} of {info['page_size']} bytes; "
        f"{human_bytes(info['free_inside'])} free inside (Cursor reuses it before the file grows)"
    )
    mode = {0: "none (the file only shrinks after a rebuild)", 1: "full", 2: "incremental (shrinks live)"}
    print(f"- auto_vacuum: {mode.get(info['auto_vacuum'], info['auto_vacuum'])}")
    pending = compact.pending_state()
    if pending and pending.get("state") == "pending":
        est = pending.get("estimate") or {}
        print(
            f"- Pending: {human_bytes(est.get('reclaim', 0))} goes back to disk the next time Cursor is closed"
            + (f" (about {human_duration(est.get('seconds'))})" if est.get("seconds") else "")
        )
    if not info["schema"]["ok"]:
        print(f"- Unknown layout ({info['schema']['reason']}); nothing is analysed or deleted.")
        return
    if not ensure_index(args, db):
        return
    index = cursordb.open_index()
    try:
        meta = cursordb.read_meta(index)
        chats = index_rows(index)
        families = index.execute(
            "SELECT family, sum(rows), sum(bytes) FROM families GROUP BY family ORDER BY 3 DESC"
        ).fetchall()
        unattributed = index.execute("SELECT family, rows, bytes FROM unattributed ORDER BY bytes DESC").fetchall()
        blob_total = index.execute("SELECT count(*), coalesce(sum(bytes), 0) FROM blobs").fetchone()
        orphans = index.execute("SELECT count(*), coalesce(sum(bytes), 0) FROM blobs WHERE owners = 0").fetchone()
        shared = index.execute("SELECT count(*), coalesce(sum(bytes), 0) FROM blobs WHERE owners > 1").fetchone()
    finally:
        index.close()
    storage = cursordb.protected_from_storage(db)
    print(f"- {describe_index(meta).capitalize()}, {meta.get('row_count', 0):,} rows")
    print()
    roots = [c for c in chats.values() if c["root"] == c["id"]]
    hidden = sum(1 for c in chats.values() if not c["header"])
    archived = sum(1 for c in chats.values() if c["archived"])
    subagents = sum(1 for c in chats.values() if c["subagent"] or c["root"] != c["id"])
    print(f"Chats: {len(chats):,} ({len(roots):,} top-level, {subagents:,} subagents, {archived:,} archived, {hidden:,} hidden)")
    print()
    print("| Kind | Rows | Size |")
    print("|---|---:|---:|")
    for family, rows, size in families:
        print(f"| chat {family} | {rows:,} | {human_bytes(size)} |")
    print(f"| agent blobs (all) | {blob_total[0]:,} | {human_bytes(blob_total[1])} |")
    print(f"| agent blobs, orphan (no chat uses them) | {orphans[0]:,} | {human_bytes(orphans[1])} |")
    print(f"| agent blobs, shared by several chats | {shared[0]:,} | {human_bytes(shared[1])} |")
    for family, rows, size in unattributed[:8]:
        print(f"| unattributed {family} (never deleted) | {rows:,} | {human_bytes(size)} |")
    print()
    top_n = len(roots) if args.all_rows else (getattr(args, "top", None) or cfg["top_n"])
    ranked = sorted(roots, key=lambda c: chat_total(c, chats), reverse=True)[:top_n]
    print(f"Top {len(ranked)} chats by database footprint (subagents rolled up):")
    print()
    print("| Rank | Chat | Updated | Rows | Unique blobs | Shared blobs | Total | Subagents | Flags | Ref |")
    print("|---:|---|---|---:|---:|---:|---:|---:|---|---|")
    for i, c in enumerate(ranked, 1):
        rows_bytes = sum(x["row_bytes"] for x in chats.values() if x["root"] == c["id"])
        print(
            f"| {i} | {md_cell(c['name'] or '(no name)')[:70]} | {ms_date(c['updated'])} | {human_bytes(rows_bytes)} | "
            f"{human_bytes(c['unique_bytes'])} | {human_bytes(c['shared_bytes'])} | {human_bytes(chat_total(c, chats))} | "
            f"{c['subagents']} | {chat_flags(c, storage)} | `{short_ref(c['id'])}` |"
        )
    print()
    print("Free the orphan blobs and old chats with `chat-hygiene purge --older-than 30d` (add `--dry-run` to preview).")


def chat_total(chat, chats):
    rows_bytes = sum(x["row_bytes"] for x in chats.values() if x["root"] == chat["id"])
    return rows_bytes + chat["unique_bytes"]


def resolve_db_chat(ref, chats):
    needle = str(ref).rstrip("…").rstrip(".")
    if needle in chats:
        return needle
    matches = [cid for cid in chats if cid.startswith(needle)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise SystemExit(f"ambiguous ref {ref!r}; matches: {', '.join(short_ref(m) for m in matches[:8])}")
    return None


def cmd_show(args):
    db = paths.global_db_path()
    chats = {}
    meta = {}
    if db.is_file() and cursordb.index_state(db)["state"] == "present":
        if args.refresh:
            cursordb.refresh_index(db, callback=InlineProgress())
        index = cursordb.open_index()
        try:
            meta = cursordb.read_meta(index)
            chats = index_rows(index)
            chat_id = resolve_db_chat(args.ref, chats)
            families = []
            blobs = (0, 0, 0, 0)
            if chat_id:
                root = chats[chat_id]["root"] or chat_id
                members = [c for c in chats if chats[c]["root"] == root] if root == chat_id else [chat_id]
                for member in members:
                    families.extend(
                        index.execute(
                            "SELECT chat, family, rows, bytes FROM families WHERE chat = ? ORDER BY bytes DESC", (member,)
                        ).fetchall()
                    )
                row = index.execute(
                    "SELECT unique_count, unique_bytes, shared_count, shared_bytes FROM chat_blobs WHERE owner = ?",
                    (root,),
                ).fetchone()
                blobs = row or blobs
        finally:
            index.close()
    else:
        chat_id = None
        families = []
        blobs = (0, 0, 0, 0)
    if chat_id is None:
        match = UUID_RE.fullmatch(str(args.ref))
        chat_id = args.ref if match else None
        if chat_id is None:
            pool = [c for c in collect_chats(Path.cwd(), all_projects=True) if c["tool"] == "cursor"]
            hits = [c["chat_id"] for c in pool if c["chat_id"].startswith(str(args.ref).rstrip("…"))]
            if len(hits) == 1:
                chat_id = hits[0]
            elif len(hits) > 1:
                raise SystemExit(f"ambiguous ref {args.ref!r}")
            else:
                raise SystemExit(f"chat not found: {args.ref}")
    chat = chats.get(chat_id, {})
    storage = cursordb.protected_from_storage(db) if db.is_file() else {}
    files = cursordb.chat_files(chat_id)
    print(f"# Chat `{chat_id}`")
    print()
    print(f"- Name: {chat.get('name') or '(unknown)'}")
    if chat:
        print(f"- Created: {ms_date(chat.get('created'))}  Updated: {ms_date(chat.get('updated'))}")
        print(f"- Flags: {chat_flags(chat, storage)}")
        if chat.get("parent"):
            print(f"- Parent chat: `{chat['parent']}`")
        subs = [c for c in chats.values() if c["root"] == chat_id and c["id"] != chat_id]
        if subs:
            print(f"- Subagents ({len(subs)}): " + ", ".join(f"`{short_ref(s['id'])}` {s['subagent_type'] or ''}".strip() for s in subs[:12]))
        print(f"- Data from the {describe_index(meta)}")
    else:
        print("- Not in the chat index (run `chat-hygiene report --db` to build it)")
    print()
    print("| Part | Rows / files | Size |")
    print("|---|---:|---:|")
    total = 0
    for member, family, rows, size in families:
        label = family if member == chat_id else f"{family} (subagent {short_ref(member)})"
        print(f"| database {label} | {rows:,} | {human_bytes(size)} |")
        total += size
    print(f"| blobs only this chat uses | {blobs[0]:,} | {human_bytes(blobs[1])} |")
    print(f"| blobs shared with other chats (not counted) | {blobs[2]:,} | {human_bytes(blobs[3])} |")
    total += blobs[1]
    if files["transcript"]:
        print(f"| transcript folder | 1 | {human_bytes(files['transcript_bytes'])} |")
        total += files["transcript_bytes"]
    linked = sum(size for _p, size in files["files"])
    if files["files"]:
        print(f"| linked tool outputs and assets | {len(files['files'])} | {human_bytes(linked)} |")
        total += linked
    print(f"| **total this chat frees** | | **{human_bytes(total)}** |")
    if args.verbose and files["files"]:
        print()
        for path, size in sorted(files["files"], key=lambda x: -x[1])[:50]:
            print(f"- {human_bytes(size)}  {path}")


def cmd_status(args):
    worker.reconcile_runs()
    if args.history:
        runs = worker.all_runs()
        if not runs:
            print("No runs yet.")
            return
        print("| Run | Kind | State | Started | Took | Purged | Disk now | Inside DB | On close |")
        print("|---|---|---|---|---:|---:|---:|---:|---:|")
        for run in runs[-40:]:
            d = run.data
            took = human_duration((d.get("finished") or time.time()) - (d.get("started") or d["created"]))
            totals = Ledger(d.get("ledger")).totals()
            cells = [human_bytes(totals[c]) if totals[c] is not None else "-" for c in ("purged", "disk_now", "inside_db", "on_close")]
            started = datetime.fromtimestamp(d.get("started") or d["created"]).strftime("%Y-%m-%d %H:%M")
            print(f"| {d['id']} | {d['kind']} | {d['state']} | {started} | {took} | " + " | ".join(cells) + " |")
        return
    while True:
        run = pick_run(args.run)
        if run is None:
            print("No runs yet. Start one with `chat-hygiene purge --older-than 30d`.")
            pending = compact.pending_state()
            if pending and pending.get("state") == "pending":
                print("A compaction is pending for the next time Cursor is closed.")
            return
        text = worker.render_run(run)
        if args.watch:
            sys.stdout.write("\033[2J\033[H")
        print(text)
        waiter = worker.lock_holder("compact")
        if waiter and waiter.get("run") != run.id:
            print()
            print(f"Waiting for Cursor to close to return space to disk (run {waiter['run']}).")
        if not args.watch or run.data["state"] in worker.FINAL_STATES:
            return
        time.sleep(2)
        sys.stdout.flush()


def pick_run(run_id):
    if run_id:
        run = worker.Run.load(run_id)
        if run is None:
            raise SystemExit(f"run not found: {run_id}")
        return run
    holder = worker.lock_holder("purge")
    if holder:
        run = worker.Run.load(holder["run"])
        if run:
            return run
    runs = [r for r in worker.all_runs() if r.data["kind"] != "compact-wait"]
    if runs:
        return runs[-1]
    return worker.latest_run()


def cmd_compact(args):
    db = paths.global_db_path()
    info = cursordb.db_info(db)
    if not info.get("exists"):
        raise SystemExit(f"no Cursor database at {db}")
    verified = compact.verify_swap(db)
    if verified:
        if verified["state"] == "verified":
            print(f"The compacted database is healthy; removed the previous copy ({human_bytes(verified['freed'])}).")
        else:
            print(f"Compacted database check failed: {verified['reason']}. Previous copy kept at {verified['backup']}.")
    index = cursordb.open_index()
    rate = None
    if index is not None:
        rate = cursordb.read_meta(index).get("read_rate")
        index.close()
    ledger = Ledger()
    if info["auto_vacuum"] == 2:
        result = compact.incremental_vacuum(db, InlineProgress())
        ledger.set("state.vscdb", disk_now=result["freed"] if result else 0)
        print(ledger.render())
        return
    if args.dry_run:
        est = compact.estimate(db, rate) or {}
        ledger.set("state.vscdb", on_close=est.get("reclaim"), note=f"~{human_duration(est.get('seconds'))}")
        print(ledger.render())
        print("Dry run: nothing changed.")
        return
    result = compact.convert(db, InlineProgress(), rate)
    if result["state"] == "done":
        ledger.set("state.vscdb", disk_now=result["freed"])
        ledger.set("previous state.vscdb copy", disk_now=-compact.backup_usage(db), note="removed after the next check")
        print(ledger.render())
        print(f"state.vscdb {human_bytes(result['before'])} to {human_bytes(result['after'])}; it shrinks live from now on.")
        return
    est = compact.estimate(db, rate) or {}
    ledger.set("state.vscdb", on_close=est.get("reclaim"), note=f"~{human_duration(est.get('seconds'))}" if est.get("seconds") else "")
    print(ledger.render())
    print(f"Compaction postponed: {result.get('reason', result['state'])}.")
    if args.no_wait:
        print("It runs the next time `chat-hygiene compact` or the scheduled job finds Cursor closed.")
        return
    started = worker.ensure_waiter()
    if started:
        print("It runs by itself the next time Cursor is closed; you get a notification. Nothing to do now.")
    else:
        print("A background job is already waiting for Cursor to close.")


def cmd_schedule(args):
    cfg = load_config()
    if args.action == "install":
        age = args.older_than or cfg["schedule_age"]
        every = args.every or cfg["schedule_interval"]
        result = schedule.install(age, every)
        if not result["ok"]:
            raise SystemExit(f"schedule install failed: {result['detail']}")
        set_config_value("schedule_age", age)
        set_config_value("schedule_interval", every)
        print(f"Scheduled: `chat-hygiene purge --older-than {age}` every {human_duration(result['seconds'])}.")
        print(f"- Job file: {result['where']}")
        print("- Each run also returns database space to disk when it finds Cursor closed.")
        print("- Remove with `chat-hygiene schedule remove`.")
        return
    if args.action == "remove":
        result = schedule.remove()
        print("Schedule removed." if result["removed"] else "No schedule was installed.")
        return
    result = schedule.status()
    if not result["installed"]:
        print("No schedule installed. Add one with `chat-hygiene schedule install`.")
        return
    print(f"Schedule installed at {result['where']} ({'active' if result['loaded'] else 'not loaded'}).")
    print(f"- Age: {cfg['schedule_age']}, interval: {cfg['schedule_interval']}")
    last = [r for r in worker.all_runs() if r.data["kind"] == "purge"]
    if last:
        print(f"- Last purge run: {last[-1].data['id']} ({last[-1].data['state']})")


def archive_db_part(chat, workdir):
    db = paths.global_db_path()
    if chat.get("tool") != "cursor" or not db.is_file():
        return None
    conn = cursordb.connect_ro(db)
    try:
        if not cursordb.schema_status(conn)["ok"]:
            return None
        watermark = conn.execute("SELECT coalesce(max(rowid), 0) FROM cursorDiskKV").fetchone()[0]
    finally:
        conn.close()
    chat_id = chat["chat_id"]
    index = cursordb.open_index() if cursordb.index_state(db)["state"] == "present" else None
    try:
        members = [chat_id]
        unique = []
        prefixes = []
        if index is not None:
            members = [r[0] for r in index.execute("SELECT id FROM chats WHERE root = ?", (chat_id,))] or [chat_id]
            for member in members:
                prefixes.extend(r[0] for r in index.execute("SELECT prefix FROM families WHERE chat = ?", (member,)))
            unique = dbpurge.group_unique_blobs(index, chat_id, watermark)
        if not prefixes:
            prefixes = dbpurge.discover_prefixes(db, members, index)
        rows, items, columns, headers = dbpurge.chat_rows_for_archive(db, prefixes, members)
        if not rows and not headers:
            return None
        blob_rows = dbpurge.reachable_blobs_for_rows(db, rows, index)
    finally:
        if index is not None:
            index.close()
    archive = Path(workdir) / "db.sqlite"
    store = dbpurge.Quarantine(archive, db)
    store.add_kv(rows)
    if items:
        store.add_kv(items, table="ItemTable")
    if blob_rows:
        store.add_kv(blob_rows)
    if headers:
        store.add_headers(columns, headers)
    store.close()
    for suffix in ("-wal", "-shm"):
        side = Path(str(archive) + suffix)
        if side.exists():
            side.unlink()
    return {
        "arcname": "db.sqlite",
        "file": archive,
        "manifest": {
            "file": "db.sqlite",
            "members": members,
            "prefixes": prefixes,
            "rows": len(rows),
            "blobs": len(blob_rows),
            "headers": len(headers),
        },
        "group": {
            "root": chat_id,
            "members": members,
            "headers": [h[0] if not isinstance(h[0], bytes) else h[0].decode() for h in headers],
            "prefixes": prefixes,
            "row_bytes": sum(len(cursordb.as_bytes(r[2])) for r in rows),
            "blobs": unique,
            "blob_bytes": sum(b[1] for b in unique),
        },
        "watermark": watermark,
    }


def delete_archived(part):
    db = paths.global_db_path()
    deleter = dbpurge.LiveDeleter(
        db, None, part["watermark"], part["watermark"], blob_guard=worker.other_holder_guard(db)
    )
    try:
        deleter.chat_ids = set(part["group"]["members"])
        deleter.targets = {d for d, _s in part["group"]["blobs"]}
        done = deleter.delete_group(part["group"], cutoff_ms=10 ** 15)
    finally:
        deleter.close()
    stats = dict(deleter.stats)
    stats["blobs_held"] = deleter.blobs_held
    if done and deleter.blobs_held and part["group"]["blobs"]:
        worker.mark_blobs_pending(db, deleter.blobs_held)
        worker.ensure_waiter()
    return done, stats


def compress_with_db(chat, summary_src, cfg, compress_one):
    workdir = tempfile.mkdtemp(prefix="chat-hygiene-")
    try:
        part = archive_db_part(chat, workdir)
        compress_one(chat, summary_src, cfg, part)
        if part is None:
            return
        done, stats = delete_archived(part)
        man = part["manifest"]
        if done:
            print(
                f"  database: archived {man['rows']} rows and {man['blobs']} blobs; deleted {stats['chat_rows']} rows "
                f"and {stats['chat_blobs']} unique blobs ({human_bytes(stats['chat_row_bytes'] + stats['chat_blob_bytes'])}) "
                "from state.vscdb"
            )
            if stats["blobs_held"]:
                print("  database: unique blobs kept while Cursor is open; they are removed when it closes")
        else:
            print("  database: archived, but Cursor wrote to this chat during the run; its rows were kept")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def restore_db_from_zip(zip_file, manifest):
    if not manifest or not manifest.get("db"):
        return None
    db = paths.global_db_path()
    arcname = manifest["db"].get("file", "db.sqlite")
    workdir = tempfile.mkdtemp(prefix="chat-hygiene-")
    try:
        with zipfile.ZipFile(zip_file, "r") as zf:
            if arcname not in zf.namelist():
                return None
            target = Path(workdir) / "db.sqlite"
            with zf.open(arcname) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
        restored = dbpurge.restore_trash(db, target)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    print(f"  database: restored {restored} rows into state.vscdb (reload the Cursor window to see the chat)")
    return restored


def restore_run(run_id):
    trash = paths.TRASH_DIR / f"{run_id}.sqlite"
    if not trash.is_file():
        raise SystemExit(f"no undo copy for run {run_id} (expired or quarantine disabled): {trash}")
    db = paths.global_db_path()
    restored = dbpurge.restore_trash(db, trash)
    print(f"Restored {restored} rows from run {run_id} into state.vscdb (existing rows were left as they are).")
    print("Reload the Cursor window to see restored chats.")
