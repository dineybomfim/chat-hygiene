import copy
import json
import os
import shutil
import tempfile
from pathlib import Path

from . import cursordb, dbcommands, paths
from .archive import archive_targets, build_manifest, write_zip_with_manifest
from .chats import resolve_targets
from .common import human_bytes, load_config, load_state, md_cell, save_state, short_ref
from .ledger import Ledger


def database_only_chat(ref):
    db = paths.global_db_path()
    needle = str(ref).rstrip("…").rstrip(".")
    if not db.is_file() or len(needle) < 8:
        return None
    conn = cursordb.connect_ro(db, binary=True)
    try:
        prefix = f"composerData:{needle}"
        rows = conn.execute(
            "SELECT key, value FROM cursorDiskKV WHERE key >= ? AND key < ? LIMIT 3", (prefix, prefix + "~")
        ).fetchall()
    finally:
        conn.close()
    if len(rows) != 1:
        return None
    chat_id = cursordb.as_text(rows[0][0]).split(":", 1)[1]
    try:
        title = json.loads(cursordb.as_text(rows[0][1])).get("name") or "(database only)"
    except (ValueError, AttributeError):
        title = "(database only)"
    return {
        "tool": "cursor",
        "project": "database-only",
        "chat_id": chat_id,
        "path": paths.CURSOR_PROJECTS / "database-only" / chat_id,
        "jsonl_path": None,
        "folder_bytes": 0,
        "jsonl_bytes": 0,
        "messages": 0,
        "title": title,
    }


def select_targets(args, cwd, cfg):
    if args.top or args.rank or not args.chat_ids:
        return resolve_targets(args, cwd, cfg)
    targets = []
    for raw in args.chat_ids:
        single = copy.copy(args)
        single.chat_ids = [raw]
        try:
            targets.extend(resolve_targets(single, cwd, cfg))
        except SystemExit as exc:
            if not str(exc.code).startswith("chat not found"):
                raise
            chat = database_only_chat(raw)
            if chat is None:
                raise
            targets.append((0, chat))
    return targets


def database_footprint(chat):
    if chat.get("tool") != "cursor":
        return None
    db = paths.global_db_path()
    if not db.is_file() or cursordb.index_state(db)["state"] != "present":
        return None
    index = cursordb.open_index()
    try:
        rows = dbcommands.index_rows(index)
    finally:
        index.close()
    entry = rows.get(chat["chat_id"])
    if not entry:
        return {"rows": 0, "unique": 0, "subagents": 0}
    family = sum(r["row_bytes"] for r in rows.values() if r["root"] == entry["id"])
    return {"rows": family, "unique": entry["unique_bytes"], "subagents": entry["subagents"]}


def storage_marks(chat_ids):
    db = paths.global_db_path()
    if not db.is_file():
        return {}
    flags = cursordb.protected_from_storage(db)
    return {cid: sorted(flags[cid]) for cid in chat_ids if cid in flags}


def describe_target(rank_i, chat, marks):
    print(f"## {'Rank ' + str(rank_i) if rank_i else 'Database only'} - {md_cell(chat['title'])}")
    print(f"- ref: `{short_ref(chat['chat_id'])}` ({chat['tool']}, {chat['project']})")
    if Path(chat["path"]).exists():
        print(f"- files: `{Path(chat['path']).resolve()}` ({human_bytes(chat['folder_bytes'])})")
    else:
        print("- files: none (the transcript is already gone)")
    footprint = database_footprint(chat)
    if chat["tool"] != "cursor":
        print("- database: none for this tool")
    elif footprint is None:
        print("- database: size unknown (build the index with `chat-hygiene report --db`); its rows are deleted too")
    else:
        print(
            f"- database: {human_bytes(footprint['rows'])} of rows + {human_bytes(footprint['unique'])} of unique blobs"
            f", {footprint['subagents']} subagent(s)"
        )
    if marks:
        print(f"- in use: {', '.join(marks)} (skipped unless --force)")
    print()


def backup_paths(chat, cfg):
    backup_zip, _manifest, _summary = archive_targets(chat, cfg)
    backup_zip = backup_zip.with_name(backup_zip.stem + "-deleted.zip")
    return backup_zip, backup_zip.with_suffix(".manifest.json")


def write_backup(chat, cfg, part):
    backup_zip, manifest_path = backup_paths(chat, cfg)
    manifest = build_manifest(chat, backup_zip, "", manifest_path)
    manifest["summary_path"] = ""
    manifest["deleted"] = True
    extra = {}
    if part is not None:
        manifest["db"] = part["manifest"]
        extra[part["arcname"]] = part["file"]
    write_zip_with_manifest(chat["path"], backup_zip, manifest, extra)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return backup_zip


def remove_files(chat):
    linked = 0
    if chat["tool"] == "cursor":
        for linked_path, size in cursordb.chat_files(chat["chat_id"])["files"]:
            try:
                linked_path.unlink()
                linked += size
            except OSError:
                pass
    path = Path(chat["path"])
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()
    return chat["folder_bytes"], linked


def delete_one(chat, cfg, keep_backup, ledger):
    workdir = tempfile.mkdtemp(prefix="chat-hygiene-")
    try:
        part = dbcommands.archive_db_part(chat, workdir)
        if keep_backup:
            backup_zip = write_backup(chat, cfg, part)
            print(f"  undo copy: {backup_zip}")
        if part is not None:
            done, stats = dbcommands.delete_archived(part)
            if not done:
                print("  kept: Cursor wrote to this chat during the run, so nothing was removed")
                return False
            database_bytes = stats["chat_row_bytes"] + stats["chat_blob_bytes"]
            print(
                f"  database: deleted {stats['chat_rows']} rows and {stats['chat_blobs']} unique blobs "
                f"({human_bytes(database_bytes)}) from state.vscdb"
            )
            ledger.add("state.vscdb", purged=database_bytes, inside_db=database_bytes)
            if stats["blobs_held"]:
                pending = sum(size for _digest, size in part["group"]["blobs"])
                ledger.add("state.vscdb blobs", on_close=pending, note="removed when Cursor closes")
                print(f"  database: {human_bytes(pending)} of unique blobs stay until Cursor closes; a background wait removes them")
        freed, linked = remove_files(chat)
        print(f"  files: removed {human_bytes(freed)}" + (f" and {human_bytes(linked)} of linked tool output" if linked else ""))
        ledger.add("transcripts", purged=freed, disk_now=freed)
        if linked:
            ledger.add("tools", purged=linked, disk_now=linked)
        return True
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def refresh_index_for(targets):
    db = paths.global_db_path()
    if not db.is_file() or not any(chat["tool"] == "cursor" for _rank, chat in targets):
        return
    if not cursordb.db_info(db)["schema"]["ok"]:
        return
    print()
    print("Refreshing the chat index so subagents and blobs are found...")
    cursordb.refresh_index(db, callback=dbcommands.InlineProgress())


def cmd_delete(args):
    cfg = load_config()
    cwd = paths.expand(getattr(args, "path", None) or os.getcwd())
    targets = select_targets(args, cwd, cfg)
    if not targets:
        raise SystemExit("nothing selected")
    apply = bool(args.yes) and not args.dry_run
    keep_backup = not args.no_backup
    marks = storage_marks([chat["chat_id"] for _rank, chat in targets])
    print(f"# Delete ({'deleting' if apply else 'plan only, nothing deleted'})")
    print()
    print("- Removes each chat's transcript folder, its linked tool output and its rows in Cursor's state.vscdb.")
    print(f"- Undo copy: {'a zip per chat under the backup root (restore with `chat-hygiene expand --zip`)' if keep_backup else 'none (--no-backup)'}")
    print()
    for rank_i, chat in targets:
        describe_target(rank_i, chat, marks.get(chat["chat_id"]))
    total = sum(chat["folder_bytes"] for _rank, chat in targets)
    print(f"Selected {len(targets)} chat(s), {human_bytes(total)} of files.")
    if not apply:
        print()
        print("Nothing was deleted. Add `--yes` to delete for real" + ("" if keep_backup else " (no undo copy)") + ".")
        return
    refresh_index_for(targets)
    state = load_state()
    ledger = Ledger()
    deleted = 0
    skipped = 0
    print()
    for rank_i, chat in targets:
        in_use = marks.get(chat["chat_id"])
        print(f"delete `{short_ref(chat['chat_id'])}`")
        if in_use and not args.force:
            print(f"  skipped: {', '.join(in_use)} in Cursor; pass --force to delete it anyway")
            skipped += 1
            continue
        if not delete_one(chat, cfg, keep_backup, ledger):
            skipped += 1
            continue
        deleted += 1
        state["dismissed"].pop(f"{chat['tool']}:{chat['chat_id']}", None)
    save_state(state)
    print()
    print(ledger.render())
    print(f"Deleted {deleted} chat(s), skipped {skipped}.")
    if deleted:
        print("Reload the Cursor window to refresh the sidebar; `chat-hygiene report --db --refresh` updates the index.")
