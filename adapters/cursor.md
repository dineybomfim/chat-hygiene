---
name: chat-hygiene
description: >-
  Report, threshold-check, compress/expand and purge coding-agent chats (Cursor,
  Claude Code, Codex), including Cursor's state.vscdb database. Use for
  /chat-hygiene, report, preview, compress, zip, expand, unzip, purge, delete,
  top N, rank ranges, a huge transcript, or a huge Cursor database.
---

# Chat hygiene

CLI: `chat-hygiene` (`~/.local/bin/chat-hygiene`).

```text
chat-hygiene help              # full guide + examples
chat-hygiene help compress     # one topic
chat-hygiene help examples
```

Running `chat-hygiene` with no args also prints the guide.

## Naming (use these)

| Do this | Command | Means |
|---|---|---|
| See sizes | `report` / `r` / `chr` | Ranked table; title + ref are links (Cursor: file; Claude/Codex title: UI deeplink) |
| Check threshold | `check` / `c` | Undismissed offenders |
| Dry-run | `preview` / `p` | Show **from→to** paths + snip; no changes |
| Sample turns | `snip` / `x` | Head/tail to write a summary (not unzip) |
| Archive | `compress` / `zip` / `z` | Zip original → backup, write summary, leave stub |
| Undo | `expand` / `unzip` | Put chat back at **original path** from zip+manifest |
| Database overview | `report --db` | Size, free pages, orphan blobs, hidden chats, largest chats |
| One chat's footprint | `show <ref>` | Rows by family, unique/shared blobs, transcript, files |
| Delete old leftovers | `purge` / `clean` | `--older-than 14d` deletes files and database chats; `--dry-run` previews |
| Delete chosen chats | `delete <ref>` / `--rank 1-3` | Files + database rows + undo zip; plan only without `--yes`; add `--all` so ranks match `report --all` |
| Follow the background job | `status` / `st` | Progress, time left, ledger; `--watch`, `--history` |
| Undo a purge run | `expand --run <id>` | Restores the database rows of that run (7 days) |
| Shrink the database | `compact` | Live if possible, else the next time Cursor is closed |
| Recurring purge | `schedule install` | LaunchAgent (macOS) or systemd timer (Linux) |
| Stop nudges | `dismiss` / `d` | Remember “no” for this id |
| Clear “no” | `undismiss` / `ud` | |
| Read the guide | `help` / `h` | Full docs + examples |

Legacy aliases still work: `extract`→snip, `restore`→expand. `compact` now shrinks the database; use `compress` to archive.

## What `--summary` means

**INPUT file** for `compress` — the ultra-squeeze `.md` you already wrote. Not a dry-run.

- Single: `chat-hygiene compress b4efd1ad --summary /tmp/one.md`
- Batch: `chat-hygiene compress --top 3 --summary-dir /tmp/summaries`

Use **`preview`** to inspect without moving anything.

## Backup manifest (for expand)

Every compress writes:

1. Inside the zip: `CHAT_HYGIENE_MANIFEST.json`
2. Sidecar next to the zip: `<same>.manifest.json`

Fields include `original_path`, `original_jsonl_path`, `backup_zip`, `summary_path`, title, sizes. The summary and stub also record **from→to**.

```text
chat-hygiene expand --zip ~/Documents/chat-archives/.../chat-id-YYYYMMDD.zip
```

## Batches

```text
chat-hygiene preview --top 3
chat-hygiene compress --rank 1-3 --summary-dir ~/tmp/ch-summaries
chat-hygiene dismiss --rank 1-3
```

## Nudge protocol (mandatory)

1. `chat-hygiene check`
2. Ask once per undismissed offender
3. dismiss → `dismiss <ref>`
4. compress → preview/snip → write summary → `compress … --summary` / `--summary-dir`
5. NEVER compress/expand/dismiss/purge/delete without explicit yes

## Delete protocol

1. `chat-hygiene report --all --top N` to rank; the user picks refs or ranks
2. Run `chat-hygiene delete --all <refs|--rank A-B>` without `--yes` and show the plan
3. After an explicit yes, run it again with `--yes`. It works while Cursor is running; never ask the user to close Cursor
4. It writes an undo zip per chat; `--no-backup` only if the user asks for a permanent delete
5. Pinned or open chats are skipped; `--force` only on an explicit request. Never delete the chat of the current conversation
6. Undo: `chat-hygiene expand --zip <id>-<date>-deleted.zip`, then reload the Cursor window
7. The database file shrinks on disk only after `chat-hygiene compact`

## Purge protocol

1. Run `chat-hygiene purge --older-than <age> --dry-run --verbose` and show the space ledger
2. Ask which scopes to delete; files are gone for good, database rows have a 7-day undo (`expand --run`)
3. Run `purge` without `--dry-run`; default is `--scope all` (files plus `chats` and `blobs`), or limit with `--scope a,b` if the user approved only some
4. It works while Cursor is running; never ask the user to close Cursor
5. `purge` returns in seconds; the database part runs in the background. Report the ledger, then `chat-hygiene status` for progress
6. Explain the ledger columns: "On disk now" is back already, "Inside DB" is reused by Cursor, "On close" comes back the next time Cursor is closed
7. Always add `--dry-run` when testing

Database scopes:

- `chats`: whole old chats (rows, chat-list entry, subagents, unique blobs, transcript, linked files)
- `blobs`: orphan agent snapshots no chat references; loses no history. Deleted only while Cursor is closed, by the background wait
- Pinned, open and recently updated chats are always protected

Threshold: folder ≥ 2 MiB **or** jsonl ≥ 1 MiB.

Keeping the database small: start a new chat every few hundred messages, accept or reject edits as you go, and suggest `chat-hygiene schedule install`. Cursor's own path (Delete Old Chats…, then Developer: GC Agent KV Blobs, then a full quit) is manual and needs 1 to 2× the database size in free disk.
