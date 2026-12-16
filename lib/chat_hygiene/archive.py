import json
import os
import re
import shutil
import zipfile
from datetime import date
from pathlib import Path

from . import paths
from .chats import find_chat, title_md_link, unescape_json_fragment
from .common import human_bytes, redact, short_ref

MANIFEST_NAME = "CHAT_HYGIENE_MANIFEST.json"


def extract_turns(jsonl_path, head_n, tail_n):
    if not jsonl_path or not jsonl_path.is_file():
        return []
    turns = []
    with jsonl_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            role = "unknown"
            if '"role":"user"' in line or "user_query" in line:
                role = "user"
            elif '"role":"assistant"' in line:
                role = "assistant"
            text = ""
            m = re.search(r"<user_query>\s*(.*?)\s*</user_query>", line, re.DOTALL)
            if m:
                text = unescape_json_fragment(m.group(1))
            else:
                m2 = re.search(r'"text"\s*:\s*"((?:\\.|[^"\\])*)"', line)
                if m2:
                    text = unescape_json_fragment(m2.group(1))
            text = redact(re.sub(r"\s+", " ", text).strip())
            if not text:
                text = f"[{role} turn, {len(line)} chars raw]"
            if len(text) > 800:
                text = text[:799] + "…"
            turns.append((role, text))
    if len(turns) <= head_n + tail_n:
        return turns
    return turns[:head_n] + [("…", f"[{len(turns) - head_n - tail_n} turns omitted]")] + turns[-tail_n:]


def print_snip(chat, cfg):
    print(f"# Snip `{short_ref(chat['chat_id'])}`")
    print(f"title: {title_md_link(chat)}")
    print(f"full_id: `{chat['chat_id']}`")
    print(f"original_path: `{Path(chat['path']).resolve()}`")
    print(f"folder: {human_bytes(chat['folder_bytes'])}")
    print(f"jsonl: {human_bytes(chat['jsonl_bytes'])}")
    print()
    turns = extract_turns(
        chat["jsonl_path"],
        cfg["extract_head_turns"],
        cfg["extract_tail_turns"],
    )
    for role, text in turns:
        print(f"## {role}")
        print(text)
        print()


def render_template(template_text, mapping):
    out = template_text
    for key, value in mapping.items():
        out = out.replace("{{" + key + "}}", str(value))
    return out


def build_manifest(chat, backup_zip, summary_dest, manifest_path):
    original = Path(chat["path"]).resolve()
    jsonl = Path(chat["jsonl_path"]).resolve() if chat.get("jsonl_path") else None
    kind = "file" if original.is_file() else "directory"
    return {
        "schema": "chat-hygiene/v1",
        "chat_id": chat["chat_id"],
        "tool": chat["tool"],
        "project": chat["project"],
        "title": chat.get("title") or "",
        "compressed_at": date.today().isoformat(),
        "original_path": str(original),
        "original_jsonl_path": str(jsonl) if jsonl else "",
        "original_kind": kind,
        "original_parent": str(original.parent),
        "backup_zip": str(backup_zip),
        "manifest_path": str(manifest_path),
        "summary_path": str(summary_dest),
        "folder_bytes": chat["folder_bytes"],
        "jsonl_bytes": chat["jsonl_bytes"],
        "messages": chat.get("messages", 0),
    }


def write_zip_with_manifest(src, dest_zip, manifest, extra_files=None):
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        for arcname, file_path in (extra_files or {}).items():
            zf.write(file_path, arcname=arcname)
        src = Path(src)
        if src.is_file():
            zf.write(src, arcname=src.name)
            return
        for root, _dirs, files in os.walk(src):
            for name in files:
                fp = Path(root) / name
                arc = fp.relative_to(src.parent)
                zf.write(fp, arcname=str(arc))


def clear_dir_contents(path):
    path = Path(path)
    if path.is_file():
        path.unlink()
        return
    for child in list(path.iterdir()):
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def resolve_summary_file(chat, args):
    if getattr(args, "summary", None):
        path = paths.expand(args.summary)
        if path.is_file():
            return path
        raise SystemExit(f"summary file not found: {path}")
    summary_dir = getattr(args, "summary_dir", None)
    if summary_dir:
        root = paths.expand(summary_dir)
        candidates = [
            root / f"{chat['chat_id']}.md",
            root / f"{short_ref(chat['chat_id']).rstrip('…')}.md",
            root / f"{chat['chat_id'][:8]}.md",
        ]
        for path in candidates:
            if path.is_file():
                return path
        raise SystemExit(
            f"no summary for `{short_ref(chat['chat_id'])}` under {root} "
            f"(expected {chat['chat_id']}.md)"
        )
    raise SystemExit(
        "compress needs an input summary: pass --summary <file.md> "
        "(single chat) or --summary-dir <dir> (batch; one <chat-id>.md per chat)"
    )


def append_restore_block(summary_text, manifest):
    block = (
        "\n\n## Backup / restore\n\n"
        f"- **From (original path):** `{manifest['original_path']}`\n"
        f"- **To (zip):** `{manifest['backup_zip']}`\n"
        f"- **Manifest:** `{manifest['manifest_path']}`\n"
        f"- **Expand with:** `chat-hygiene expand --zip {manifest['backup_zip']}`\n"
    )
    if re.search(r"(?im)^##\s+backup\s*/\s*restore\s*$", summary_text):
        return summary_text
    return summary_text.rstrip() + block


def archive_targets(chat, cfg):
    backup_root = paths.expand(cfg["backup_root"])
    summary_root = paths.expand(cfg["summary_root"])
    day = date.today().strftime("%Y%m%d")
    backup_zip = backup_root / chat["tool"] / chat["project"] / f"{chat['chat_id']}-{day}.zip"
    manifest_path = backup_zip.with_suffix(".manifest.json")
    summary_dest = summary_root / chat["tool"] / chat["project"] / f"{chat['chat_id']}.md"
    return backup_zip, manifest_path, summary_dest


def compress_one(chat, summary_src, cfg, db_part=None):
    summary_text = summary_src.read_text(encoding="utf-8")
    if len(summary_text.encode("utf-8")) > 64 * 1024:
        raise SystemExit(
            f"summary too large for `{short_ref(chat['chat_id'])}` (>64KB); keep ultra-squeeze under a few KB"
        )

    backup_zip, manifest_path, summary_dest = archive_targets(chat, cfg)
    original = Path(chat["path"]).resolve()

    manifest = build_manifest(chat, backup_zip, summary_dest, manifest_path)
    extra = {}
    if db_part is not None:
        manifest["db"] = db_part["manifest"]
        extra[db_part["arcname"]] = db_part["file"]
    print(f"compress `{short_ref(chat['chat_id'])}`")
    print(f"  from: {original}")
    print(f"  to:   {backup_zip}")
    write_zip_with_manifest(chat["path"], backup_zip, manifest, extra)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"  manifest: {manifest_path}")

    summary_dest.parent.mkdir(parents=True, exist_ok=True)
    summary_text = append_restore_block(summary_text, manifest)
    summary_dest.write_text(summary_text, encoding="utf-8")
    print(f"  summary: {summary_dest}")

    stub_template = (paths.SHARE / "templates" / "stub.jsonl").read_text(encoding="utf-8")
    stub = render_template(
        stub_template,
        {
            "summary_path": str(summary_dest),
            "backup_path": str(backup_zip),
            "manifest_path": str(manifest_path),
            "original_path": str(original),
            "chat_id": chat["chat_id"],
        },
    )

    if chat["tool"] == "cursor":
        chat_dir = Path(chat["path"])
        clear_dir_contents(chat_dir)
        main = chat_dir / f"{chat['chat_id']}.jsonl"
        main.write_text(stub, encoding="utf-8")
        print(f"  stub: {main}")
    else:
        path = Path(chat["path"])
        if path.is_file():
            path.write_text(stub, encoding="utf-8")
            print(f"  stub: {path}")
        else:
            clear_dir_contents(path)
            (path / f"{chat['chat_id']}.jsonl").write_text(stub, encoding="utf-8")
    return manifest


def load_manifest_from_zip(zip_file):
    with zipfile.ZipFile(zip_file, "r") as zf:
        if MANIFEST_NAME in zf.namelist():
            return json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
    sidecar = zip_file.with_suffix(".manifest.json")
    if sidecar.is_file():
        return json.loads(sidecar.read_text(encoding="utf-8"))
    return None


def member_files_excluding_manifest(zf, skip=()):
    return [
        n for n in zf.namelist()
        if n != MANIFEST_NAME and not n.endswith("/") and n not in skip
    ]


def expand_zip(zip_file, chat_id, cwd, skip=()):
    manifest = load_manifest_from_zip(zip_file)
    if chat_id and manifest and manifest.get("chat_id"):
        needle = str(chat_id).rstrip("…").rstrip(".")
        full = str(manifest["chat_id"])
        if not (full == needle or full.startswith(needle) or needle in full):
            raise SystemExit(f"zip chat_id {full} does not match requested {chat_id}")

    if manifest and manifest.get("original_path"):
        original = Path(manifest["original_path"])
        kind = manifest.get("original_kind") or ("file" if original.suffix else "directory")
        print("expand using manifest")
        print(f"  from zip: {zip_file}")
        print(f"  to original: {original}")
        print(f"  kind: {kind}")

        with zipfile.ZipFile(zip_file, "r") as zf:
            members = member_files_excluding_manifest(zf, skip)
            if kind == "file":
                original.parent.mkdir(parents=True, exist_ok=True)
                if original.exists():
                    if original.is_dir():
                        clear_dir_contents(original)
                        original.rmdir()
                    else:
                        original.unlink()
                if len(members) == 1:
                    with zf.open(members[0]) as src, original.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                else:
                    for name in members:
                        target = original.parent / Path(name).name
                        with zf.open(name) as src, target.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
            else:
                if original.exists():
                    if original.is_file():
                        original.unlink()
                    else:
                        clear_dir_contents(original)
                else:
                    original.mkdir(parents=True, exist_ok=True)
                parent = original.parent
                for name in members:
                    info = zf.getinfo(name)
                    out = parent / name
                    if str(out.resolve()).startswith(str(parent.resolve())):
                        out.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info) as src, out.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
        print(f"expand complete -> {original}")
        return manifest

    if not chat_id:
        raise SystemExit(
            "zip has no CHAT_HYGIENE_MANIFEST.json / sidecar; pass chat id and we restore via live path lookup"
        )
    chat = find_chat(chat_id, cwd)
    dest = Path(chat["path"]).resolve()
    print("expand without manifest (legacy)")
    print(f"  from zip: {zip_file}")
    print(f"  to: {dest}")
    if dest.is_file():
        parent = dest.parent
        dest.unlink()
        with zipfile.ZipFile(zip_file, "r") as zf:
            for name in member_files_excluding_manifest(zf, skip):
                out = parent / Path(name).name
                with zf.open(name) as src, out.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
        print(f"expand complete -> {parent}")
        return manifest
    if dest.exists():
        clear_dir_contents(dest)
    else:
        dest.mkdir(parents=True, exist_ok=True)
    parent = dest.parent
    with zipfile.ZipFile(zip_file, "r") as zf:
        for name in member_files_excluding_manifest(zf, skip):
            out = parent / name
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, out.open("wb") as dst:
                shutil.copyfileobj(src, dst)
    print(f"expand complete -> {dest}")
    return manifest
