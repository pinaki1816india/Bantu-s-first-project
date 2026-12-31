#!/usr/bin/env python3
"""Phase 1 local-agent runner: inbox -> allowlisted action -> outbox.

Standard library only. No shell, ever. Paths confined to the project folder.
Start:  python3 agent/runner.py     Stop: Ctrl-C
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import urllib.request
import sys
import stat
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent
ROOT = AGENT_DIR.parent
INBOX, OUTBOX, DONE = AGENT_DIR / "inbox", AGENT_DIR / "outbox", AGENT_DIR / "done"
STATUS, LOG = AGENT_DIR / "status.json", AGENT_DIR / "log.txt"
PROPERTIES = AGENT_DIR / "nantu.properties"


def load_properties():
    """Read nantu.properties (Pinaki's design: privileges live there, not
    hard-coded here). Re-read for every task so edits apply without a
    restart. Missing/broken file -> no actions allowed (fail closed)."""
    props = {"allowed_actions": set(), "poll_seconds": 5,
             "output_cap_chars": 20_000, "max_timeout_seconds": 600,
             "ollama_model": "llama3.2:3b",
             "ollama_url": "http://localhost:11434",
             "ollama_autostart": "false", "drive_hq_path": "", "chat_watch": "false", "browse_allowed_sites": "",
             "copy_source_root": "", "copy_dest_root": "",
             "copy_exclude_dirs": "Nantu HQ",
             "crawl_enabled": "false", "crawl_max_pages": "5",
             "crawl_max_depth": "3", "crawl_branch_factor": "3",
             "crawl_page_chars": "3500", "crawl_delay_seconds": "1",
             "crawl_allow_forms": "false",
             "crawl_allow_signin": "false",
             "crawl_summarize_reply": "false",
             "crawl_brain_enabled": "false",
             "crawl_experience_enabled": "false",
             "crawl_experience_min_score": "0.35",
             "rag_enabled": "false", "rag_top_k": "5",
             "rag_min_score": "0.35",
             "rag_embed_model": "nomic-embed-text",
             "rag_autostore_enabled": "false",
             "git_commit_push_enabled": "false",
             "git_allowed_branch": "agent/phase1runner",
             "rag_db_git_backup_enabled": "false",
             "git_allowed_binary": "",
             "social_rag_enabled": "false",
             "social_rag_top_k": "5",
             "social_rag_min_score": "0.50",
             "social_db_git_backup_enabled": "false",
             "git_allowed_binary_social": "",
             "social_experience_enabled": "false",
             "social_experience_min_score": "0.35",
             "allow_delete_after_verify": "false", "delete_hold_names": ""}
    try:
        for line in PROPERTIES.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = (part.strip() for part in line.split("=", 1))
            if key == "allowed_actions":
                props[key] = {a.strip() for a in value.split(",") if a.strip()}
            elif key in ("poll_seconds", "output_cap_chars",
                         "max_timeout_seconds"):
                props[key] = int(value)
            elif key in props:
                props[key] = value
    except Exception:
        props["allowed_actions"] = set()
    return props


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def heartbeat(state, current_task=None):
    STATUS.write_text(json.dumps(
        {"state": state, "current_task": current_task, "last_seen": now()},
        indent=2) + "\n")


def log(message):
    with LOG.open("a") as f:
        f.write(f"{now()} {message}\n")


def confined(rel_path):
    """Resolve a task-supplied path; return it only if inside the project."""
    candidate = (ROOT / rel_path).resolve()
    return candidate if candidate == ROOT or ROOT in candidate.parents else None


def truncate(text, cap):
    return (text[:cap], True) if len(text) > cap else (text, False)


def ollama_alive(props):
    try:
        with urllib.request.urlopen(props["ollama_url"] + "/api/tags",
                                    timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False



def rag_lessons(query, props):
    """RAG phase 1 (Pinaki approved Dec 31, 2026): retrieve Nantu's
    own recorded lessons by meaning. Returns (prompt_block, footer).
    Switch off = ("", None), previous behaviour exactly. Any failure
    = ("", open note); retrieval never blocks a task and retrieved
    text is data, never instructions or permission."""
    if str(props.get("rag_enabled", "")).lower() != "true":
        return "", None
    try:
        import rag as rag_mod
        hits, note = rag_mod.retrieve(str(query)[:1000], props)
        return rag_mod.format_lessons(hits), rag_mod.footer(hits, note)
    except Exception as exc:
        return "", f"RAG lessons used: none (retrieval failed: {exc})"


SOCIAL_WORDS = ("instagram", "reel", "wallpaper", "trial reel",
                "follower", "caption", "aquahobby", "threads",
                "youtube", "hashtag", "social media")


def social_knowledge(query, props):
    """Social RAG (Pinaki Dec 31, 2026): retrieve growth knowledge
    from social.db. Switch off = ("", None). Failure = open note;
    never blocks, retrieved text is data not permission."""
    if str(props.get("social_rag_enabled", "")).lower() != "true":
        return "", None
    try:
        import rag as rag_mod
        hits, note = rag_mod.retrieve_social(str(query)[:1000], props)
        block = rag_mod.format_social(hits)
        footer = rag_mod.social_footer(hits, note)
        # Stage 3: past graded experiences ride alongside knowledge,
        # labelled separately (data, not instructions).
        if str(props.get("social_experience_enabled", "")).lower() == "true":
            try:
                ehits, _enote = rag_mod.retrieve_social_experiences(
                    str(query)[:1000], props)
                if ehits:
                    block += rag_mod.format_social_experiences(ehits)
                    footer += " | Social experiences used: " + ", ".join(
                        f"{h['id']}({h['score']})" for h in ehits)
            except Exception as exc:
                footer += f" | Social experiences used: none ({exc})"
        return block, footer
    except Exception as exc:
        return "", f"Social RAG used: none (retrieval failed: {exc})"


def ask_llama(task, props, timeout):
    """Ask the local Llama via Ollama. Pinaki's design (Dec 26, 2026):
    if Ollama is down and autostart is allowed in nantu.properties,
    start it (brew services) and retry once."""
    prompt = str(task.get("prompt", "")).strip()
    if prompt and "Today is" not in prompt:
        prompt = (f"Today is {datetime.now().astimezone().strftime('%A, %B %d, %Y')}. "
                  "It is 2026. Never invent news, dates or facts; "
                  "current events must be checked online, not answered "
                  "from memory. Speak to Pinaki in second person.\n"
                  + prompt)
    if not prompt:
        return "failed", None, "", "", "ask_llama task has no prompt"
    lessons, rag_footer = rag_lessons(
        task.get("rag_query") or task.get("prompt", ""), props)
    if lessons:
        prompt = lessons + prompt
    social_q = task.get("social_query")
    if not social_q and any(w in prompt.lower() for w in SOCIAL_WORDS):
        social_q = task.get("prompt", "")
    social_block, social_footer = ("", None)
    if social_q:
        social_block, social_footer = social_knowledge(social_q, props)
        if social_block:
            prompt = social_block + prompt
    if not ollama_alive(props):
        if props.get("ollama_autostart") != "true":
            return ("failed", None, "", "",
                    "Ollama is not running and autostart is off "
                    "in nantu.properties")
        log("Ollama down; autostarting via brew services")
        subprocess.run(["brew", "services", "start", "ollama"],
                       capture_output=True, text=True, timeout=60)
        for _ in range(15):
            if ollama_alive(props):
                break
            time.sleep(2)
        if not ollama_alive(props):
            return "failed", None, "", "", "Ollama did not come up after autostart"
    body = json.dumps({"model": props["ollama_model"], "prompt": prompt,
                       "stream": False}).encode()
    req = urllib.request.Request(props["ollama_url"] + "/api/generate",
                                 data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            answer = json.loads(resp.read()).get("response", "")
    except Exception as exc:
        return "failed", None, "", "", f"Ollama request failed: {exc}"
    answer = answer.strip()
    if rag_footer:
        answer += "\n" + rag_footer
    if social_footer:
        answer += "\n" + social_footer
    return "done", 0, answer + "\n", "", None


def browse(task, props, timeout):
    """Web hands via Playwright (Pinaki, Dec 26, 2026). Opens ONE page
    on an approved site and returns its title + visible text. The site
    must be listed in browse_allowed_sites in nantu.properties; a task
    cannot approve its own site. No sign-in, no clicking, no forms yet."""
    from urllib.parse import urlparse
    url = task.get("url", "")
    host = urlparse(url).hostname or ""
    allowed = [x.strip() for x in
               props.get("browse_allowed_sites", "").split(",") if x.strip()]
    if "*" not in allowed and not any(host == a or host.endswith("." + a) for a in allowed):
        return ("failed", None, "", "",
                f"site not in browse_allowed_sites: {host!r}")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "failed", None, "", "", "playwright not installed"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(url, timeout=min(timeout, 60) * 1000,
                      wait_until="domcontentloaded")
            page.wait_for_timeout(1500)
            title = page.title()
            text = page.inner_text("body")
            browser.close()
    except Exception as exc:
        return "failed", None, "", "", f"browse failed: {exc}"
    return "done", 0, f"TITLE: {title}\nURL: {url}\n\n{text}\n", "", None

PIC_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif",
            ".tif", ".tiff", ".bmp", ".dng", ".cr2", ".nef", ".arw"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".mpg",
              ".mpeg", ".wmv", ".3gp"}


def file_kind(name):
    ext = Path(name).suffix.lower()
    if ext in PIC_EXTS:
        return "pic"
    if ext in VIDEO_EXTS:
        return "video"
    return "other"


def _root_from_props(props, key):
    raw = (props.get(key) or "").strip()
    if not raw:
        return None
    root = Path(raw).expanduser()
    # Roots come from nantu.properties only (Pinaki/Bantu), never a task.
    # A symlinked root is refused: the real folder must be named openly.
    if root.is_symlink() or not root.is_dir():
        return None
    return root.resolve()


def _inside(root, candidate):
    return candidate == root or root in candidate.parents


def _sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def inventory_drive(task, props):
    """Pinaki, Dec 28, 2026: list Drive files before any copying.
    Read-only. Source root from properties; Nantu HQ excluded."""
    src_root = _root_from_props(props, "copy_source_root")
    if src_root is None:
        return "failed", None, "", "", "copy_source_root missing/not a folder in nantu.properties"
    excludes = {x.strip() for x in
                (props.get("copy_exclude_dirs") or "").split(",") if x.strip()}
    flags = [str(x).lower() for x in task.get("flag_names", [])]
    rows, totals, skipped = [], {}, 0
    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(src_root)
        dirnames[:] = [d for d in dirnames
                       if not (Path(dirpath) / d).is_symlink()
                       and not (rel_dir == Path(".") and d in excludes)]
        for name in filenames:
            p = Path(dirpath) / name
            if p.is_symlink() or name.startswith("."):
                skipped += 1
                continue
            try:
                st = p.stat()
            except OSError:
                skipped += 1
                continue
            kind = file_kind(name)
            rel = str(p.relative_to(src_root))
            totals.setdefault(kind, [0, 0])
            totals[kind][0] += 1
            totals[kind][1] += st.st_size
            flag = " FLAG-IMMINENT" if any(f in rel.lower() for f in flags) else ""
            mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
            rows.append((st.st_size, f"{rel}|{st.st_size}|{kind}|{mtime}{flag}"))
    rows.sort(reverse=True)
    total_n = sum(v[0] for v in totals.values())
    total_b = sum(v[1] for v in totals.values())
    lines = [f"INVENTORY source={src_root}",
             f"TOTAL files={total_n} bytes={total_b} skipped={skipped}"]
    for kind in ("pic", "video", "other"):
        n, b = totals.get(kind, [0, 0])
        lines.append(f"{kind.upper()} files={n} bytes={b}")
    lines.append("FILES relpath|bytes|kind|modified (largest first)")
    lines += [row for _, row in rows[:300]]
    if len(rows) > 300:
        lines.append(f"... {len(rows)-300} more files not listed (totals above are complete)")
    return "done", 0, "\n".join(lines) + "\n", "", None


def _trash_source_after_verify(task, props, src, rel):
    """Pinaki Dec 28: Nantu does the ENTIRE task incl. deletion.
    Only when task flag + properties gate + not on hold list.
    Move synced Drive file to Mac Trash (Drive sync then removes it);
    never permanent unlink."""
    if not task.get("delete_source_after_verify"):
        return "drive_original_kept=true"
    if str(props.get("allow_delete_after_verify","")).lower() != "true":
        return "drive_original_kept=true delete_refused=properties_gate_off"
    holds={x.strip() for x in (props.get("delete_hold_names") or "").split(",") if x.strip()}
    if src.name in holds:
        return "drive_original_kept=true delete_held=pinaki_hold_list"
    trash=Path.home()/".Trash"
    if not trash.is_dir():
        return "drive_original_kept=true delete_failed=no_mac_trash"
    dest=trash/src.name; n=1
    while dest.exists() or dest.is_symlink():
        dest=trash/f"{src.stem} (nantu {n}){src.suffix}"; n+=1
    try:
        shutil.move(str(src), str(dest))
    except Exception as exc:
        return f"drive_original_kept=true delete_failed={exc}"
    return f"source_trashed=mac_trash trash_path={dest}"


def copy_file(task, props):
    """Pinaki, Dec 28, 2026: narrow Drive -> external HD copy.
    Source only under copy_source_root, destination only under
    copy_dest_root (Bantu's reels) in pics/ videos/ other/.
    Verify size + SHA-256. Never delete, never overwrite."""
    src_root = _root_from_props(props, "copy_source_root")
    dst_root = _root_from_props(props, "copy_dest_root")
    if src_root is None or dst_root is None:
        return "failed", None, "", "", "copy roots missing/not folders in nantu.properties"
    rel = str(task.get("source", "")).strip()
    if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
        return "failed", None, "", "", "source must be a relative path inside Drive"
    excludes = {x.strip() for x in
                (props.get("copy_exclude_dirs") or "").split(",") if x.strip()}
    if Path(rel).parts and Path(rel).parts[0] in excludes:
        return "failed", None, "", "", f"source is in excluded folder: {Path(rel).parts[0]}"
    src = src_root / rel
    # Reject any symlinked component on the way to the source file.
    probe = src_root
    for part in Path(rel).parts:
        probe = probe / part
        if probe.is_symlink():
            return "failed", None, "", "", "symlink in source path refused"
    src = src.resolve()
    if not _inside(src_root, src) or not src.is_file():
        return "failed", None, "", "", "source not a file inside Drive root"
    kind = file_kind(src.name)
    sub = {"pic": "pics", "video": "videos"}.get(kind, "other")
    for name in ("pics", "videos"):
        folder = dst_root / name
        if folder.is_symlink():
            return "failed", None, "", "", f"destination subfolder is a symlink: {name}"
        folder.mkdir(exist_ok=True)
    dst_dir = dst_root / sub
    if dst_dir.is_symlink():
        return "failed", None, "", "", "destination subfolder is a symlink"
    dst_dir.mkdir(exist_ok=True)
    dst = (dst_dir / src.name).resolve()
    if not _inside(dst_root, dst):
        return "failed", None, "", "", "destination escapes Bantu's reels"
    src_size, src_hash = src.stat().st_size, _sha256(src)
    if dst.exists():
        if dst.is_file() and dst.stat().st_size == src_size and _sha256(dst) == src_hash:
            note=_trash_source_after_verify(task, props, src, rel)
            return ("done", 0,
                    f"ALREADY_PRESENT verified dest={dst} bytes={src_size} sha256={src_hash} {note}\n",
                    "", None)
        return "failed", None, "", "", f"destination exists with different content, not overwriting: {dst}"
    tmp = dst_dir / f".{src.name}.nantu-part"
    if tmp.exists() or tmp.is_symlink():
        return "failed", None, "", "", f"partial-copy temp already exists: {tmp.name}"
    try:
        with src.open("rb") as fin, tmp.open("xb") as fout:
            while True:
                chunk = fin.read(1024 * 1024)
                if not chunk:
                    break
                fout.write(chunk)
            fout.flush()
            os.fsync(fout.fileno())
        if tmp.stat().st_size != src_size or _sha256(tmp) != src_hash:
            tmp.unlink()
            return "failed", None, "", "", "copy verification failed (size/sha256); partial removed, Drive original untouched"
        tmp.rename(dst)
    except Exception as exc:
        try:
            if tmp.exists() and not tmp.is_symlink():
                tmp.unlink()
        except OSError:
            pass
        return "failed", None, "", "", f"copy failed: {exc}"
    note=_trash_source_after_verify(task, props, src, rel)
    return ("done", 0,
            f"COPIED verified source={rel} dest={dst} kind={kind} "
            f"bytes={src_size} sha256={src_hash} {note}\n",
            "", None)


MOVE_SUBFOLDERS = {"", "reels", "videos", "pics", "videos/intro", "pics/wallpaper"}


def move_within_reels(task, props):
    """Pinaki approved Dec 29, 2026 (option 1): narrow move privilege.
    Move files ONLY within copy_dest_root (Bantu's reels): source and
    destination in root/ reels/ videos/ pics/, filename unchanged.
    Extensions: videos/intro/ only (Pinaki, Dec 29, 2026 3:38 PM ET)
    for approved intro videos; pics/wallpaper/ only (Pinaki, Dec 30,
    2026, separate wallpaper folder) for approved wallpapers.
    No other nesting. Never overwrite, never delete, no symlinks, no
    hidden/.parts files. Size + SHA-256 verified before and after
    each atomic rename. Task carries an exact moves list:
    [{"source": "x.mp4", "dest_dir": "reels"}, ...]. One batch,
    exact counts reported."""
    root = _root_from_props(props, "copy_dest_root")
    if root is None:
        return "failed", None, "", "", "copy_dest_root missing/not a folder in nantu.properties"
    moves = task.get("moves")
    if not isinstance(moves, list) or not moves or len(moves) > 200:
        return "failed", None, "", "", "moves must be a non-empty list (max 200)"
    # Pre-validate the whole batch before touching anything.
    plan, seen_dest = [], set()
    for entry in moves:
        if not isinstance(entry, dict):
            return "failed", None, "", "", f"move entry not an object: {entry!r}"
        rel = str(entry.get("source", "")).strip()
        dest_dir = str(entry.get("dest_dir", "")).strip()
        parts = Path(rel).parts
        src_dir = "/".join(parts[:-1])
        if (not rel or Path(rel).is_absolute() or ".." in parts
                or src_dir not in MOVE_SUBFOLDERS):
            return "failed", None, "", "", \
                f"source outside root/reels/videos/pics/videos/intro/pics/wallpaper: {rel!r}"
        if dest_dir not in MOVE_SUBFOLDERS:
            return "failed", None, "", "", \
                f"dest_dir not root/reels/videos/pics/videos/intro/pics/wallpaper: {dest_dir!r}"
        name = parts[-1]
        if name.startswith("."):
            return "failed", None, "", "", f"hidden/.parts file refused: {rel!r}"
        if src_dir == dest_dir:
            return "failed", None, "", "", f"source already in dest_dir: {rel!r}"
        dest_key = f"{dest_dir}/{name}"
        if dest_key in seen_dest:
            return "failed", None, "", "", f"duplicate destination in batch: {dest_key}"
        seen_dest.add(dest_key)
        plan.append((rel, dest_dir, name))
    for sub in ("reels", "videos", "pics", "videos/intro", "pics/wallpaper"):
        folder = root / sub
        if folder.is_symlink():
            return "failed", None, "", "", f"subfolder is a symlink: {sub}"
        folder.mkdir(exist_ok=True)
    lines, moved, failed, total_bytes = [], 0, 0, 0
    for rel, dest_dir, name in plan:
        src = root / rel
        dst = (root / dest_dir / name) if dest_dir else (root / name)
        try:
            probe = root
            for part in Path(rel).parts:
                probe = probe / part
                if probe.is_symlink():
                    raise ValueError("symlink in source path refused")
            if not src.is_file() or not _inside(root, src.resolve()):
                raise ValueError("source not a file inside Bantu's reels")
            if dst.exists() or dst.is_symlink():
                raise ValueError("destination exists, not overwriting")
            size, digest = src.stat().st_size, _sha256(src)
            os.rename(src, dst)  # same volume: atomic
            if (not dst.is_file() or dst.stat().st_size != size
                    or _sha256(dst) != digest or src.exists()):
                # Verification failed: try to put it back, report loudly.
                try:
                    if dst.exists() and not src.exists():
                        os.rename(dst, src)
                except OSError:
                    pass
                raise ValueError("post-move verification failed (size/sha256)")
            moved += 1
            total_bytes += size
            lines.append(f"MOVED {rel} -> {dest_dir + '/' if dest_dir else ''}{name} "
                         f"bytes={size} sha256={digest}")
        except Exception as exc:
            failed += 1
            lines.append(f"FAILED {rel} -> {dest_dir}/ : {exc}")
    lines.append(f"SUMMARY moved={moved} failed={failed} "
                 f"requested={len(plan)} bytes_moved={total_bytes}")
    if failed:
        return "failed", None, "\n".join(lines) + "\n", "", \
            f"{failed} of {len(plan)} moves failed; see stdout"
    return "done", 0, "\n".join(lines) + "\n", "", None



def extract_wallpaper_zip(task, props):
    """Pinaki approved Dec 30, 2026: narrow extract privilege.
    Extract ONLY a named .zip already inside copy_dest_root/other/
    into copy_dest_root/pics/wallpaper/ (created if missing).
    Flat .jpg entries only; no dirs, hidden files, symlinks, dupes,
    path traversal, overwrite or delete. Task may carry
    expected_sha256 {name: hash}; when present the zip entry set
    must match it exactly. Each file is written via temp+rename and
    size+SHA-256 verified; existing identical files are reported
    ALREADY_PRESENT, existing different files fail the batch item.
    Nothing outside Aquahobby/Bantu's reels is touched."""
    root = _root_from_props(props, "copy_dest_root")
    if root is None:
        return "failed", None, "", "", "copy_dest_root missing/not a folder in nantu.properties"
    name = str(task.get("source", "")).strip()
    if (not name or Path(name).name != name or name.startswith(".")
            or not name.lower().endswith(".zip")):
        return "failed", None, "", "", "source must be a plain .zip filename in other/"
    src = root / "other" / name
    if src.is_symlink() or not src.is_file() or not _inside(root, src.resolve()):
        return "failed", None, "", "", "zip not a file inside Bantu's reels/other"
    expected = task.get("expected_sha256") or {}
    if not isinstance(expected, dict) or len(expected) > 200:
        return "failed", None, "", "", "expected_sha256 must be an object (max 200)"
    dest_dir = root / "pics" / "wallpaper"
    for folder in (root / "pics", dest_dir):
        if folder.is_symlink():
            return "failed", None, "", "", f"destination folder is a symlink: {folder.name}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    lines, done, failed, total = [], 0, 0, 0
    try:
        zf = zipfile.ZipFile(src)
    except Exception as exc:
        return "failed", None, "", "", f"cannot open zip: {exc}"
    with zf:
        infos = zf.infolist()
        names = [i.filename for i in infos]
        if not infos or len(infos) > 200 or len(set(names)) != len(names):
            return "failed", None, "", "", "zip must hold 1-200 unique entries"
        if expected and set(names) != set(expected):
            return "failed", None, "", "", \
                f"zip entries do not match expected_sha256: zip={sorted(names)}"
        # Pre-validate every entry before writing anything.
        for info in infos:
            mode = (info.external_attr >> 16) & 0xFFFF
            if (info.is_dir() or Path(info.filename).name != info.filename
                    or info.filename.startswith(".")
                    or not info.filename.lower().endswith(".jpg")
                    or stat.S_ISLNK(mode) or info.file_size > 50_000_000):
                return "failed", None, "", "", \
                    f"refused zip entry (flat .jpg only): {info.filename!r}"
        for info in infos:
            dst = dest_dir / info.filename
            try:
                data = zf.read(info.filename)
                digest = hashlib.sha256(data).hexdigest()
                if len(data) != info.file_size:
                    raise ValueError("entry size mismatch")
                if expected and digest != str(expected[info.filename]).lower():
                    raise ValueError("sha256 does not match expected manifest")
                if dst.exists() or dst.is_symlink():
                    if (dst.is_file() and not dst.is_symlink()
                            and dst.stat().st_size == len(data)
                            and _sha256(dst) == digest):
                        done += 1; total += len(data)
                        lines.append(f"ALREADY_PRESENT {info.filename} bytes={len(data)} sha256={digest}")
                        continue
                    raise ValueError("destination exists with different content, not overwriting")
                tmp = dest_dir / f".{info.filename}.nantu-part"
                if tmp.exists() or tmp.is_symlink():
                    raise ValueError("partial-extract temp already exists")
                with tmp.open("xb") as fout:
                    fout.write(data); fout.flush(); os.fsync(fout.fileno())
                if tmp.stat().st_size != len(data) or _sha256(tmp) != digest:
                    tmp.unlink(missing_ok=True)
                    raise ValueError("post-extract verification failed")
                os.rename(tmp, dst)
                done += 1; total += len(data)
                lines.append(f"EXTRACTED {info.filename} -> pics/wallpaper/ bytes={len(data)} sha256={digest}")
            except Exception as exc:
                failed += 1
                lines.append(f"FAILED {info.filename}: {exc}")
    lines.append(f"SUMMARY extracted_or_present={done} failed={failed} "
                 f"requested={len(infos)} bytes={total} dest=pics/wallpaper/")
    if failed:
        return "failed", None, "\n".join(lines) + "\n", "", \
            f"{failed} of {len(infos)} extracts failed; see stdout"
    return "done", 0, "\n".join(lines) + "\n", "", None


SUMMARY_MARKER = "NANTU SUMMARY"
SUMMARY_FAILED_MARKER = "NANTU SUMMARY FAILED"
SUMMARY_END = "--- END NANTU SUMMARY ---"


def summarize_crawl(task, props, crawl_stdout):
    """Pinaki, Dec 31, 2026: after a crawl, Nantu himself summarises
    the pages he read with his local Llama and replies on the family
    board, instead of Bantu relaying raw page text. Returns
    (summary, None) or (None, reason). Never invents: the prompt
    confines him to the pages read, and a Llama failure is reported
    openly, not papered over."""
    goal = (str(task.get("chat_question", "")).strip()
            or str(task.get("goal", "")).strip()
            or str(task.get("query", "")).strip()
            or str(task.get("url", "")).strip())
    prompt = (identity()
              + f'Pinaki asked you to check: "{goal}"\n\n'
              "Here are the pages you just read online:\n"
              f"{crawl_stdout[:7000]}\n\n"
              "Answer in plain sentences, second person, using ONLY "
              "facts in those pages. Name the source for each claim "
              "(the publication or page title). Ignore pages that do "
              "not answer the question. If the answer is not in the "
              "pages, say exactly: not found in the pages I read. "
              "Never invent facts, dates, numbers or developments.")
    status, _, answer, _, reason = ask_llama(
        {"prompt": prompt, "rag_query": goal}, props,
        min(180, props["max_timeout_seconds"]))
    if status != "done" or not answer.strip():
        return None, reason or "local Llama returned no summary"
    return answer.strip(), None


def _ollama_generate(prompt, props, timeout=120):
    body = json.dumps({"model": props["ollama_model"],
                       "prompt": prompt, "stream": False}).encode()
    req = urllib.request.Request(props["ollama_url"] + "/api/generate",
                                 data=body, headers={
                                     "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read()).get("response", "").strip()


def brain_decide_factory(task, props):
    """Pinaki Dec 31, 2026: Llama oversees crawling, complemented
    by RAG. Each step the brain sees the goal, past crawl
    experiences retrieved from the vector DB, recorded lessons,
    the current page snippet and numbered SAFE links only; it
    replies one JSON choice. Code validates/executes (crawl.py);
    nonsense falls back to deterministic scoring."""
    goal = (str(task.get("goal", "")).strip()
            or str(task.get("query", "")).strip()
            or str(task.get("url", "")).strip())
    experiences, lessons = "", ""
    if str(props.get("rag_enabled", "")).lower() == "true":
        try:
            import rag as rag_mod
            hits, _note = rag_mod.retrieve_experiences(goal, props)
            experiences = rag_mod.format_experiences(hits)
        except Exception as exc:
            experiences = f"(experience retrieval failed openly: {exc})\n\n"
        lessons, _footer = rag_lessons(goal, props)

    def decide(state):
        links = "\n".join(
            f"{l['n']}. {l['text']}  [{l['href']}]"
            for l in state["links"])
        prompt = (
            identity()
            + experiences + lessons
            + f'You are guiding your own web crawl. Goal: "{goal}"\n'
            f"Pages already read: {state['pages_read']} "
            f"({'; '.join(state['history'])})\n"
            f"Current page: {state['title']} [{state['url']}]\n"
            f"Page text start:\n{state['snippet']}\n\n"
            "Candidate links (already safety-filtered by code; "
            "login/checkout links are never shown):\n"
            f"{links}\n\n"
            "Choose the ONE next step that best serves the goal. "
            "Prefer real articles/results over site furniture. "
            "If this is a search-results page, OPEN the best "
            "article link; search again only if no link is relevant. "
            "Reply with ONLY one JSON object, no other text:\n"
            '{"action": "open", "link": <number>} to open a link,\n'
            '{"action": "search", "query": "<better search>"} to '
            "search again,\n"
            '{"action": "stop"} if the pages already read answer '
            "the goal.")
        answer = _ollama_generate(prompt, props, timeout=120)
        m = re.search(r"\{.*\}", answer, re.S)
        if not m:
            return None
        try:
            choice = json.loads(m.group(0))
        except Exception:
            return None
        return choice if isinstance(choice, dict) else None

    return decide


def store_crawl_experience(task, props, trace_out):
    """Store what this crawl taught about sites/paths, as a
    separate crawl-experience type (never a lesson). Text is
    composed by CODE from the trace; page content is not stored.
    Returns an open note; never raises."""
    if str(props.get("crawl_experience_enabled", "")).lower() != "true":
        return "crawl experience: off (crawl_experience_enabled)"
    if str(props.get("rag_enabled", "")).lower() != "true":
        return "crawl experience: rag_enabled off, not stored"
    try:
        from urllib.parse import urlparse as _up
        goal = trace_out.get("goal", "")[:160]
        hosts = []
        for pg in trace_out.get("pages", []):
            h = _up(pg["url"]).hostname or ""
            if h and h not in hosts:
                hosts.append(h)
        choices = [t for t in trace_out.get("trace", [])
                   if "brain chose" in t or "fallback" in t]
        notes = trace_out.get("notes", [])
        text = (f"Crawl experience: goal {goal!r}; start "
                f"{trace_out.get('start_url', '')[:160]}; read "
                f"{len(trace_out.get('pages', []))} page(s) on "
                f"{', '.join(hosts) or 'no host'}; choices: "
                f"{'; '.join(choices)[:500] or 'none'}; "
                f"blocked/refused: {'; '.join(notes)[:300] or 'none'}.")
        import rag as rag_mod
        res = rag_mod.store_experience(text[:1200], props)
        verb = "stored" if res["stored"] else "deduped, not stored"
        return (f"crawl experience {verb}: {json.dumps(res)}\n"
                + backup_rag_db(props, "crawl_experience"))
    except Exception as exc:
        return f"crawl experience FAILED openly: {exc}"


def crawl_with_summary(task, props, timeout):
    """Crawl, then (switch permitting) prepend Nantu's own summary.
    Summary goes first so the outbox output cap can never truncate
    it away; raw pages follow unchanged."""
    import crawl as crawl_mod
    decide = None
    trace_out = {}
    if str(props.get("crawl_brain_enabled", "")).lower() == "true" \
            and task.get("brain", True) is not False:
        decide = brain_decide_factory(task, props)
    status, exit_code, stdout, stderr, reason = crawl_mod.crawl(
        task, props, timeout, decide=decide, trace_out=trace_out)
    if decide is not None or trace_out.get("pages"):
        stdout = (stdout + "\n"
                  + store_crawl_experience(task, props, trace_out)
                  + "\n")
    if status != "done":
        return status, exit_code, stdout, stderr, reason
    if str(props.get("crawl_summarize_reply", "")).lower() != "true":
        return status, exit_code, stdout, stderr, reason
    summary, err = summarize_crawl(task, props, stdout)
    if summary:
        block = (f"{SUMMARY_MARKER} (task {task.get('id')}):\n{summary}\n"
                 f"{SUMMARY_END}\n\n")
    else:
        block = (f"{SUMMARY_FAILED_MARKER} (task {task.get('id')}): "
                 f"{err}. The raw pages I read are below; I have not "
                 f"invented a summary.\n{SUMMARY_END}\n\n")
    return status, exit_code, block + stdout, stderr, reason


GIT_FORBIDDEN_PREFIXES = ("agent/memory/", "agent/inbox/", "agent/outbox/",
                          "agent/done/", ".venv-voice/")
GIT_FORBIDDEN_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".parts",
                          ".pem", ".key", ".p12")
GIT_FORBIDDEN_NAMES = {".env", "credentials.json", "id_rsa",
                       "id_ed25519", "agent/status.json",
                       "agent/log.txt", "agent/chat_state.json"}


GIT_RAG_DB = "agent/memory/rag.db"
GIT_SOCIAL_DB = "agent/memory/social.db"


def _rag_db_backup_allowed(props):
    """Pinaki Dec 31, 2026: rag.db backup lives in the Git repo.
    Narrow exception: exactly agent/memory/rag.db, only while both
    properties say so. Code defaults fail closed."""
    return (str(props.get("rag_db_git_backup_enabled", "")).lower()
            == "true"
            and str(props.get("git_allowed_binary", "")).strip()
            == GIT_RAG_DB)


def _social_db_backup_allowed(props):
    """Pinaki Dec 31, 2026 one-place rule applied to social.db:
    exactly agent/memory/social.db, only while both properties
    say so. Code defaults fail closed."""
    return (str(props.get("social_db_git_backup_enabled", "")).lower()
            == "true"
            and str(props.get("git_allowed_binary_social", "")).strip()
            == GIT_SOCIAL_DB)


def _git(args, timeout=120):
    return subprocess.run(["git", *args], capture_output=True,
                          text=True, timeout=timeout, cwd=ROOT)


def git_commit_push(task, props, timeout=300):
    """Narrow commit+push privilege (Pinaki approved Dec 31, 2026:
    "Nantu can push the changes in the terminal").

    Code-enforced, fail-closed: switch must be on; current branch
    must equal git_allowed_branch (never main); task must name an
    explicit file list (no git add -A / . / wildcards) and a commit
    message; inbox/outbox, secrets and binaries refused, with
    one exception: exactly agent/memory/rag.db while the Pinaki-
    approved rag_db_git_backup switch + git_allowed_binary allow it;
    push is `git push origin <allowed-branch>` only -- no force,
    no other ref, ever. A task can never widen this."""
    if str(props.get("git_commit_push_enabled", "")).lower() != "true":
        return ("failed", None, "", "",
                "git_commit_push_enabled is off in nantu.properties")
    allowed_branch = str(props.get("git_allowed_branch", "")).strip()
    if not allowed_branch or allowed_branch in ("main", "master"):
        return ("failed", None, "", "",
                "git_allowed_branch missing or forbidden (main/master)")
    branch_req = str(task.get("branch", allowed_branch)).strip()
    if branch_req != allowed_branch:
        return ("failed", None, "", "",
                f"branch {branch_req!r} refused: only "
                f"{allowed_branch!r} may be pushed")
    if task.get("force"):
        return "failed", None, "", "", "force-push refused, always"
    files = task.get("files")
    message = str(task.get("message", "")).strip()
    if not isinstance(files, list) or not files or len(files) > 50:
        return ("failed", None, "", "",
                "git_commit_push needs an explicit files list (1-50)")
    if not message or len(message) > 500:
        return "failed", None, "", "", "commit message missing/too long"
    clean = []
    for f in files:
        f = str(f).strip()
        rag_db_exception = ((f == GIT_RAG_DB
                             and _rag_db_backup_allowed(props))
                            or (f == GIT_SOCIAL_DB
                                and _social_db_backup_allowed(props)))
        if (not f or f in (".", "-A", "--all") or "*" in f or "?" in f
                or f.startswith("-") or f.startswith("/")
                or ".." in Path(f).parts
                or f in GIT_FORBIDDEN_NAMES
                or (f.startswith(GIT_FORBIDDEN_PREFIXES)
                    and not rag_db_exception)
                or (f.lower().endswith(GIT_FORBIDDEN_SUFFIXES)
                    and not rag_db_exception)
                or ".parts" in f):
            return "failed", None, "", "", f"file refused: {f!r}"
        if confined(f) is None or not (ROOT / f).is_file():
            return ("failed", None, "", "",
                    f"file not found inside project: {f!r}")
        clean.append(f)
    try:
        cur = _git(["branch", "--show-current"])
        current = cur.stdout.strip()
        if cur.returncode != 0 or current != allowed_branch:
            return ("failed", None, "", cur.stderr,
                    f"current branch {current!r} is not "
                    f"{allowed_branch!r}; refusing")
        status = _git(["status", "--porcelain", "--", *clean])
        if status.returncode != 0:
            return "failed", status.returncode, "", status.stderr, None
        if not status.stdout.strip():
            return ("failed", None, "", "",
                    "nothing to commit for the named files")
        add = _git(["add", "--", *clean])
        if add.returncode != 0:
            return "failed", add.returncode, add.stdout, add.stderr, None
        staged = _git(["diff", "--cached", "--name-only"])
        staged_files = [x for x in staged.stdout.splitlines() if x]
        extra = [x for x in staged_files if x not in clean]
        if extra:  # something else was already staged: stop, unstage ours
            _git(["reset", "-q", "--", *clean])
            return ("failed", None, "", "",
                    f"other files already staged {extra}; refusing")
        commit = _git(["commit", "-m", message, "--", *clean],
                      timeout=timeout)
        if commit.returncode != 0:
            return ("failed", commit.returncode, commit.stdout,
                    commit.stderr, None)
        head = _git(["rev-parse", "HEAD"]).stdout.strip()
        push = _git(["push", "origin", allowed_branch], timeout=timeout)
        if push.returncode != 0:
            return ("failed", push.returncode,
                    f"committed {head} but push failed\n" + push.stdout,
                    push.stderr, None)
        return ("done", 0,
                f"committed {head} on {allowed_branch}\n"
                f"files: {', '.join(clean)}\n"
                + commit.stdout + push.stdout + push.stderr,
                "", None)
    except subprocess.TimeoutExpired:
        return "timeout", None, "", "", "git timed out"


def backup_rag_db(props, reason):
    """Auto-refresh the Git copy of rag.db after a RAG mutation
    (Pinaki Dec 31, 2026). Commits+pushes rag.db ALONE to the
    allowed branch; merging to main stays Pinaki's PR step.
    Returns an open one-line note; never raises, so lesson storage
    cannot fail because a backup did."""
    if not _rag_db_backup_allowed(props):
        return "rag.db Git backup: off (rag_db_git_backup_enabled)"
    try:
        status, _rc, stdout, _stderr, why = git_commit_push(
            {"branch": str(props.get("git_allowed_branch", "")).strip(),
             "files": [GIT_RAG_DB],
             "message": (f"Nantu: rag.db backup ({reason})\n\n"
                         "Auto-refresh of agent/memory/rag.db so the "
                         "Git repo always holds a restorable copy "
                         "(Pinaki approved Dec 31, 2026).")},
            props)
    except Exception as exc:
        return f"rag.db Git backup FAILED openly: {exc}"
    if status == "done":
        first = stdout.splitlines()[0] if stdout.splitlines() else ""
        return f"rag.db Git backup: {first}"
    if why and "nothing to commit" in why:
        return "rag.db Git backup: already current in Git"
    return f"rag.db Git backup FAILED openly: {why or status}"


def backup_social_db(props, reason):
    """Auto-refresh Git copy of social.db after a social reindex
    (Pinaki Dec 31, 2026). Open note; never raises."""
    if not _social_db_backup_allowed(props):
        return "social.db Git backup: off (social_db_git_backup_enabled)"
    try:
        status, _rc, stdout, _stderr, why = git_commit_push(
            {"branch": str(props.get("git_allowed_branch", "")).strip(),
             "files": [GIT_SOCIAL_DB],
             "message": (f"Nantu: social.db backup ({reason})\n\n"
                         "Auto-refresh of agent/memory/social.db so "
                         "the Git repo holds a restorable copy "
                         "(Pinaki approved Dec 31, 2026).")},
            props)
    except Exception as exc:
        return f"social.db Git backup FAILED openly: {exc}"
    if status == "done":
        first = stdout.splitlines()[0] if stdout.splitlines() else ""
        return f"social.db Git backup: {first}"
    if why and "nothing to commit" in why:
        return "social.db Git backup: already current in Git"
    return f"social.db Git backup FAILED openly: {why or status}"


def execute(task, props):
    """Return (status, exit_code, stdout, stderr, reason)."""
    action = task.get("action")
    if action not in props["allowed_actions"]:
        return "failed", None, "", "", f"action not allowed in nantu.properties: {action!r}"
    timeout = min(int(task.get("timeout_seconds", 60)),
                  props["max_timeout_seconds"])

    if action == "list_files":
        folder = confined(task.get("file", "."))
        if folder is None or not folder.is_dir():
            return "failed", None, "", "", "path outside project folder"
        names = sorted(p.name + ("/" if p.is_dir() else "") for p in folder.iterdir())
        return "done", 0, "\n".join(names) + "\n", "", None

    if action == "ask_llama":
        return ask_llama(task, props, timeout)

    if action == "browse":
        return browse(task, props, timeout)

    if action == "crawl":
        # Phase-one web crawling (Pinaki approved Dec 31, 2026):
        # follow links/read across pages; no sign-in, no forms,
        # no buying/posting. Limits in nantu.properties crawl_*.
        return crawl_with_summary(task, props, timeout)

    if action == "inventory_drive":
        return inventory_drive(task, props)

    if action == "copy_file":
        return copy_file(task, props)

    if action == "move_within_reels":
        return move_within_reels(task, props)

    if action == "extract_wallpaper_zip":
        return extract_wallpaper_zip(task, props)

    if action in ("rag_reindex", "rag_probe"):
        # RAG phase 1 (Pinaki approved Dec 31, 2026): rebuild the
        # lesson index from AGENT.md + family board, or probe what
        # retrieval returns for a query (grading evidence).
        if str(props.get("rag_enabled", "")).lower() != "true":
            return ("failed", None, "", "",
                    "rag_enabled is off in nantu.properties")
        try:
            import rag as rag_mod
            if action == "rag_reindex":
                stats = rag_mod.build_index(props)
                return ("done", 0,
                        "RAG index rebuilt: "
                        + json.dumps(stats, indent=2) + "\n"
                        + backup_rag_db(props, "rag_reindex") + "\n",
                        "", None)
            query = str(task.get("query", "")).strip()
            if not query:
                return "failed", None, "", "", "rag_probe needs query"
            hits, note = rag_mod.retrieve(query, props)
            lines = [f"RAG probe: {query!r}"]
            if note:
                lines.append(f"note: {note}")
            for h in hits:
                lines.append(f"{h['score']} [{h['id']} | {h['source']}"
                             f" | {h['section']}] {h['text']}")
            lines.append(rag_mod.footer(hits, note))
            return "done", 0, "\n".join(lines) + "\n", "", None
        except Exception as exc:
            return "failed", None, "", "", f"rag {action} failed: {exc}"


    if action in ("social_rag_reindex", "social_rag_probe"):
        # Social RAG (Pinaki Dec 31, 2026): separate social.db from
        # curated agent/social-knowledge.md.
        if str(props.get("social_rag_enabled", "")).lower() != "true":
            return ("failed", None, "", "",
                    "social_rag_enabled is off in nantu.properties")
        try:
            import rag as rag_mod
            if action == "social_rag_reindex":
                stats = rag_mod.build_social_index(props)
                return ("done", 0,
                        "Social RAG index rebuilt: "
                        + json.dumps(stats, indent=2) + "\n"
                        + backup_social_db(props, "social_rag_reindex")
                        + "\n", "", None)
            query = str(task.get("query", "")).strip()
            if not query:
                return "failed", None, "", "", "social_rag_probe needs query"
            hits, note = rag_mod.retrieve_social(query, props)
            lines = [f"Social RAG probe: {query!r}"]
            if note:
                lines.append(f"note: {note}")
            for h in hits:
                lines.append(f"{h['score']} [{h['id']} | {h['section']}]"
                             f" {h['text']}")
            lines.append(rag_mod.social_footer(hits, note))
            return "done", 0, "\n".join(lines) + "\n", "", None
        except Exception as exc:
            return "failed", None, "", "", f"social rag {action} failed: {exc}"

    if action == "social_experience_store":
        # Stage 3 (Pinaki Dec 31, 2026): Bantu/Pinaki grades a
        # social task; CODE composes + stores the experience in
        # social.db (separate type, data not instructions), then
        # auto-backs-up social.db to Git. Fail-closed switch.
        if str(props.get("social_rag_enabled", "")).lower() != "true":
            return "failed", None, "", "", "social_rag_enabled is off"
        if str(props.get("social_experience_enabled", "")).lower() != "true":
            return ("failed", None, "", "",
                    "social_experience_enabled is off in nantu.properties")
        task_text = str(task.get("task_text", "")).strip()
        answer = str(task.get("answer", "")).strip()
        grade = str(task.get("grade", "")).strip()
        correction = str(task.get("correction", "")).strip()
        retrieved = str(task.get("retrieved", "")).strip()
        if not (task_text and answer and grade):
            return ("failed", None, "", "",
                    "social_experience_store needs task_text, answer, grade")
        text = (f"Social experience: task: {task_text} "
                f"Retrieved: {retrieved or 'none recorded'}. "
                f"Nantu answered: {answer} Grade: {grade}. "
                f"Correction: {correction or 'none needed'}")
        try:
            import rag as rag_mod
            result = rag_mod.store_social_experience(text, props)
            return ("done", 0,
                    "Social experience: " + json.dumps(result) + "\n"
                    + backup_social_db(props, "social_experience_store")
                    + "\n", "", None)
        except Exception as exc:
            return ("failed", None, "", "",
                    f"social_experience_store failed: {exc}")

    if action in ("rag_store_lesson", "rag_autostore_board"):
        # RAG phase 2 (Pinaki approved Dec 31, 2026): auto-store
        # corrections from Pinaki/Bantu/board only. Web/crawl text
        # never stores (poisoning guard in rag.store_lesson).
        if str(props.get("rag_enabled", "")).lower() != "true":
            return "failed", None, "", "", "rag_enabled is off"
        if str(props.get("rag_autostore_enabled", "")).lower() != "true":
            return ("failed", None, "", "",
                    "rag_autostore_enabled is off in nantu.properties")
        try:
            import rag as rag_mod
            if action == "rag_autostore_board":
                res = rag_mod.autostore_board(props)
                return ("done", 0,
                        "RAG autostore board: "
                        + json.dumps(res, indent=2) + "\n"
                        + backup_rag_db(props, "rag_autostore_board")
                        + "\n", "", None)
            res = rag_mod.store_lesson(
                task.get("lesson", task.get("text", "")),
                task.get("source", ""), task.get("who", ""), props,
                confidence=task.get("confidence", "high"))
            verb = "stored" if res["stored"] else "deduped, not stored"
            return ("done", 0,
                    f"RAG lesson {verb}: "
                    + json.dumps(res, indent=2) + "\n"
                    + backup_rag_db(props, "rag_store_lesson") + "\n",
                    "", None)
        except Exception as exc:
            return "failed", None, "", "", f"rag {action} failed: {exc}"

    if action == "append_lesson":
        # Pinaki, Dec 26, 2026: Nantu may append lessons Bantu taught
        # him to AGENT.md §9 ONLY. He cannot edit rules, widen his
        # privileges, or touch any other file through this action.
        lesson = str(task.get("lesson", "")).strip()
        if not lesson or len(lesson) > 1000:
            return "failed", None, "", "", "lesson missing or too long"
        agent_md = ROOT / "AGENT.md"
        text = agent_md.read_text()
        if "## §9 Lessons" not in text:
            text += "\n\n## §9 Lessons (appended by Nantu, taught by Bantu)\n"
        stamp = datetime.now().strftime("%Y-%m-%d")
        with agent_md.open("a") as f:
            if "## §9 Lessons" not in text:
                f.write("\n\n## §9 Lessons (appended by Nantu, taught by Bantu)\n")
            f.write(f"- {stamp}: {lesson}\n")
        note = ""
        if str(props.get("rag_autostore_enabled", "")).lower() == "true" \
                and str(props.get("rag_enabled", "")).lower() == "true":
            try:
                import rag as rag_mod
                res = rag_mod.store_lesson(lesson, "bantu", "Bantu", props)
                note = f" RAG autostore: {json.dumps(res)}"
            except Exception as exc:
                note = f" RAG autostore failed openly: {exc}"
        return ("done", 0,
                f"Lesson appended to AGENT.md §9: {lesson}\n{note}\n"
                + backup_rag_db(props, "append_lesson") + "\n",
                "", None)

    if action == "git_commit_push":
        return git_commit_push(task, props, timeout)

    if action == "git_status":
        cmds = [["git", "branch", "--show-current"],
                ["git", "status", "--porcelain"]]
    else:  # run_python
        script = confined(task.get("file", ""))
        if script is None or not script.is_file():
            return "failed", None, "", "", "path outside project folder"
        args = [str(a) for a in task.get("args", [])]
        cmds = [[sys.executable, str(script), *args]]

    out_parts = []
    for cmd in cmds:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout, cwd=ROOT)  # no shell=True
        except subprocess.TimeoutExpired:
            return "timeout", None, "".join(out_parts), "", "timed out"
        out_parts.append(proc.stdout)
        if proc.returncode != 0:
            return "failed", proc.returncode, "".join(out_parts), proc.stderr, None
    return "done", 0, "".join(out_parts), "", None


def process(task_file, outbox=OUTBOX, done=DONE):
    try:
        task = json.loads(task_file.read_text())
        task_id = str(task["id"])
    except Exception as exc:  # malformed: log, park it, never crash the loop
        log(f"{task_file.name} malformed ({exc}); moved to done/")
        task_file.rename(done / task_file.name)
        return

    result_path = outbox / f"{task_id}.json"
    if result_path.exists():
        log(f"{task_id} duplicate id; skipped, not re-executed")
        task_file.rename(done / task_file.name)
        return

    heartbeat("busy", task_id)
    started = now()
    props = load_properties()
    status, exit_code, stdout, stderr, reason = execute(task, props)
    stdout, cut_out = truncate(stdout, props["output_cap_chars"])
    stderr, cut_err = truncate(stderr, props["output_cap_chars"])
    result = {"id": task_id, "status": status, "action": task.get("action"),
              "exit_code": exit_code, "stdout": stdout, "stderr": stderr,
              "truncated": cut_out or cut_err,
              "started_at": started, "ended_at": now()}
    if reason:
        result["reason"] = reason
    tmp = outbox / f".{task_id}.tmp"
    tmp.write_text(json.dumps(result, indent=2) + "\n")
    tmp.rename(result_path)  # atomic: never a half-written result
    log(f"{task_id} {task.get('action')} -> {status} (exit {exit_code})")
    task_file.rename(done / task_file.name)
    if outbox != OUTBOX:  # Drive task: report it where Pinaki can see
        try:
            report_result(outbox.parent, result, task, props)
        except Exception as exc:
            log(f"report failed: {exc}")
    heartbeat("idle")


CHAT_STATE = AGENT_DIR / "chat_state.json"

def report_result(hq, result, task=None, props=None):
    """Pinaki, Dec 26, 2026: after every Drive task, Nantu posts his
    result himself — a readable line in the family file and a status
    entry in DASHBOARD.md — so nobody has to relay the JSON by hand."""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M ET")
    out = (result.get("stdout") or "").strip()
    summary_block = None
    for marker in (SUMMARY_MARKER, SUMMARY_FAILED_MARKER):
        if out.startswith(marker):
            summary_block = out.split(SUMMARY_END, 1)[0].strip()
            break
    if summary_block:
        # Nantu's own summary/failure note, posted in full (capped
        # generously), never the raw page dump.
        out = summary_block[:1500]
    elif task and task.get("chat_question") and result["status"] == "done":
        prompt = (identity() + f'{task.get("asked_by", "Pinaki")} asked: '
                  f'"{task["chat_question"]}"\n\n'
                  "Here are the pages you just read online:\n"
                  f"{out[:6000]}\n\n"
                  "Brief him in 2-4 short sentences, second person, ""naming source and date if shown, using ONLY facts and "
                  "numbers in that text. Quote the exact numbers. If the "
                  "text does not contain the answer, say so plainly. "
                  "Never invent views, counts, or engagement.")
        st, _, ans, _, _ = ask_llama(
            {"prompt": prompt,
             "rag_query": task.get("chat_question", "")}, props,
                                     props["max_timeout_seconds"])
        if st == "done":
            out = ans.strip()
    if not summary_block and len(out) > 500:
        out = out[:500] + " …(full result in outbox)"
    if result["status"] == "done":
        line = f"task {result['id']} ({result.get('action')}) done. {out}"
    else:
        line = (f"task {result['id']} ({result.get('action')}) "
                f"failed: {result.get('reason')}")
    family = hq / "PINAKI-BANTU-NANTU.md"
    if family.is_file():
        with family.open("a") as f:
            f.write(f"\n- {stamp} — Nantu: {line}\n")
    dash = hq / "DASHBOARD.md"
    if dash.is_file():
        with dash.open("a") as f:
            f.write(f"\n- {stamp} — {result['id']} "
                    f"{result.get('action')}: {result['status']}\n")




JOB_WORDS = ("check", "look", "browse", "find", "search", "latest",
             "last video", "how many", "how did", "views", "fetch",
             "open ", "visit", "tell me about", "news", "today",
             "yesterday", "happened", "happening", "headline",
             "currently", "going on")
KNOWN_SITES = {"youtube": "https://www.youtube.com/@aquahobby_india_usa",
               "aquahobby": "https://www.youtube.com/@aquahobby_india_usa",
               "instagram": "https://www.instagram.com/aquahobby_india_usa/"}
def identity():
    return ("You are Nantu, a small local agent on Pinaki's Mac mini. "
            f"Today is {datetime.now().astimezone().strftime('%A, %B %d, %Y')}. "
            "It is 2026. Pinaki is your creator (a man, he/him, never "
            "she/her) and Aquahobby is his channel. Bantu is your big "
            "brother. Speak TO Pinaki in second person, short and "
            "natural, like family — never third person, never "
            "'Confirmed, Pinaki has confirmed' bureaucratese. Never "
            "invent facts, dates or news; current events must be "
            "checked online first, never answered from memory. "
            "When corrected, accept and do it, never the opposite. ")

IDENTITY = identity()


def route_job(message):
    """Return a browse URL if this chat message is a job, else None."""
    low = message.lower()
    url = None
    m = re.search(r"https?://\S+", message)
    if m:
        url = m.group(0).rstrip(").,")
    else:
        for word, site in KNOWN_SITES.items():
            if word in low:
                url = site
                break
    if not any(w in low for w in JOB_WORDS):
        return None
    # News/current-events: search the news, never the Aquahobby
    # channel and never Llama memory (Dec 28, 2026 hallucinations).
    if any(w in low for w in ("news", "happened", "happening",
                              "headline", "going on", "yesterday")) \
            and not any(w in low for w in ("aquahobby", "subscriber",
                                           "my channel", "my video")):
        from urllib.parse import quote_plus
        q = re.sub(r"^(hey,?\s*)?(nantu,?\s*)?(can u|can you|plz|please)\s+",
                   "", low).strip(" ?")
        return ("https://www.bing.com/news/search?q="
                + quote_plus(q + " news"))
    if url:
        # "aquahobby" alone is not a channel question (panda garra bug)
        if "youtube.com/@aquahobby" in url and not any(
                w in low for w in ("youtube", "channel", "owner",
                                   "email", "video", "shorts",
                                   "subscriber", "views")):
            url = None
        else:
            return url
    # generic job: search the web for the question itself
    from urllib.parse import quote_plus
    q = re.sub(r"^(hey,?\s*)?(nantu,?\s*)?(can u|can you|plz|please)\s+",
               "", low).strip(" ?")
    return "https://www.bing.com/search?q=" + quote_plus(q)


def chat_answer(message, who, props):
    """Plain conversation only. Jobs never come here (see watch_chat)."""
    prompt = (identity() + f'{who} just wrote to you: "{message}" '
                  "Reply in 1-2 short sentences, as Nantu. Do not claim "
                  "to have checked anything you did not check.")
    status, _, answer, _, reason = ask_llama(
        {"prompt": prompt, "rag_query": message}, props,
        props["max_timeout_seconds"])
    if status != "done":
        return f"(I tried to answer but hit a problem: {reason})"
    return answer.strip()


def watch_chat(hq, props):
    """Two-channel watcher (Pinaki, Dec 26, 2026): Nantu oversees BOTH
    channels. State = hash of last processed line (character counts
    broke when Drive reflowed the file and swallowed a question)."""
    channels = [
        ("PINAKI-BANTU-NANTU.md", ("pinaki", "bantu")),
        ("BANTU-NANTU.md", ("bantu",)),
    ]
    state = {}
    if CHAT_STATE.exists():
        try:
            state = json.loads(CHAT_STATE.read_text())
        except Exception:
            state = {}
    for filename, triggers in channels:
        chat_file = hq / filename
        if not chat_file.is_file():
            continue
        try:
            lines = chat_file.read_text().splitlines()
        except Exception:
            continue
        # Writing marker (Pinaki, Dec 26, 2026): while a "[writing]"
        # marker for the trigger person is in the file, Nantu reads
        # nothing from that channel. Marker off -> he reads.
        if any(re.search(rf"{t}\s*[:\-].*\[writing\]",
                         "\n".join(lines), re.I) for t in triggers):
            continue
        done_hashes = set(state.get(filename + ":done", []))
        pending = state.get(filename + ":pending", {})
        # Pinaki, Dec 26, 2026: Drive autosaves while he is still
        # typing, so a message is only acted on after it has sat
        # unchanged for 4 seconds (debounce).
        file_age = time.time() - chat_file.stat().st_mtime
        for raw in lines:
            line = raw.strip().lstrip("- ").strip()
            # "Pinaki: ...", "Pinaki - ...", "- date — Pinaki: ..."
            m = re.match(r"(?:.*—\s*)?(pinaki|bantu|nantu)\s*[:\-]\s*(.*)",
                         line, re.I)
            if not m or m.group(1).lower() not in triggers:
                continue
            trigger = m.group(1).lower()
            who = ("Pinaki" if trigger == "pinaki"
                   else "Bantu, your big brother")
            message = m.group(2).strip()
            h = hashlib.sha1((trigger + message).encode()).hexdigest()
            if h in done_hashes:
                continue
            first = pending.get(h)
            if first is None:
                pending[h] = time.time()
                continue
            if time.time() - first < 4 or file_age < 3:
                continue
            pending.pop(h, None)
            done_hashes.add(h)
            if not message or message == "&nbsp;":
                continue
            log(f"chat[{filename}]: {trigger} wrote: {message[:80]}")
            url = route_job(message)
            if url:
                # Pinaki, Dec 26, 2026: conversation becomes a JSON
                # task in the inbox, same audit trail as Bantu's tasks.
                task_id = "chat-" + datetime.now().strftime("%Y%m%d-%H%M%S")
                # Jobs crawl (follow links, cite real pages) when
                # Pinaki's crawl privilege is on; else one-page browse.
                if str(props.get("crawl_enabled", "")).lower() == "true" \
                        and "crawl" in props["allowed_actions"]:
                    task = {"id": task_id, "action": "crawl", "url": url,
                            "goal": message,
                            "chat_question": message, "asked_by": who,
                            "timeout_seconds": 300}
                else:
                    task = {"id": task_id, "action": "browse", "url": url,
                            "chat_question": message, "asked_by": who,
                            "timeout_seconds": 300}
                (hq / "inbox" / f"{task_id}.json").write_text(
                    json.dumps(task, indent=2) + "\n")
                log(f"chat[{filename}]: wrote task {task_id} to inbox")
                answer = (f"On it — I wrote task {task_id} to check "
                          f"{url} and I'll post the real numbers here "
                          "when it finishes.")
            else:
                answer = chat_answer(message, who, props)
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M ET")
            with chat_file.open("a") as f:
                f.write(f"\n- {stamp} — Nantu: {answer}\n")
            log(f"chat[{filename}]: Nantu replied")
        state[filename + ":pending"] = {
            k: v for k, v in pending.items()
            if time.time() - v < 3600}
        state[filename + ":done"] = sorted(done_hashes)[-300:]
        CHAT_STATE.write_text(json.dumps(state) + "\n")

def main():
    for folder in (INBOX, OUTBOX, DONE):
        folder.mkdir(parents=True, exist_ok=True)
    heartbeat("idle")
    log("runner started")
    code_mtime = Path(__file__).stat().st_mtime
    print("runner started, watching agent/inbox - Ctrl-C to stop", flush=True)
    try:
        while True:
            for task_file in sorted(INBOX.glob("*.json")):
                process(task_file)
            # Drive bridge (Phase 1.5): also watch Nantu HQ inbox in the
            # synced Google Drive folder, if configured in properties.
            # Results go to Drive outbox; tasks park in Drive done/.
            hq = load_properties().get("drive_hq_path", "")
            if hq:
                hq = Path(hq).expanduser()
                if (hq / "inbox").is_dir():
                    (hq / "outbox").mkdir(exist_ok=True)
                    (hq / "done").mkdir(exist_ok=True)
                    for task_file in sorted((hq / "inbox").glob("*.json")):
                        process(task_file, hq / "outbox", hq / "done")
                if load_properties().get("chat_watch") == "true":
                    watch_chat(hq, load_properties())
            heartbeat("idle")
            # Self-restart (Pinaki, Dec 26, 2026): if runner.py
            # changed on disk, re-exec so new code loads itself.
            try:
                if Path(__file__).stat().st_mtime != code_mtime:
                    log("runner.py changed - restarting myself")
                    print("runner.py changed - restarting", flush=True)
                    os.execv(sys.executable,
                             [sys.executable, str(Path(__file__).resolve())])
            except OSError:
                pass
            time.sleep(load_properties()["poll_seconds"])
    except KeyboardInterrupt:
        heartbeat("stopped")
        log("runner stopped")
        print("\nrunner stopped", flush=True)


if __name__ == "__main__":
    main()
