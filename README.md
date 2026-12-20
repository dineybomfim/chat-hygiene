<p align="center">
  <img src="logo-200.png" alt="chat-hygiene" width="120" height="120" />
</p>

<h1 align="center">chat-hygiene</h1>

<p align="center">
  <strong>Stop paying tokens for chats you already finished.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3%20stdlib-3776AB?style=flat&logo=python&logoColor=white" alt="Python 3 stdlib" />
  <img src="https://img.shields.io/badge/deps-none-brightgreen?style=flat" alt="No dependencies" />
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey?style=flat" alt="macOS and Linux" />
  <img src="https://img.shields.io/badge/agents-Cursor%20%7C%20Claude%20%7C%20Codex-8A2BE2?style=flat" alt="Cursor Claude Codex" />
  <img src="https://img.shields.io/badge/shell-bash%20%7C%20zsh-4EAA25?style=flat&logo=gnubash&logoColor=white" alt="bash and zsh" />
  <a href="https://github.com/dineybomfim/chat-hygiene/stargazers">
    <img src="https://img.shields.io/github/stars/dineybomfim/chat-hygiene?style=flat" alt="Stars" />
  </a>
</p>

Coding agents (Cursor, Claude Code, Codex) keep every turn on disk. A long thread becomes a multi‑megabyte transcript: slower IDE/indexing, more disk, and—worst—huge @‑attachments and agent re‑reads that burn **context window** and **API tokens** on noise you no longer need. Past decisions get buried in the raw log instead of a short, reusable summary.

**chat-hygiene** ranks oversized chats, helps you **summarize** what mattered, then **compresses** the original to a zip + ultra‑summary (with a restore manifest) and leaves a tiny stub so tools and agents stop re‑ingesting the full history. Same outcome: less context, lower usage, cheaper follow‑ups, and decisions you can still find—without deleting the archive.

It also cleans what Cursor keeps behind: transcripts, screenshots, tool output, caches, and the chats inside Cursor's own database (`state.vscdb`), which never shrinks on its own and often reaches tens of GB. Chats go **while Cursor is running**; the bulk blob cleanup waits for the next time Cursor is closed. All with an undo copy and a space ledger that says exactly where every MB went.

Python 3 stdlib only. No pip packages. macOS and Linux. Installs into your home folder (no admin).

## Install

Requires **Python 3**. Same `install.sh` works from a clone or straight from GitHub.

### One-liner (fetch → install → cleanup)

```sh
curl -fsSL https://raw.githubusercontent.com/dineybomfim/chat-hygiene/main/install.sh | sh
```

That downloads the repo to a temp folder, installs into your home, then deletes the temp folder. Nothing is left except the runtime under `~/.local/…`.

### From a local clone

```sh
git clone https://github.com/dineybomfim/chat-hygiene.git
cd chat-hygiene
sh install.sh
```

Both paths copy the tool into `~/.local/share/chat-hygiene`, put `chat-hygiene` on `~/.local/bin`, and link the Cursor skill.

Then open a **new** terminal and run:

```sh
chat-hygiene help
```

If the command is not found, add this to `~/.zprofile` or `~/.bashrc` and reopen the terminal:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

### Update

```sh
curl -fsSL https://raw.githubusercontent.com/dineybomfim/chat-hygiene/main/install.sh | sh
```

Or from a clone you keep around:

```sh
cd chat-hygiene
git pull
sh install.sh
```

Your config, dismissals, zip archives, and summaries are kept.

### Uninstall (optional)

```sh
chat-hygiene schedule remove
rm -f ~/.local/bin/chat-hygiene ~/.local/bin/chr ~/.local/bin/chc ~/.local/bin/chp ~/.local/bin/chz
rm -rf ~/.local/share/chat-hygiene ~/.cursor/skills/chat-hygiene
```

This also removes the undo copies in `~/.local/share/chat-hygiene/trash/`.

Config (`~/.config/chat-hygiene/`) and archives (`~/Documents/chat-archives/`) are left alone.

## Shortcuts

| Alias | Command |
|---|---|
| `chr` | `chat-hygiene report` |
| `chc` | `chat-hygiene check` |
| `chp` | `chat-hygiene preview` |
| `chz` | `chat-hygiene compress` |

Tab completion:

```sh
# zsh
source ~/.local/share/chat-hygiene/completions/chat-hygiene.zsh
# bash
source ~/.local/share/chat-hygiene/completions/chat-hygiene.bash
```

## Help

```sh
chat-hygiene                 # full guide
chat-hygiene help            # same
chat-hygiene help compress   # one topic
chat-hygiene help examples   # copy-paste recipes
```

## Commands

| Command | Also | Purpose |
|---|---|---|
| `help` | `h`, `doc` | Full guide with examples |
| `report` | `r` | Rank chats; title + ref links; `--db` summarizes Cursor's database |
| `show` | `inspect` | Everything one chat occupies: database rows, blobs, transcript, files |
| `check` | `c` | Undismissed offenders |
| `preview` | `p`, `dry-run` | Dry-run: **from→to** paths + snip; no changes |
| `snip` | `x`, `sample` | Sample head/tail turns to write a summary |
| `compress` | `zip`, `z` | Zip chat (files + database rows) → archive, store summary, leave stub |
| `expand` | `unzip`, `restore` | Put chat back at **original path**; `--run` undoes a purge |
| `purge` | `prune`, `clean` | Delete chat leftovers older than an age, files and database (`--dry-run` to preview) |
| `delete` | `del`, `remove` | Delete the chats you pick (ref, `--top N`, `--rank A-B`), files and database, with an undo zip (`--yes` to apply) |
| `status` | `st` | Background job progress, time left, space ledger; `--history` |
| `compact` | `vacuum` | Return free database space to disk |
| `schedule` | | `install` / `remove` / `status` of a recurring purge |
| `dismiss` | `d` | Stop nudges |
| `undismiss` | `ud` | Clear dismissal |
| `select` | `s` | Print selected ids |

### `--summary` is an INPUT

Pass the ultra-squeeze `.md` you already wrote into `compress`. For a look-only pass, use `preview`.

```sh
chat-hygiene preview --top 3
chat-hygiene compress --rank 1-3 --summary-dir ~/tmp/ch-summaries
chat-hygiene expand --zip ~/Documents/chat-archives/.../id-YYYYMMDD.zip
```

### `delete` removes the chats you pick

```sh
chat-hygiene report --all --top 20
chat-hygiene delete --all --rank 1-7
chat-hygiene delete --all --rank 1-7 --yes
```

Without `--yes` it only prints the plan. Each chat gets an undo zip (`*-deleted.zip`, restorable with `expand --zip`), then its transcript, linked tool output and its rows in Cursor's database are removed. Rows go live in short transactions; blobs only one chat uses wait for Cursor to close, handled by a background wait. Pinned and open chats are skipped unless `--force`. See `chat-hygiene help delete`.

### `purge` deletes by age

```sh
chat-hygiene purge --older-than 14d --dry-run
chat-hygiene purge --older-than 14d
chat-hygiene purge --older-than 14d --scope all
```

Deletes for real; add `--dry-run` to only list what would go. Covers chat transcripts, screenshots/uploads, saved tool output, browser logs, Cursor's app cache, workspace storage and edit history, plus old chats and orphan blobs inside Cursor's database (scopes `chats` and `blobs`). Works while Cursor is running. Never touches your project files. See `chat-hygiene help purge`.

### Cursor's database (`state.vscdb`)

```sh
chat-hygiene report --db
chat-hygiene show b4efd1ad
chat-hygiene purge --older-than 14d
chat-hygiene status --watch
```

`purge` returns in seconds: files go right away, and a background worker deletes old chats in short batches while Cursor keeps working. Blobs (the bulk of the space) are deleted only while Cursor is closed, because a running Cursor can still reuse them; the background wait does that on its own the next time you quit Cursor. You get a notification when it ends, and `status` shows progress and time left. Pinned chats, open chats and recently updated chats are never deleted, and deleted rows are kept in a compressed undo copy for 7 days (`expand --run`).

Every run prints a space ledger:

```text
Location             Purged    On disk now   Inside DB    On close
transcripts          110.7 MB  110.7 MB      -            -
chat rows (412)      2.1 GB    -             2.1 GB       -
orphan blobs (1.58M) 25.6 GB   -             25.6 GB      -
state.vscdb          -         -             27.7 GB      25.9 GB (~4 min)
quarantine (zlib)    -         -6.4 GB       -            expires 2026-12-23
total                27.8 GB   -6.3 GB       27.7 GB      25.9 GB
```

"Inside DB" is space Cursor reuses before the file grows. Most existing files can't shrink live, so "On close" is what a one-time rebuild returns to disk the next time Cursor is closed; you are never asked to close it. After that rebuild, every purge shrinks the file right away. See `chat-hygiene help database` and `chat-hygiene help ledger`.

To keep it clean without thinking about it:

```sh
chat-hygiene schedule install --older-than 30d --every daily
```

## Backup manifest (from → to)

Every `compress` records restore metadata in three places:

1. **Inside the zip:** `CHAT_HYGIENE_MANIFEST.json`
2. **Sidecar:** same path as the zip with `.manifest.json`
3. **Summary + stub text:** original path, zip path, expand command

`expand --zip …` restores to that exact original path.

## Config

`~/.config/chat-hygiene/config.toml`

| What | Where |
|---|---|
| CLI | `~/.local/bin/chat-hygiene` |
| Runtime files | `~/.local/share/chat-hygiene/` |
| Config / dismissals | `~/.config/chat-hygiene/` |
| Zip backups | `~/Documents/chat-archives/` |
| Summaries | `~/.local/share/chat-hygiene/summaries/` |
| Chat index | `~/.local/share/chat-hygiene/index/` |
| Run journals | `~/.local/share/chat-hygiene/runs/` |
| Undo copies | `~/.local/share/chat-hygiene/trash/` |

Threshold (OR): folder ≥ 2 MiB or main jsonl ≥ 1 MiB.

Database settings (`db_trash_days`, `db_batch_rows`, `blob_grace_minutes`, `compact_wait_hours`, `schedule_age`, `schedule_interval`) are listed in `chat-hygiene help database`.

## Tests

```sh
cd tests && python3 -m unittest discover -v
```

Stdlib `unittest` against a synthetic Cursor database: index and attribution, live deletion with a concurrent writer, undo round-trip, swap refusal while the file is open, worker resume and ledger totals. Nothing touches your real Cursor data.

## Agent adapters

- Cursor skill (installed automatically): `~/.cursor/skills/chat-hygiene/SKILL.md`
- Claude: see `adapters/claude.md`
- Codex: see `adapters/codex.md`
