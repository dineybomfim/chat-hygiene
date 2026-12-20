import argparse
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path

from . import paths
from .archive import compress_one, expand_zip, print_snip, archive_targets, resolve_summary_file
from .chats import (
    collect_chats,
    is_dismissed,
    over_threshold,
    ranked_chats,
    ref_md_link,
    resolve_targets,
    title_md_link,
)
from .common import (
    approx_tokens,
    human_bytes,
    load_config,
    load_state,
    md_cell,
    parse_age,
    save_state,
    short_ref,
)
from . import dbcommands, worker
from .dbcommands import InlineProgress
from .delete import cmd_delete
from .files import FILE_SCOPES, LEDGER_NAMES, delete_units, purge_projects
from .ledger import Ledger

DB_SCOPES = {"chats": "chat rows and blobs", "blobs": "orphan blobs"}


def db_cells(chat, db_view):
    if db_view is None:
        return ""
    rows, storage = db_view
    entry = rows.get(chat["chat_id"]) if chat.get("tool") == "cursor" else None
    if not entry:
        return " - | - | - | - | - | - |"
    is_root = entry["root"] == entry["id"]
    family_bytes = sum(r["row_bytes"] for r in rows.values() if r["root"] == entry["id"]) if is_root else entry["row_bytes"]
    unique = entry["unique_bytes"] if is_root else 0
    shared = entry["shared_bytes"] if is_root else 0
    total = family_bytes + unique + chat["folder_bytes"]
    return (
        f" {human_bytes(family_bytes)} | {human_bytes(unique)} | {human_bytes(shared)} | **{human_bytes(total)}** | "
        f"{entry['subagents']} | {dbcommands.ms_date(entry['updated'])} {dbcommands.chat_flags(entry, storage)} |"
    )


def cmd_report(args):
    if args.db:
        dbcommands.cmd_report_db(args)
        return
    cfg = load_config()
    cwd = paths.expand(args.path or os.getcwd())
    chats = ranked_chats(cwd, all_projects=args.all)
    top_n = args.top or cfg["top_n"]
    print("# Chat hygiene report")
    print()
    print(f"- Scope: `{'all projects' if args.all else cwd}`")
    print(f"- Chats found: {len(chats)}")
    print(
        f"- Threshold: folder ≥ {human_bytes(cfg['folder_threshold_bytes'])} "
        f"OR jsonl ≥ {human_bytes(cfg['jsonl_threshold_bytes'])}"
    )
    db_view = dbcommands.report_db_columns(chats, args)
    print()
    if db_view is None:
        print("| Rank | Title | Folder | Jsonl | ~Tokens | Msgs | Ref |")
        print("|---:|---|---:|---:|---:|---:|---|")
    else:
        print(
            "| Rank | Title | Folder | Jsonl | ~Tokens | Msgs | Ref | DB rows | Unique blobs | Shared blobs | Total | Sub | Updated, flags |"
        )
        print("|---:|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---|")
    show = chats[:top_n] if not args.all_rows else chats
    for i, c in enumerate(show, 1):
        flag = " ⚠" if over_threshold(c, cfg) else ""
        print(
            f"| {i} | {title_md_link(c)} | "
            f"{human_bytes(c['folder_bytes'])}{flag} | {human_bytes(c['jsonl_bytes'])} | "
            f"{approx_tokens(c['jsonl_bytes']):,} | {c['messages']} | {ref_md_link(c)} |"
            f"{db_cells(c, db_view)}"
        )
    top = chats[:top_n]
    top_folder = sum(c["folder_bytes"] for c in top)
    top_jsonl = sum(c["jsonl_bytes"] for c in top)
    all_folder = sum(c["folder_bytes"] for c in chats)
    all_jsonl = sum(c["jsonl_bytes"] for c in chats)
    print(
        f"| — | **Top {min(top_n, len(chats))} total** | "
        f"**{human_bytes(top_folder)}** | **{human_bytes(top_jsonl)}** | "
        f"**{approx_tokens(top_jsonl):,}** | — | — |"
    )
    print(
        f"| — | **Overall total** ({len(chats)} chats) | "
        f"**{human_bytes(all_folder)}** | **{human_bytes(all_jsonl)}** | "
        f"**{approx_tokens(all_jsonl):,}** | — | — |"
    )


def cmd_check(args):
    cfg = load_config()
    state = load_state()
    cwd = paths.expand(args.path or os.getcwd())
    chats = collect_chats(cwd, all_projects=args.all)
    offenders = [
        c
        for c in chats
        if over_threshold(c, cfg) and not is_dismissed(c, state)
    ]
    offenders.sort(key=lambda c: c["folder_bytes"], reverse=True)
    if not offenders:
        print("ok: no undismissed chats over threshold")
        return 0
    print(f"offenders: {len(offenders)}")
    for c in offenders:
        reasons = []
        if c["folder_bytes"] >= cfg["folder_threshold_bytes"]:
            reasons.append(f"folder {human_bytes(c['folder_bytes'])}")
        if c["jsonl_bytes"] >= cfg["jsonl_threshold_bytes"]:
            reasons.append(f"jsonl {human_bytes(c['jsonl_bytes'])}")
        print(
            f"- {ref_md_link(c)} ({', '.join(reasons)}) — {title_md_link(c)}"
        )
    return 1


def cmd_dismiss(args):
    state = load_state()
    cwd = paths.expand(getattr(args, "path", None) or os.getcwd())
    cfg = load_config()
    targets = resolve_targets(args, cwd, cfg)
    for _rank_i, chat in targets:
        key = f"{chat['tool']}:{chat['chat_id']}"
        state["dismissed"][key] = {
            "at": date.today().isoformat(),
            "folder_bytes": chat["folder_bytes"],
            "jsonl_bytes": chat["jsonl_bytes"],
            "title": chat["title"],
        }
        print(f"dismissed {key} (`{short_ref(chat['chat_id'])}`)")
    save_state(state)


def cmd_undismiss(args):
    state = load_state()
    cwd = paths.expand(getattr(args, "path", None) or os.getcwd())
    cfg = load_config()
    targets = resolve_targets(args, cwd, cfg)
    for _rank_i, chat in targets:
        key = f"{chat['tool']}:{chat['chat_id']}"
        alt = chat["chat_id"]
        removed = False
        for candidate in (key, alt):
            if candidate in state["dismissed"]:
                del state["dismissed"][candidate]
                print(f"undismissed {candidate}")
                removed = True
        if not removed:
            prefix_keys = [k for k in state["dismissed"] if k.endswith(":" + chat["chat_id"])]
            for candidate in prefix_keys:
                del state["dismissed"][candidate]
                print(f"undismissed {candidate}")
                removed = True
        if not removed:
            print(f"not dismissed: {chat['chat_id']}", file=sys.stderr)
    save_state(state)


def cmd_snip(args):
    cfg = load_config()
    cwd = paths.expand(getattr(args, "path", None) or os.getcwd())
    for rank_i, chat in resolve_targets(args, cwd, cfg):
        print(f"<!-- rank {rank_i} -->")
        print_snip(chat, cfg)
        print("---")


def cmd_preview(args):
    cfg = load_config()
    cwd = paths.expand(getattr(args, "path", None) or os.getcwd())
    print("# Preview (no changes)")
    print()
    print("`--summary` on **compress** is an INPUT: the ultra-squeeze markdown already written.")
    print("`preview` shows a snip + from→to paths. Nothing is zipped, moved, or deleted.")
    print()
    for rank_i, chat in resolve_targets(args, cwd, cfg):
        original = Path(chat["path"]).resolve()
        backup_zip, manifest_path, summary_dest = archive_targets(chat, cfg)
        print(f"## Rank {rank_i} — {title_md_link(chat)}")
        print(f"- ref: `{short_ref(chat['chat_id'])}`")
        print(f"- full_id: `{chat['chat_id']}`")
        print(f"- from (original): `{original}`")
        print(f"- to (zip): `{backup_zip}`")
        print(f"- manifest: `{manifest_path}`")
        print(f"- summary: `{summary_dest}`")
        print(f"- folder: {human_bytes(chat['folder_bytes'])} / jsonl: {human_bytes(chat['jsonl_bytes'])}")
        print()
        print_snip(chat, cfg)
        print("---")


def cmd_select(args):
    cfg = load_config()
    cwd = paths.expand(getattr(args, "path", None) or os.getcwd())
    targets = resolve_targets(args, cwd, cfg)
    for rank_i, chat in targets:
        print(f"{rank_i}\t{chat['chat_id']}\t{short_ref(chat['chat_id'])}\t{md_cell(chat['title'])}")


def cmd_compress(args):
    cfg = load_config()
    cwd = paths.expand(getattr(args, "path", None) or os.getcwd())
    targets = resolve_targets(args, cwd, cfg)
    if len(targets) > 1 and getattr(args, "summary", None) and not getattr(args, "summary_dir", None):
        raise SystemExit("batch compress needs --summary-dir (one <chat-id>.md per chat), not a single --summary")
    for rank_i, chat in targets:
        print(f"## compress rank {rank_i} — {title_md_link(chat)}")
        summary_src = resolve_summary_file(chat, args)
        dbcommands.compress_with_db(chat, summary_src, cfg, compress_one)
        print(f"compress complete `{short_ref(chat['chat_id'])}`")
        print("---")


def cmd_expand(args):
    if args.run and args.zip:
        raise SystemExit("use either --zip or --run, not both")
    if args.run:
        dbcommands.restore_run(args.run)
        return
    if not args.zip:
        raise SystemExit("expand needs --zip <archive.zip> or --run <run-id>")
    zip_file = paths.expand(args.zip)
    if not zip_file.is_file():
        raise SystemExit(f"zip not found: {zip_file}")
    cwd = paths.expand(getattr(args, "path", None) or os.getcwd())
    manifest = expand_zip(zip_file, args.chat_id, cwd, skip=("db.sqlite",))
    dbcommands.restore_db_from_zip(zip_file, manifest)


PURGE_SCOPES = list(FILE_SCOPES) + list(DB_SCOPES)


def resolve_scopes(raw):
    if not raw:
        return list(PURGE_SCOPES)
    names = []
    for chunk in raw:
        names.extend(part.strip().lower() for part in chunk.split(",") if part.strip())
    if "all" in names:
        return list(PURGE_SCOPES)
    unknown = [n for n in names if n not in PURGE_SCOPES]
    if unknown:
        raise SystemExit(
            f"unknown scope(s): {', '.join(unknown)}; choose from: {', '.join(PURGE_SCOPES)}, all"
        )
    return [n for n in PURGE_SCOPES if n in names]


def print_purge_table(scopes, units):
    print("| Scope | Units | Files | Size |")
    print("|---|---:|---:|---:|")
    for scope in scopes:
        mine = [u for u in units if u["scope"] == scope]
        print(
            f"| {scope} | {len(mine)} | {sum(u['files'] for u in mine):,} | "
            f"{human_bytes(sum(u['bytes'] for u in mine))} |"
        )
    print(
        f"| **total** | **{len(units)}** | **{sum(u['files'] for u in units):,}** | "
        f"**{human_bytes(sum(u['bytes'] for u in units))}** |"
    )


def file_ledger(scopes, units, by_scope=None):
    ledger = Ledger()
    for scope in scopes:
        if scope not in FILE_SCOPES:
            continue
        size = by_scope.get(scope, 0) if by_scope is not None else sum(u["bytes"] for u in units if u["scope"] == scope)
        if size:
            ledger.add(LEDGER_NAMES[scope], purged=size, disk_now=size)
    return ledger


def cmd_purge(args):
    seconds = parse_age(args.older_than)
    cutoff = time.time() - seconds
    scopes = resolve_scopes(args.scope)
    file_scopes = [s for s in scopes if s in FILE_SCOPES]
    db_scopes = [s for s in scopes if s in DB_SCOPES]
    projects = purge_projects(args.path)
    units = []
    for scope in file_scopes:
        units.extend(FILE_SCOPES[scope](cutoff, projects, not args.path))
    quiet = getattr(args, "quiet", False)
    if not quiet:
        print(f"# Purge ({'dry-run, nothing deleted' if args.dry_run else 'deleting'})")
        print()
        print(f"- Older than: `{args.older_than}` (modified before {datetime.fromtimestamp(cutoff):%Y-%m-%d %H:%M})")
        print(f"- Scope: {', '.join(scopes)}")
        print(f"- Projects: `{args.path or 'all Cursor projects'}`")
        print("- Never touched: project source, plans, mcps, rules, skills, archives, summaries,")
        print("  pinned or open chats, chats newer than the cutoff, data shared with a kept chat")
        print()
        print_purge_table(file_scopes, units)
        if args.verbose:
            print()
            for unit in sorted(units, key=lambda u: u["bytes"], reverse=True)[:50]:
                print(f"- [{unit['scope']}] {human_bytes(unit['bytes'])}  {unit['path']}")
    if args.dry_run:
        ledger = file_ledger(file_scopes, units)
    else:
        result = delete_units(units)
        state = load_state()
        cleared = [k for k in result["purged_keys"] if state["dismissed"].pop(k, None) is not None]
        if cleared:
            save_state(state)
        ledger = file_ledger(file_scopes, units, result["by_scope"])
        if not quiet:
            print()
            print(
                f"files: removed {result['removed']} unit(s), freed {human_bytes(result['freed'])}, "
                f"failed {result['failed']}, dismissals cleared {len(cleared)}"
            )
    if not db_scopes:
        print()
        print(ledger.render())
        return
    db = paths.global_db_path()
    spec = {
        "scopes": db_scopes,
        "older_than": args.older_than,
        "cutoff": cutoff,
        "path": args.path,
        "dry_run": bool(args.dry_run),
        "db": str(db),
    }
    if not db.is_file():
        print()
        print(ledger.render())
        print(f"\nNo Cursor database at {db}; scopes {', '.join(db_scopes)} skipped.")
        return
    worker.reconcile_runs()
    holder = worker.lock_holder("purge")
    if holder:
        print()
        print(ledger.render())
        print(f"\nA database job is already running (run {holder['run']}); attaching to it instead of starting another.")
        run = worker.Run.load(holder["run"])
        if run:
            print()
            print(worker.render_run(run))
        print("\nTrack it with `chat-hygiene status --watch`.")
        return
    run = worker.Run.create("purge", spec)
    run.set_ledger(ledger)
    if args.wait:
        progress_printer = None if quiet else InlineProgress()
        if progress_printer:
            original = run.progress

            def echo(name, done, total=None, unit="", note=""):
                original(name, done, total, unit, note)
                progress_printer(name, done, total, unit, note)

            run.progress = echo
        run.data["pid"] = os.getpid()
        worker.acquire_lock("purge", run.id)
        try:
            run.start()
            worker.purge_job(run)
            if run.data["state"] == "running":
                run.finish("done")
        except Exception as exc:
            run.finish("failed", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            worker.release_lock("purge", run.id)
        print()
        print(worker.render_run(run))
        return
    worker.spawn(run, "purge")
    print()
    print(ledger.render(title="Freed now (files):"))
    print()
    print(f"Database work ({', '.join(db_scopes)}) continues in the background as run {run.id}.")
    print("Cursor keeps working; you get a notification when it finishes.")
    print("Track it with `chat-hygiene status --watch`.")


def add_target_args(parser):
    parser.add_argument(
        "chat_ids",
        nargs="*",
        help="Full chat id(s) or short ref prefix(es); optional if --top/--rank set",
    )
    parser.add_argument("--top", type=int, help="Select top N by folder size")
    parser.add_argument("--rank", help="Select ranks, e.g. 1-5 or 3")
    parser.add_argument("--all", action="store_true", help="Select across all projects")
    parser.add_argument(
        "--path",
        dest="path",
        default=None,
        help="Project path (default: cwd)",
    )


HELP_TOPICS = {
    "overview": "what it does",
    "what": "what it does",
    "stack": "tech stack",
    "tech": "tech stack",
    "architecture": "architecture",
    "arch": "architecture",
    "diagram": "architecture",
    "report": "report",
    "r": "report",
    "check": "check",
    "c": "check",
    "preview": "preview",
    "p": "preview",
    "dry-run": "preview",
    "snip": "snip",
    "x": "snip",
    "sample": "snip",
    "extract": "snip",
    "compress": "compress",
    "zip": "compress",
    "z": "compress",
    "purge": "purge",
    "prune": "purge",
    "clean": "purge",
    "delete": "delete",
    "del": "delete",
    "remove": "delete",
    "show": "show",
    "status": "status",
    "ledger": "space ledger",
    "space": "space ledger",
    "compact": "compact",
    "vacuum": "compact",
    "schedule": "schedule",
    "database": "cursor database",
    "db": "cursor database",
    "vscdb": "cursor database",
    "safety": "cursor database",
    "expand": "expand",
    "unzip": "expand",
    "restore": "expand",
    "dismiss": "dismiss / undismiss",
    "d": "dismiss / undismiss",
    "undismiss": "dismiss / undismiss",
    "ud": "dismiss / undismiss",
    "select": "select",
    "s": "select",
    "examples": "examples",
    "example": "examples",
    "naming": "naming",
    "paths": "paths",
    "agents": "agents",
    "selection": "selection flags",
    "flags": "selection flags",
}


def load_help_text():
    if paths.HELP_PATH.is_file():
        return paths.HELP_PATH.read_text(encoding="utf-8")
    return (
        "# chat-hygiene\n\n"
        "HELP.md missing. Try: chat-hygiene report | check | preview | compress | expand\n"
        f"Expected guide at: {paths.HELP_PATH}\n"
    )


def help_section(text, heading):
    lines = text.splitlines()
    needle = f"## {heading}".lower()
    start = None
    for i, line in enumerate(lines):
        stripped = line.strip().lower()
        if stripped == needle or stripped.startswith(needle + " ") or stripped.startswith(needle + "("):
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## ") and not lines[j].startswith("### "):
            end = j
            break
    return "\n".join(lines[start:end]).rstrip() + "\n"


def cmd_help(args):
    text = load_help_text()
    topic = (getattr(args, "topic", None) or "").strip().lower()
    if not topic:
        print(text, end="" if text.endswith("\n") else "\n")
        return
    mapped = HELP_TOPICS.get(topic, topic)
    section = help_section(text, mapped)
    if section is None:
        known = ", ".join(sorted(set(HELP_TOPICS.values())))
        raise SystemExit(
            f"unknown help topic: {topic!r}\n"
            f"try: chat-hygiene help\n"
            f"topics: {known}"
        )
    print(f"# chat-hygiene help — {mapped}\n")
    print(section, end="" if section.endswith("\n") else "\n")
    print("Full guide: chat-hygiene help")


CLI_HELP_BANNER = """\
chat-hygiene — report / compress / expand oversized coding-agent chats
(Cursor, Claude Code, Codex). Python 3 stdlib only. No pip deps.

What it does
  report    ranked sizes (title + ref links); --db for Cursor's database
  show      everything one chat occupies: database rows, blobs, files
  check     undismissed chats over threshold (folder ≥2MiB OR jsonl ≥1MiB)
  preview   dry-run from→to + snip (no changes)
  snip      sample turns to write an ultra-summary
  compress  zip + manifest + summary + stub (+ database rows)  (needs --summary INPUT)
  expand    restore from a zip, or a whole purge run with --run
  purge     delete chat leftovers older than N days, files and database (--dry-run to preview)
  delete    delete chosen chats (ref, --top, --rank): files + database rows, with an undo zip (needs --yes)
  status    progress, time left and space ledger of the background job
  compact   return free database space to disk (live, or when Cursor closes)
  schedule  install / remove / status of a recurring purge
  dismiss   stop nudges for a chat id

Tech stack
  Language     Python 3 stdlib (argparse, pathlib, json, sqlite3, zipfile, zlib)
  Install      ~/.local/bin/chat-hygiene  →  ~/.local/share/chat-hygiene/
  Config       ~/.config/chat-hygiene/   (thresholds, dismissals, schedule)
  State        ~/.local/share/chat-hygiene/{index,runs,trash}
  Backups      ~/Documents/chat-archives/<tool>/<project>/
  Summaries    ~/.local/share/chat-hygiene/summaries/

Full narrative guide:  chat-hygiene help
"""


class CliHelpParser(argparse.ArgumentParser):
    def print_help(self, file=None):
        file = sys.stdout if file is None else file
        file.write(CLI_HELP_BANNER)
        if not CLI_HELP_BANNER.endswith("\n"):
            file.write("\n")
        file.write("\n")
        super().print_help(file)


def build_parser():
    p = CliHelpParser(
        prog="chat-hygiene",
        description="Report and compress oversized coding-agent chats.",
        epilog="Examples:  chat-hygiene help  |  chat-hygiene report  |  chat-hygiene preview --top 3",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="cmd", required=False)

    h = sub.add_parser(
        "help",
        aliases=["h", "doc", "docs"],
        help="Full guide with examples (try: chat-hygiene help compress)",
    )
    h.add_argument(
        "topic",
        nargs="?",
        default=None,
        help="Optional topic: report, compress, expand, examples, naming, …",
    )
    h.set_defaults(func=cmd_help)

    r = sub.add_parser("report", aliases=["r"], help="Rank chats by size (--db: Cursor database summary)")
    r.add_argument("path", nargs="?", default=None)
    r.add_argument("--all", action="store_true", help="All discovered projects")
    r.add_argument("--top", type=int, default=None, help="Show the top N chats (default: top_n from the config)")
    r.add_argument("--all-rows", action="store_true", help="Print every chat, not only the top")
    r.add_argument("--db", action="store_true", help="Summarize Cursor's state.vscdb: chats, blobs, orphans, free space")
    r.add_argument("--refresh", action="store_true", help="Update the chat index first")
    r.add_argument("--wait", action="store_true", help="Build a missing index in the foreground")
    r.set_defaults(func=cmd_report)

    shw = sub.add_parser("show", aliases=["inspect"], help="Everything one chat occupies: rows, blobs, files")
    shw.add_argument("ref", help="Chat id or short ref")
    shw.add_argument("--refresh", action="store_true", help="Update the chat index first")
    shw.add_argument("--verbose", action="store_true", help="List linked files")
    shw.set_defaults(func=dbcommands.cmd_show)

    st = sub.add_parser("status", aliases=["st"], help="Progress, time left and space ledger of database jobs")
    st.add_argument("run", nargs="?", default=None, help="Run id (default: current or last)")
    st.add_argument("--watch", action="store_true", help="Refresh every 2 seconds until the run ends")
    st.add_argument("--history", action="store_true", help="List past runs with their totals")
    st.set_defaults(func=dbcommands.cmd_status)

    cp = sub.add_parser("compact", aliases=["vacuum"], help="Return free database space to disk")
    cp.add_argument("--dry-run", action="store_true", help="Show what compaction would return; change nothing")
    cp.add_argument("--no-wait", action="store_true", help="Do not start a background wait for Cursor to close")
    cp.set_defaults(func=dbcommands.cmd_compact)

    sc = sub.add_parser("schedule", help="install | remove | status of a recurring purge")
    sc.add_argument("action", choices=["install", "remove", "status"])
    sc.add_argument("--older-than", default=None, help="Age for the scheduled purge (default from config: 30d)")
    sc.add_argument("--every", default=None, help="hourly, daily, weekly, or e.g. 6h (default from config: daily)")
    sc.set_defaults(func=dbcommands.cmd_schedule)

    c = sub.add_parser("check", aliases=["c"], help="List undismissed chats over threshold")
    c.add_argument("path", nargs="?", default=None)
    c.add_argument("--all", action="store_true")
    c.set_defaults(func=lambda a: sys.exit(cmd_check(a)))

    d = sub.add_parser("dismiss", aliases=["d"], help="Never nudge these chat id(s) again")
    add_target_args(d)
    d.set_defaults(func=cmd_dismiss)

    und = sub.add_parser("undismiss", aliases=["ud"], help="Clear dismissal(s)")
    add_target_args(und)
    und.set_defaults(func=cmd_undismiss)

    sn = sub.add_parser(
        "snip",
        aliases=["x", "sample", "extract"],
        help="Sample head/tail turns (to write a summary). Not unzip.",
    )
    add_target_args(sn)
    sn.set_defaults(func=cmd_snip)

    prev = sub.add_parser(
        "preview",
        aliases=["p", "dry-run"],
        help="Dry-run: show from→to paths + snip; does NOT compress",
    )
    add_target_args(prev)
    prev.set_defaults(func=cmd_preview)

    sel = sub.add_parser("select", aliases=["s"], help="Print selected ids (for scripts/batches)")
    add_target_args(sel)
    sel.set_defaults(func=cmd_select)

    z = sub.add_parser(
        "compress",
        aliases=["zip", "z"],
        help="Zip chat to archive, write summary, replace with stub. Needs --summary INPUT.",
    )
    add_target_args(z)
    z.add_argument(
        "--summary",
        help="INPUT path to one ultra-squeeze .md (single chat). Not a dry-run flag.",
    )
    z.add_argument(
        "--summary-dir",
        help="INPUT directory with <chat-id>.md files (batch / --top / --rank)",
    )
    z.set_defaults(func=cmd_compress)

    ex = sub.add_parser(
        "expand",
        aliases=["unzip", "restore"],
        help="Restore a chat from zip (files + database rows), or a whole purge run with --run",
    )
    ex.add_argument("chat_id", nargs="?", default=None, help="Optional; used to verify zip or legacy restore")
    ex.add_argument("--zip", default=None, help="Backup zip path")
    ex.add_argument("--run", default=None, help="Purge run id to restore from its undo copy (see status --history)")
    ex.add_argument("--path", default=None, help="Project path for legacy lookup")
    ex.set_defaults(func=cmd_expand)

    pg = sub.add_parser(
        "purge",
        aliases=["prune", "clean"],
        help="Permanently delete chat leftovers older than an age (--dry-run to preview)",
    )
    pg.add_argument("--older-than", required=True, help="Age cutoff, e.g. 14d, 2w, 48h")
    pg.add_argument(
        "--scope",
        action="append",
        help=(
            "all (default), or a comma list of: transcripts, assets, tools, logs, "
            "appcache, workspace, history, chats, blobs"
        ),
    )
    pg.add_argument("--path", default=None, help="Limit to one project (default: all Cursor projects)")
    pg.add_argument("--dry-run", action="store_true", help="Show what would be deleted; delete nothing")
    pg.add_argument("--verbose", action="store_true", help="List the 50 largest units")
    pg.add_argument("--wait", action="store_true", help="Run the database part in the foreground (scripts, schedule)")
    pg.add_argument("--quiet", action="store_true", help="Print only the final ledger")
    pg.set_defaults(func=cmd_purge)

    dl = sub.add_parser(
        "delete",
        aliases=["del", "remove"],
        help="Delete chosen chats: transcript, linked files and database rows (plan only without --yes)",
    )
    add_target_args(dl)
    dl.add_argument("--yes", action="store_true", help="Actually delete; without it only the plan is printed")
    dl.add_argument("--dry-run", action="store_true", help="Print the plan even when --yes is given")
    dl.add_argument("--no-backup", action="store_true", help="Skip the undo zip (permanent)")
    dl.add_argument("--force", action="store_true", help="Also delete chats that are pinned or open in Cursor")
    dl.set_defaults(func=cmd_delete)

    return p


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == worker.WORKER_FLAG:
        sys.exit(worker.main_worker(argv[1:]))
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if not getattr(args, "cmd", None):
            cmd_help(argparse.Namespace(topic=None))
            return
        args.func(args)
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
