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
import time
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
    return "done", 0, answer.strip() + "\n", "", None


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

    if action == "inventory_drive":
        return inventory_drive(task, props)

    if action == "copy_file":
        return copy_file(task, props)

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
        return "done", 0, f"Lesson appended to AGENT.md §9: {lesson}\n", "", None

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
    if task and task.get("chat_question") and result["status"] == "done":
        prompt = (identity() + f'{task.get("asked_by", "Pinaki")} asked: '
                  f'"{task["chat_question"]}"\n\n'
                  "Here is the page text you just fetched:\n"
                  f"{out[:6000]}\n\n"
                  "Brief him in 2-4 short sentences, second person, ""naming source and date if shown, using ONLY facts and "
                  "numbers in that text. Quote the exact numbers. If the "
                  "text does not contain the answer, say so plainly. "
                  "Never invent views, counts, or engagement.")
        st, _, ans, _, _ = ask_llama({"prompt": prompt}, props,
                                     props["max_timeout_seconds"])
        if st == "done":
            out = ans.strip()
    if len(out) > 500:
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
        {"prompt": prompt}, props, props["max_timeout_seconds"])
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
