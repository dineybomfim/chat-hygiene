# chat-hygiene help

Portable CLI to **report**, **preview**, **compress**, and **expand** oversized
coding-agent chats (Cursor, Claude Code, Codex).

```text
chat-hygiene help              # this guide
chat-hygiene help compress     # one topic
chat-hygiene help examples     # copy-paste recipes
chat-hygiene                   # same as help
```

---

## What it does

Finds oversized coding-agent chats, reports them, and (with your OK) **compresses**
them to a zip + ultra-summary while leaving a tiny stub—and can **expand** them
back via a restore manifest.

| Command | Purpose |
|---|---|
| `report` | Ranked size table (title + ref links; Top 10 + overall totals); `--db` for Cursor's database |
| `show` | Everything one chat occupies: database rows by family, blobs, transcript, files |
| `check` | Undismissed chats over threshold |
| `preview` / `snip` | Dry-run / sample turns (no delete) |
| `compress` / `zip` | Archive → zip + summary + stub (+ the chat's database rows) |
| `expand` / `unzip` | Restore to original path from zip + manifest, or a whole purge run with `--run` |
| `purge` / `prune` / `clean` | Delete chat leftovers older than an age, files and database (`--dry-run` to preview) |
| `delete` / `del` / `remove` | Delete chosen chats (ref, `--top`, `--rank`): files and database rows, with an undo zip; plan only without `--yes` |
| `status` | Progress, time left and space ledger of the background database job |
| `compact` | Return free database space to disk (live, or the next time Cursor is closed) |
| `schedule` | Install, remove or check a recurring purge |
| `dismiss` / `undismiss` | Stop or clear nudges for a chat id |
| `help` | This guide |

Agents never compress or purge automatically; they ask, and “no” is remembered per chat id.

Cursor keeps most chat data inside one SQLite file,
`User/globalStorage/state.vscdb`, which never shrinks by itself. chat-hygiene
reads and cleans that file **while Cursor is running**; see `help database`.

Threshold (OR): **folder ≥ 2 MiB** or **main jsonl ≥ 1 MiB**.

---

## Tech stack

| Piece | Choice |
|---|---|
| Language | **Python 3** (stdlib only: `argparse`, `pathlib`, `json`, `sqlite3`, `zipfile`, `zlib`, `re`) |
| Platforms | macOS and Linux |
| Shell | `install.sh` + aliases (`chr` / `chc` / `chp` / `chz`) |
| Completions | bash + zsh |
| Config | `~/.config/chat-hygiene/` (`config.toml`, `state.json`) |
| State | `~/.local/share/chat-hygiene/` (`index/`, `runs/`, `trash/`) |
| Docs | `HELP.md`, README, Cursor skill + Claude/Codex adapters |
| Dependencies | **none** (no pip packages) |

Paths are home-relative / XDG-style — nothing hard-coded to a username or project.

---

## Architecture

```text
                         ┌─────────────────────┐
                         │  You / coding agent │
                         └──────────┬──────────┘
                                    │
                         chat-hygiene <cmd>
                                    │
                                    ▼
                    ┌───────────────────────────────┐
                    │   CLI  (Python 3, stdlib)     │
                    │   ~/.local/bin/chat-hygiene   │
                    └───────────────┬───────────────┘
                                    │
              ┌─────────────────────┼─────────────────────┐
              │                     │                     │
              ▼                     ▼                     ▼
       ┌─────────────┐       ┌─────────────┐       ┌─────────────┐
       │  Discover   │       │   Config    │       │  Commands   │
       └──────┬──────┘       └──────┬──────┘       └──────┬──────┘
              │                     │                     │
              │                     ▼                     │
              │            ~/.config/chat-hygiene/        │
              │              • thresholds                 │
              │              • dismissals                 │
              │                                           │
              ▼                                           ▼
   ┌────────────────────┐              ┌──────────────────────────────┐
   │ Chat stores        │   report /   │  inspect                     │
   │                    │   check  ──► │  preview · snip              │
   │ Cursor  ~/.cursor/ │              └──────────────────────────────┘
   │ Claude  ~/.claude/ │
   │ Codex   ~/.codex/  │              ┌──────────────────────────────┐
   └─────────┬──────────┘   compress ► │  1. zip original             │
             │                         │  2. write manifest (from→to) │
             │                         │  3. write ultra-summary      │
             │                         │  4. leave tiny stub in place │
             │                         └──────────────┬───────────────┘
             │                                        │
             │                                        ▼
             │                         ~/Documents/chat-archives/
             │                           <tool>/<project>/
             │                             *.zip
             │                             *.manifest.json
             │                                        │
             │◄────────────── expand ─────────────────┘
             │              (restore original_path)
             │
             ▼
   ~/.local/share/chat-hygiene/summaries/
     <tool>/<project>/<id>.md


   Thin wrappers (not core runtime)
   ────────────────────────────────
   HELP.md · skill · adapters · shell completions · templates
```

Cursor database path (`purge`, `compress`, `compact`):

```text
 purge (foreground, seconds)
   ├─ delete files ─────────────► print space ledger, exit
   └─ start background worker
        snapshot scan (read-only) ─► index ~/.local/share/chat-hygiene/index/
        plan: old chats + orphan blobs
        quarantine copy (undo) ────► ~/.local/share/chat-hygiene/trash/<run>.sqlite
        live delete in small batches (Cursor keeps running)
        verify: dangling refs, reverted rows
        compaction:
          auto_vacuum incremental ─► shrink the file now
          otherwise ───────────────► rebuild the next time Cursor is closed
        notification + status ─────► ~/.local/share/chat-hygiene/runs/<run>.json
```

---

## Quick map

| You want to… | Run |
|---|---|
| See largest chats | `chat-hygiene report`  or  `chr`  or  `r` |
| See what Cursor's database holds | `chat-hygiene report --db` |
| Everything one chat occupies | `chat-hygiene show b4efd1ad` |
| See who is over the limit | `chat-hygiene check`  or  `chc` |
| Dry-run (no changes) | `chat-hygiene preview --top 3`  or  `chp --top 3` |
| Sample turns to write a summary | `chat-hygiene snip --rank 1` |
| Archive a chat | `chat-hygiene compress … --summary FILE`  or  `chz …` |
| Undo / put chat back | `chat-hygiene expand --zip PATH` |
| Delete old chat leftovers | `chat-hygiene purge --older-than 14d` (add `--dry-run` to preview) |
| Delete specific chats | `chat-hygiene delete --rank 1-3` (plan), then add `--yes` |
| Follow the background job | `chat-hygiene status --watch` |
| Undo a purge run | `chat-hygiene expand --run RUN_ID` |
| Give database space back to disk | `chat-hygiene compact` |
| Purge every day automatically | `chat-hygiene schedule install` |
| Stop being nudged about an id | `chat-hygiene dismiss REF` |
| Clear a dismissal | `chat-hygiene undismiss REF` |
| List ids for scripts | `chat-hygiene select --top 5` |

Threshold (OR): **folder ≥ 2 MiB** or **main jsonl ≥ 1 MiB**.

---

## Naming

Prefer these verbs:

| Prefer | Also | Means |
|---|---|---|
| `compress` | `zip`, `z`, `chz` | Archive chat → zip, leave tiny stub |
| `expand` | `unzip`, `restore` | Restore chat to **original path** |
| `purge` | `prune`, `clean` | Delete chat leftovers older than an age |
| `delete` | `del`, `remove` | Delete the chats you pick, files and database rows |
| `snip` | `x`, `sample` | Sample head/tail turns (not unzip) |
| `preview` | `p`, `dry-run` | Show from→to + snip; change nothing |
| `report` | `r`, `chr` | Ranked size table |
| `show` | `inspect` | Full footprint of one chat |
| `status` | `st` | Background job progress and ledger |
| `compact` | `vacuum` | Return free database space to disk |
| `schedule` | | Recurring purge |
| `check` | `c`, `chc` | Undismissed offenders |
| `dismiss` | `d` | Never nudge this id again |
| `undismiss` | `ud` | Clear dismissal |
| `select` | `s` | Print selected ids |
| `help` | `h` | This guide |

Old alias still works: `extract`→snip. `compact` used to mean compress; it now
returns database space to disk (use `compress` or `zip` to archive).

---

## report

Rank chats for the current project (or `--all`).

```text
chat-hygiene report
chat-hygiene r
chr
chat-hygiene report --all
chat-hygiene report --all-rows
chat-hygiene report --all --top 20
chat-hygiene report --refresh
chat-hygiene report --db
```

Table columns: Rank | **Title** (bold markdown link) | Folder | Jsonl | ~Tokens | Msgs | Ref  
Once the Cursor index exists, Cursor rows also show: DB rows | Unique blobs |
Shared blobs | Total | Sub (subagents) | Updated, flags (pinned, archived, hidden).  
Footer: Top 10 total + overall total.  
`--refresh` updates the index first (only rows added since the last scan).  
`⚠` marks chats over threshold.  
Ref is a short id like `b4efd1ad…` (first 8 chars), linked to the raw transcript file.

**Title link by tool**

| Tool | Title opens | Ref opens |
|---|---|---|
| Cursor | raw `.jsonl` (`file://`) — no chat-UI deeplink yet | raw `.jsonl` |
| Claude Code | `claude://code/{session-id}` (chat UI) | raw `.jsonl` |
| Codex | `codex://threads/{thread-id}` (chat UI) | raw `.jsonl` |

### report --db

Summary of Cursor's `state.vscdb`:

- File size, write-ahead log, pages, and free pages (space Cursor reuses before the file grows).
- `auto_vacuum` mode: whether the file can shrink live, or needs one rebuild when Cursor is closed.
- Chats, subagent chats and hidden chats (data with no entry in Cursor's chat list).
- Orphan blobs: agent snapshots no chat references any more. Deleting them loses no history.
- Unattributed rows: data that belongs to no chat. Reported only, never deleted.
- The largest chats by database footprint, and the space ledger of the last run.

The first scan reads the whole file once (about 10 minutes for 50 GB). Without an
index, `report --db` starts that scan in the background and returns; `--wait` runs
it in the foreground. Later runs only read rows added since the last scan.

---

## show

Everything one chat occupies, in one place.

```text
chat-hygiene show b4efd1ad
chat-hygiene show b4efd1ad --verbose
chat-hygiene inspect b4efd1ad --refresh
```

- Database rows by key family (`bubbleId`, `checkpointId`, `composerData`, …).
- Unique blobs (only this chat references them) and shared blobs (other chats too).
- Subagent chats, rolled up under their parent.
- The transcript folder, and `agent-tools` / `assets` files the transcript mentions (`--verbose` lists them).
- Pinned, archived, open or hidden flags, and the total that `purge` or `compress` would free.

---

## check

List undismissed chats over threshold. Exit `1` if any, `0` if clean.

```text
chat-hygiene check
chc
chat-hygiene check --all
```

---

## preview

Dry-run. Shows **from (original path) → to (zip)** plus a snip of turns.  
Does **not** zip, move, delete, or write stubs.

```text
chat-hygiene preview --top 3
chat-hygiene p --rank 1-5
chp b4efd1ad
```

---

## snip

Sample head/tail turns so you (or an agent) can write an ultra-squeeze summary.  
This is **not** unzip — use `expand` for that.

```text
chat-hygiene snip --rank 1
chat-hygiene x --top 3
```

---

## compress

Archive chat(s): zip original → `~/Documents/chat-archives/…`, write summary,
leave a tiny stub in tool storage.

`--summary` / `--summary-dir` are **INPUT** paths (markdown you already wrote).  
They are **not** a dry-run. Use `preview` to inspect first.

```text
# single
chat-hygiene compress b4efd1ad --summary /tmp/b4ef.md
chat-hygiene zip b4efd1ad --summary /tmp/b4ef.md
chz b4efd1ad --summary /tmp/b4ef.md

# batch by rank / top N  (one <full-chat-id>.md per chat in the dir)
chat-hygiene compress --top 3 --summary-dir ~/tmp/ch-summaries
chat-hygiene compress --rank 1-5 --summary-dir ~/tmp/ch-summaries
```

Every compress writes restore metadata:

1. Inside the zip: `CHAT_HYGIENE_MANIFEST.json`
2. Sidecar: `….manifest.json` next to the zip
3. Summary + stub text: original path, zip path, expand command

For Cursor chats, the zip also holds `db.sqlite`: the chat's database rows, its
entry in Cursor's chat list, and the blobs only it references. Those rows are then
deleted from `state.vscdb` while Cursor runs. Shared blobs stay, because other chats
still use them.

---

## expand

Put a chat back at its **original path** using the manifest inside/beside the zip.

```text
chat-hygiene expand --zip ~/Documents/chat-archives/cursor/…/id-YYYYMMDD.zip
chat-hygiene unzip --zip ~/Documents/chat-archives/…/id-YYYYMMDD.zip
chat-hygiene expand --run 20261216-063012-4821
```

Optional: pass a chat id/ref to verify it matches the zip.

When the zip holds `db.sqlite`, its rows go back into `state.vscdb` with
`INSERT OR IGNORE`, so nothing Cursor wrote since is overwritten. The chat shows up
in Cursor after **Developer: Reload Window**.

`--run RUN_ID` restores everything a purge run deleted from the database, from its
undo copy in `~/.local/share/chat-hygiene/trash/`. Run ids are listed by
`chat-hygiene status --history`. Undo copies are kept for `db_trash_days` (7).

---

## purge

Delete chat leftovers **older than an age**: files on disk and chats in Cursor's
database. It deletes for real. Add `--dry-run` to only print what would go.
Deleted files are gone; deleted database rows are kept in an undo copy for 7 days
(`expand --run`). Compress first if you may want a chat back for longer.

```text
chat-hygiene purge --older-than 14d --dry-run
chat-hygiene purge --older-than 14d --dry-run --verbose
chat-hygiene purge --older-than 14d
chat-hygiene purge --older-than 14d --scope all
chat-hygiene purge --older-than 2w --scope transcripts,assets
chat-hygiene purge --older-than 14d --scope appcache,workspace,history
chat-hygiene purge --older-than 14d --scope chats,blobs
chat-hygiene purge --older-than 14d --path ~/Works/MyProject
chat-hygiene purge --older-than 14d --wait --quiet
```

Age: `14d`, `2w`, `48h` (bare number = days).

It works while Cursor is running. `--scope all` is the default, so
`purge --older-than 14d` and `purge --older-than 14d --scope all` do the same
thing: every scope below. `--scope a,b` limits it to those.

`purge` returns in seconds. Files are deleted right away and the space ledger is
printed. The database part (`chats`, `blobs`) runs in a background worker; follow it
with `chat-hygiene status --watch`, and a notification arrives when it ends. A second
`purge` while one is running points you to that run instead of starting another.
`--wait` keeps the database part in the foreground (scripts, the scheduled job);
`--quiet` prints only the final ledger.

| Scope | What goes |
|---|---|
| `transcripts` | Cursor `agent-transcripts/<chat>` (whole chat, if its newest file is old), Claude `*.jsonl`, Codex sessions |
| `assets` | Per-project `assets`, `uploads`, `attachments` (screenshots, images) |
| `tools` | Per-project `agent-tools` (saved tool output) and `canvases` |
| `logs` | `~/.cursor/browser-logs` |
| `appcache` | Cursor app `Cache`, `CachedData`, `Code Cache`, `GPUCache` |
| `workspace` | Cursor `User/workspaceStorage/<workspace>` (per-workspace IDE state, including its chat list) |
| `history` | Cursor `User/History/<entry>` (local edit history) |
| `chats` | Cursor chats not updated within the age: every database row of the chat, its entry in the chat list, its subagents, the blobs only it references, its transcript and the files the transcript mentions |
| `blobs` | Orphan blobs in Cursor's database: agent snapshots no chat references. Any age; loses no history. Deleted only while Cursor is closed |

Safety:

- Only fixed Cursor / Claude / Codex storage locations are scanned. Your project source and generated results are never read or deleted.
- Symlinks are never followed or removed; symlinked project folders are skipped.
- Never touched: `plans`, `mcps`, rules, skills, config, zip archives, summaries.
- Purged chats are also removed from the dismissal list (`state.json`).
- A project path (`--path`) limits the purge to that one Cursor project and skips Claude/Codex.
- Database safety rules are always on; see `help database`.

---

## delete

Delete the chats you pick, by ref, `--top N` or `--rank A-B` (ranks come from `report`).
Unlike `purge`, nothing is chosen by age. It works while Cursor is running.

```text
chat-hygiene delete --all --rank 1-3
chat-hygiene delete --all --rank 1-3 --yes
chat-hygiene delete b4efd1ad --all --yes
chat-hygiene delete b4efd1ad --all --yes --no-backup
```

Without `--yes` it prints the plan and deletes nothing. `--dry-run` forces that even with `--yes`.

Per chat it:

1. Refreshes the chat index so subagents and unique blobs are found.
2. Writes an undo zip `<id>-<date>-deleted.zip` (transcript files, plus `db.sqlite` with the chat's database rows and blobs) under the backup root. `--no-backup` skips it.
3. Deletes the chat's rows, chat-list entry, subagents and unique blobs from `state.vscdb`, live and in short transactions.
4. Removes the transcript folder and the linked `agent-tools` / `assets` files.
5. Clears its dismissal.

Safety:

- A chat whose transcript is already gone but whose rows remain in `state.vscdb` can be deleted by its full id or a unique prefix of at least 8 characters; it is listed as "Database only".
- Pinned or open chats are skipped unless `--force`.
- If Cursor writes to a chat during the run, that chat is kept entirely (files and rows).
- Undo with `chat-hygiene expand --zip <id>-<date>-deleted.zip`; reload the Cursor window afterwards.
- The database file only shrinks on disk after `compact`; the ledger shows what is "Inside DB".

---

## status

Progress of the background database job, read from its run journal.

```text
chat-hygiene status
chat-hygiene status --watch
chat-hygiene status --history
chat-hygiene status 20261216-063012-4821
```

Shows the phase (scan, plan, delete, verify, compact, waiting for Cursor to close),
percent done, time left, MB processed, the space ledger so far, whether a rebuild is
pending, and the last error. `--watch` refreshes every 2 seconds until the run ends.
`--history` lists past runs with their totals and run ids (for `expand --run`).

Time left is measured, not guessed: each phase times its first chunk on this machine
and projects the rest from the known totals. A worker that died is shown as
`interrupted`; the next `purge` picks up from where it stopped without deleting
anything twice.

Notifications use `osascript` on macOS and `notify-send` on Linux when available.

---

## space ledger

Every `purge`, `compress`, `compact`, `status` and `report --db` reports space in
one table, one row per location. The columns are different kinds of space:

| Column | Means |
|---|---|
| Purged | Bytes removed from that location in this run |
| On disk now | Space your disk has back right now (deleted files, or the file shrinking) |
| Inside DB | Free pages inside `state.vscdb`; Cursor reuses them before the file grows |
| On close | What the one-time rebuild returns to disk the next time Cursor is closed, with its estimated time |

```text
Location             Purged    On disk now   Inside DB    On close
transcripts          110.7 MB  110.7 MB      -            -
app cache            827.2 MB  827.2 MB      -            -
chat rows (412)      2.1 GB    -             2.1 GB       -
orphan blobs (1.58M) 25.6 GB   -             25.6 GB      -
state.vscdb          -         -             27.7 GB      25.9 GB (~4 min)
quarantine (zlib)    -         -6.4 GB       -            expires 2026-12-23
total                28.6 GB   -5.5 GB       27.7 GB      25.9 GB
```

The quarantine row is the undo copy. It costs disk until it expires, so "On disk
now" can be negative for a while; the ledger shows that trade-off instead of hiding
it. Numbers are measured: file sizes from `lstat`, database numbers from
`page_count`, `freelist_count` and the stored value sizes. `--dry-run` prints the
same table as a forecast. Database rows broken down by key family: `--verbose`.

---

## compact

Return free space inside `state.vscdb` to disk. `purge` runs it automatically at
the end; this command runs only that step.

```text
chat-hygiene compact --dry-run
chat-hygiene compact
chat-hygiene compact --no-wait
```

- **File already in incremental mode** (`auto_vacuum=2`): free pages go back to disk
  right away, in 100 MB steps, while Cursor runs.
- **Older file** (`auto_vacuum=0`, most existing installs): it needs one rebuild,
  which can only be swapped in while no process has the file open. The rebuild is
  marked pending, and a background wait does it the next time Cursor is closed
  (checked with `lsof` on macOS, `/proc` on Linux). You are never asked to close
  Cursor. `--no-wait` only marks it pending; the scheduled job or the next run
  picks it up.

The rebuild: checks free disk (1.1× the live data), builds a new file in
incremental mode, copies every table and index, runs `quick_check`, compares row
counts, re-checks right before the swap that nobody opened the original and that it
did not change, then swaps with an atomic rename. The old file stays as
`state.vscdb.chat-hygiene.bak` until the next run finds the new one healthy. If
Cursor opens mid-rebuild, the copy is discarded, nothing changes, and it retries on
the next close. After one rebuild, every later purge shrinks the file live.

---

## schedule

Opt-in recurring purge.

```text
chat-hygiene schedule install
chat-hygiene schedule install --older-than 30d --every daily
chat-hygiene schedule install --every 6h
chat-hygiene schedule status
chat-hygiene schedule remove
```

- macOS: LaunchAgent `~/Library/LaunchAgents/com.chat-hygiene.purge.plist`.
- Linux: systemd user timer `chat-hygiene-purge.timer`.
- Runs `purge --older-than <age> --wait --quiet`, which also does a pending rebuild
  when Cursor happens to be closed.
- Defaults come from `config.toml`: `schedule_age = "30d"`, `schedule_interval = "daily"`
  (`hourly`, `daily`, `weekly`, or e.g. `6h`). `install` with flags saves them there.

---

## cursor database

Cursor stores chat content in `User/globalStorage/state.vscdb` (SQLite, WAL mode),
mostly in the `cursorDiskKV` table. It grows without limit: there is no retention
setting, and on most installs deleting rows never shrinks the file.

What a chat owns, all keyed by its chat id (`composerId`):

- Key families `composerData`, `bubbleId`, `checkpointId`, `composerConvHeaders`,
  `messageRequestContext`, `codeBlockDiff`, `codeBlockPartialInlineDiffFates`,
  `ofsContent`, `composerRootWriterDiagnostic`, `composerTranscriptHeightTailIde`,
  `composerDraft`, `agentKv:bubbleCheckpoint`, and any new family whose second
  segment is a chat id.
- Its row in `composerHeaders` (the chat list). Subagents carry `parentComposerId`.
- `agentKv:blob:<sha256>` values: content-addressed file snapshots and tool output,
  shared between chats. Most of the bulk is blobs no chat references any more.

Safety rules (always on, not flags):

- Reads use a read-only snapshot. Writes use their own connection, `busy_timeout`
  5 s and `BEGIN IMMEDIATE` batches of `db_batch_rows` (2000) rows, with a passive
  WAL checkpoint between batches. The tool never changes the journal mode, never
  truncates the WAL and never runs `VACUUM` in place.
- **Protected chats are never deleted**: pinned chats, selected or last focused
  chats, chats open in a tab (checked in every workspace), chats updated within the
  age, chats with rows newer than the snapshot, and the parents and subagents of any
  of them.
- **Short locks**: every write transaction, deletes and undo alike, holds the lock
  for at most 0.2 s, then pauses so Cursor's own writes go through. Cursor never
  sees "database is locked" for longer than a moment.
- **Blobs wait for Cursor to close**: a running Cursor keeps blobs in memory and can
  reference them again without rewriting them, so no blob is deleted while another
  process has the file open. Chat rows still go right away; the blobs (orphans, and
  those only the deleted chats used) are deleted by the background wait the next
  time Cursor is closed, before the rebuild. If Cursor opens mid-run, blob deletion
  stops within 5 seconds.
- **Blob race guard**: a blob is deleted only if it was unreferenced in the snapshot
  and is older than `blob_grace_minutes` (10). Before each batch, rows Cursor wrote
  since the snapshot are scanned again and any blob they reference is kept.
- **Disk floor**: a run starts only with room for the undo copy plus 2 GB, and stops
  cleanly if free disk falls below 2 GB.
- **Undo copy**: deleted rows go first to `trash/<run>.sqlite`, values zlib-compressed
  (3 to 5× smaller), kept `db_trash_days` (7; `0` turns it off). If disk is short,
  orphan blobs are not copied (it says so); chat rows always are.
- **Verification**: references to missing blobs are counted before and after. If the
  count goes up, the run restores itself from the undo copy and stops.
- **Revert detection**: Cursor rewrites a chat it has loaded in memory, so a purged
  chat can come back. The next run reports and deletes those again.
- Workspace databases are only read, never written.
- If the expected tables or columns are missing (a new Cursor version), the database
  scopes are skipped with a message. The schema is never guessed.

Cursor's own cleanup (fallback): **Delete Old Chats…**, then **Developer: GC Agent KV
Blobs**, then a full quit (Cmd+Q, not Reload Window). It is manual, and the quit
needs 1 to 2× the database size in free disk.

Keeping it small:

- Start a new chat every few hundred messages; long chats carry every snapshot.
- Accept or reject edits as you go; pending diffs keep checkpoints alive.
- `chat-hygiene schedule install` so old chats and orphan blobs never pile up.
- Run `chat-hygiene compact` once; after the rebuild, every purge shrinks the file live.

Settings in `~/.config/chat-hygiene/config.toml`:

| Key | Default | Means |
|---|---|---|
| `db_trash_days` | `7` | Days to keep undo copies; `0` turns them off |
| `db_batch_rows` | `2000` | Rows per delete transaction |
| `blob_grace_minutes` | `10` | Newer blobs are never deleted |
| `compact_wait_hours` | `12` | How long the background wait for Cursor to close lasts |
| `schedule_age` | `"30d"` | Age for the scheduled purge |
| `schedule_interval` | `"daily"` | How often it runs |

`CHAT_HYGIENE_CURSOR_DIR` overrides the Cursor data folder (for tests or portable installs).

---

## dismiss / undismiss

```text
chat-hygiene dismiss b4efd1ad
chat-hygiene d --rank 1-3
chat-hygiene undismiss b4efd1ad
chat-hygiene ud --top 1
```

Dismissed ids are skipped by `check` / nudges forever (until undismiss).

---

## select

Print selected chats as `rank<TAB>full_id<TAB>ref<TAB>title` (scripts/pipelines).

```text
chat-hygiene select --top 5
chat-hygiene s --rank 2-4
```

---

## Selection flags (shared)

Most mutating/read commands accept:

| Flag | Meaning |
|---|---|
| `REF…` | One or more full ids or short prefixes (`b4efd1ad`) |
| `--top N` | Largest N by folder size |
| `--rank A-B` | Ranks from report, e.g. `1-5` or `3` |
| `--all` | Search all discovered projects |
| `--path DIR` | Project path (default: cwd) |

---

## examples

### Everyday

```text
chat-hygiene help
chat-hygiene report
chat-hygiene check
```

### Inspect before changing anything

```text
chat-hygiene preview --top 3
chat-hygiene snip --rank 1
```

### Compress one chat

```text
# 1) sample turns, write a short .md yourself or via agent
chat-hygiene snip b4efd1ad > /tmp/notes.txt
# 2) save ultra-squeeze as /tmp/b4ef.md  (title, goal, decisions, follow-ups)
# 3) compress
chat-hygiene compress b4efd1ad --summary /tmp/b4ef.md
```

### Compress top 3 (batch)

```text
mkdir -p ~/tmp/ch-summaries
chat-hygiene select --top 3
# write ~/tmp/ch-summaries/<full-chat-id>.md for each
chat-hygiene compress --top 3 --summary-dir ~/tmp/ch-summaries
```

### Undo

```text
chat-hygiene expand --zip ~/Documents/chat-archives/cursor/PROJECT/id-YYYYMMDD.zip
# open the sidecar to see from→to without expanding:
#   …/id-YYYYMMDD.manifest.json
```

### Delete everything older than 2 weeks

```text
chat-hygiene purge --older-than 14d --dry-run --verbose
chat-hygiene purge --older-than 14d
chat-hygiene purge --older-than 14d --scope all
```

### Delete the biggest chats for good

```text
chat-hygiene report --all --top 20
chat-hygiene delete --all --rank 1-7
chat-hygiene delete --all --rank 1-7 --yes
chat-hygiene compact
```

### Stop nudges

```text
chat-hygiene dismiss --rank 1-3
```

---

## Paths

All locations are **home-relative / XDG-style**. Nothing is hard-coded to a username or project.

| What | Where |
|---|---|
| CLI | `~/.local/bin/chat-hygiene` |
| Config | `~/.config/chat-hygiene/config.toml` |
| Dismissals | `~/.config/chat-hygiene/state.json` |
| Zip backups | `~/Documents/chat-archives/<tool>/<project>/` |
| Manifests | next to each zip (`*.manifest.json`) + inside zip |
| Summaries | `~/.local/share/chat-hygiene/summaries/<tool>/<project>/` |
| This help | `chat-hygiene help`  or  `~/.local/share/chat-hygiene/HELP.md` |
| Chat index | `~/.local/share/chat-hygiene/index/cursor-global.sqlite` |
| Run journals | `~/.local/share/chat-hygiene/runs/<run>.json` |
| Undo copies | `~/.local/share/chat-hygiene/trash/<run>.sqlite` |
| Cursor chats | `~/.cursor/projects/<slug>/agent-transcripts/` |
| Cursor database | macOS `~/Library/Application Support/Cursor/User/globalStorage/state.vscdb`, Linux `~/.config/Cursor/User/globalStorage/state.vscdb` |
| Claude chats | `~/.claude/projects/` (when present) |
| Codex chats | `~/.codex/sessions/` (when present) |

`<project>` / `<slug>` are derived at runtime from the current working directory (or discovered tool layout). Absolute paths appear only inside **runtime manifests** (so `expand` can restore that machine’s original folder).

---

## Agents (Cursor / Claude / Codex)

- Cursor skill: `~/.cursor/skills/chat-hygiene/SKILL.md`
- Never compress/expand/dismiss/purge/delete without an explicit user yes
- For `delete`: show the plan (no `--yes`), get the yes, then run it with `--yes`
- Prefer `preview` before `compress`
- After yes: snip → write summary → `compress … --summary` / `--summary-dir`
