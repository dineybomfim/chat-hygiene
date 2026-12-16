import json
import re
from pathlib import Path

from . import paths
from .common import SECRET_RE, dir_size, md_cell, short_ref

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def unescape_json_fragment(text):
    try:
        return json.loads('"' + text + '"')
    except json.JSONDecodeError:
        return (
            text.replace("\\n", "\n")
            .replace("\\t", "\t")
            .replace("\\r", "\r")
            .replace('\\"', '"')
            .replace("\\\\", "\\")
        )


def slug_from_path(path):
    resolved = paths.expand(path)
    try:
        rel = resolved.relative_to(paths.HOME)
        return str(rel).replace("\\", "-").replace("/", "-")
    except ValueError:
        parts = [p for p in resolved.parts if p not in ("/", "\\")]
        return "-".join(parts).replace(":", "")


def cursor_project_dir_for(cwd):
    slug = slug_from_path(cwd)
    candidate = paths.CURSOR_PROJECTS / slug
    if candidate.is_dir():
        return candidate
    resolved = paths.expand(cwd)
    resolved_s = str(resolved)
    base = resolved.name
    if not paths.CURSOR_PROJECTS.is_dir():
        return None
    best = None
    best_len = -1
    for child in paths.CURSOR_PROJECTS.iterdir():
        if not child.is_dir():
            continue
        if not (child / "agent-transcripts").is_dir():
            continue
        name = child.name
        score = -1
        if name == slug:
            score = 10_000 + len(name)
        elif slug.startswith(name) or name in slug:
            score = 1_000 + len(name)
        elif name.replace("-", "/") in resolved_s:
            score = 500 + len(name)
        elif base and (name.endswith("-" + base) or name.endswith(base)):
            score = 100 + len(name)
        if score > best_len:
            best = child
            best_len = score
    if best:
        return best
    return candidate if candidate.exists() else None


def title_from_jsonl(jsonl_path, limit=120):
    if not jsonl_path or not jsonl_path.is_file():
        return "(empty)"
    try:
        with jsonl_path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(40):
                line = fh.readline()
                if not line:
                    break
                if "user_query" not in line and '"role":"user"' not in line:
                    continue
                m = re.search(r"<user_query>\s*(.*?)\s*</user_query>", line, re.DOTALL)
                if m:
                    text = unescape_json_fragment(m.group(1))
                else:
                    m2 = re.search(r'"text"\s*:\s*"((?:\\.|[^"\\])*)"', line)
                    if not m2:
                        continue
                    text = unescape_json_fragment(m2.group(1))
                text = re.sub(r"\s+", " ", text).strip()
                text = SECRET_RE.sub(r"\1=[redacted]", text)
                if len(text) > limit:
                    text = text[: limit - 1] + "…"
                return text or "(no title)"
    except OSError:
        pass
    return "(unreadable)"


def count_lines(path):
    if not path or not path.is_file():
        return 0
    n = 0
    try:
        with path.open("rb") as fh:
            for _ in fh:
                n += 1
    except OSError:
        return 0
    return n


def discover_cursor_chats(project_dir):
    transcripts = project_dir / "agent-transcripts"
    if not transcripts.is_dir():
        return []
    project_name = project_dir.name
    chats = []
    for child in sorted(transcripts.iterdir()):
        if not child.is_dir():
            continue
        chat_id = child.name
        main = child / f"{chat_id}.jsonl"
        if not main.is_file():
            jsonls = list(child.glob("*.jsonl"))
            main = jsonls[0] if jsonls else None
        folder_bytes = dir_size(child)
        jsonl_bytes = main.stat().st_size if main and main.is_file() else 0
        chats.append(
            {
                "tool": "cursor",
                "project": project_name,
                "project_dir": project_dir,
                "chat_id": chat_id,
                "path": child,
                "jsonl_path": main,
                "folder_bytes": folder_bytes,
                "jsonl_bytes": jsonl_bytes,
                "messages": count_lines(main) if main else 0,
                "title": title_from_jsonl(main) if main else "(no jsonl)",
            }
        )
    return chats


def discover_claude_chats(cwd=None):
    if not paths.CLAUDE_PROJECTS.is_dir():
        return []
    chats = []
    for child in sorted(paths.CLAUDE_PROJECTS.iterdir()):
        if not child.is_dir():
            continue
        for jsonl in sorted(child.glob("*.jsonl")):
            chat_id = jsonl.stem
            folder_bytes = jsonl.stat().st_size
            chats.append(
                {
                    "tool": "claude",
                    "project": child.name,
                    "chat_id": chat_id,
                    "path": jsonl,
                    "jsonl_path": jsonl,
                    "folder_bytes": folder_bytes,
                    "jsonl_bytes": folder_bytes,
                    "messages": count_lines(jsonl),
                    "title": title_from_jsonl(jsonl),
                }
            )
    return chats


def discover_codex_chats():
    if not paths.CODEX_SESSIONS.is_dir():
        return []
    chats = []
    for path in sorted(paths.CODEX_SESSIONS.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix not in (".jsonl", ".json"):
            continue
        chat_id = path.stem
        size = path.stat().st_size
        entry = {
            "tool": "codex",
            "project": path.parent.name,
            "chat_id": chat_id,
            "path": path,
            "jsonl_path": path,
            "folder_bytes": size,
            "jsonl_bytes": size,
            "messages": count_lines(path),
            "title": title_from_jsonl(path),
        }
        entry["ui_id"] = codex_thread_id(entry)
        chats.append(entry)
    return chats


def cursor_project_dirs():
    if not paths.CURSOR_PROJECTS.is_dir():
        return []
    return [
        child
        for child in sorted(paths.CURSOR_PROJECTS.iterdir())
        if child.is_dir() and (child / "agent-transcripts").is_dir()
    ]


def collect_chats(cwd, all_projects=False):
    chats = []
    if all_projects:
        for child in cursor_project_dirs():
            chats.extend(discover_cursor_chats(child))
        chats.extend(discover_claude_chats())
        chats.extend(discover_codex_chats())
        return chats

    project_dir = cursor_project_dir_for(cwd)
    if project_dir and (project_dir / "agent-transcripts").is_dir():
        chats.extend(discover_cursor_chats(project_dir))
    else:
        chats.extend(discover_claude_chats(cwd))
        chats.extend(discover_codex_chats())
    return chats


def over_threshold(chat, cfg):
    return (
        chat["folder_bytes"] >= cfg["folder_threshold_bytes"]
        or chat["jsonl_bytes"] >= cfg["jsonl_threshold_bytes"]
    )


def is_dismissed(chat, state):
    key = f"{chat['tool']}:{chat['chat_id']}"
    return key in state.get("dismissed", {})


def file_link_target(chat):
    path = chat.get("jsonl_path") or chat.get("path")
    if not path:
        return ""
    return Path(path).resolve().as_uri()


def codex_thread_id(chat):
    if chat.get("ui_id"):
        return str(chat["ui_id"])
    path = chat.get("jsonl_path") or chat.get("path")
    if path and Path(path).is_file():
        try:
            with Path(path).open("r", encoding="utf-8", errors="replace") as fh:
                for _ in range(40):
                    line = fh.readline()
                    if not line:
                        break
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    payload = obj.get("payload") if isinstance(obj, dict) else None
                    if isinstance(payload, dict) and payload.get("id"):
                        return str(payload["id"])
                    if isinstance(obj, dict) and obj.get("type") == "session_meta":
                        meta = obj.get("payload") or obj
                        if isinstance(meta, dict) and meta.get("id"):
                            return str(meta["id"])
                    if isinstance(obj, dict) and obj.get("id") and "session" in str(obj.get("type", "")).lower():
                        return str(obj["id"])
        except OSError:
            pass
    stem = str(chat.get("chat_id") or "")
    m = re.search(
        r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$",
        stem,
        re.I,
    )
    if m:
        return m.group(1)
    return stem


def ui_link_target(chat):
    tool = chat.get("tool")
    if tool == "claude":
        return f"claude://code/{chat['chat_id']}"
    if tool == "codex":
        return f"codex://threads/{codex_thread_id(chat)}"
    return file_link_target(chat)


def title_md_link(chat):
    title = md_cell(chat.get("title") or "(no title)")
    href = ui_link_target(chat)
    if not href:
        return f"**{title}**"
    return f"[**{title}**]({href})"


def ref_md_link(chat):
    label = short_ref(chat["chat_id"])
    href = file_link_target(chat)
    if not href:
        return f"`{label}`"
    return f"[`{label}`]({href})"


def ranked_chats(cwd, all_projects=False):
    chats = collect_chats(cwd, all_projects=all_projects)
    chats.sort(key=lambda c: c["folder_bytes"], reverse=True)
    return chats


def parse_rank_spec(spec):
    spec = str(spec).strip()
    if "-" in spec:
        a, b = spec.split("-", 1)
        start, end = int(a), int(b)
    else:
        start = end = int(spec)
    if start < 1 or end < start:
        raise SystemExit(f"invalid --rank {spec!r}; use e.g. 1-5 or 3")
    return start, end


def select_ranked(chats, top=None, rank=None):
    if top is not None and rank is not None:
        raise SystemExit("use only one of --top or --rank")
    if top is not None:
        if top < 1:
            raise SystemExit("--top must be >= 1")
        return list(enumerate(chats[:top], 1))
    if rank is not None:
        start, end = parse_rank_spec(rank)
        return [(i, chats[i - 1]) for i in range(start, min(end, len(chats)) + 1)]
    return list(enumerate(chats, 1))


def find_chat(chat_id, cwd, chats=None):
    needle = str(chat_id).rstrip("…").rstrip(".")
    pool = chats if chats is not None else collect_chats(cwd, all_projects=True)
    exact = [c for c in pool if c["chat_id"] == chat_id]
    if not exact:
        exact = [c for c in pool if c["chat_id"] == needle]
    if exact:
        matches = exact
    else:
        matches = [c for c in pool if c["chat_id"].startswith(needle)]
    if not matches and chats is None:
        local = collect_chats(cwd, all_projects=False)
        return find_chat(chat_id, cwd, chats=local)
    if not matches:
        raise SystemExit(f"chat not found: {chat_id}")
    if len(matches) > 1 and not exact:
        ids = ", ".join(short_ref(c["chat_id"]) for c in matches[:8])
        raise SystemExit(f"ambiguous ref {chat_id!r}; matches: {ids}")
    if len(matches) > 1:
        cursor_hits = [c for c in matches if c["tool"] == "cursor"]
        if cursor_hits:
            return cursor_hits[0]
    return matches[0]


def resolve_targets(args, cwd, cfg):
    chats = ranked_chats(cwd, all_projects=getattr(args, "all", False))
    top = getattr(args, "top", None)
    rank = getattr(args, "rank", None)
    ids = getattr(args, "chat_ids", None) or []
    if getattr(args, "chat_id", None):
        ids = list(ids) + [args.chat_id]
    if top or rank:
        selected = select_ranked(chats, top=top, rank=rank)
        return [(rank_i, chat) for rank_i, chat in selected]
    if ids:
        out = []
        for raw in ids:
            chat = find_chat(raw, cwd, chats=chats)
            rank_i = next((i for i, c in enumerate(chats, 1) if c["chat_id"] == chat["chat_id"]), 0)
            out.append((rank_i, chat))
        return out
    raise SystemExit("provide chat id(s), or --top N, or --rank A-B")
