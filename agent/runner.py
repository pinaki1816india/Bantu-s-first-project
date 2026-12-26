#!/usr/bin/env python3
"""Phase 1 local-agent runner: inbox -> allowlisted action -> outbox.

Standard library only. No shell, ever. Paths confined to the project folder.
Start:  python3 agent/runner.py     Stop: Ctrl-C
"""
import json
import subprocess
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
             "output_cap_chars": 20_000, "max_timeout_seconds": 600}
    try:
        for line in PROPERTIES.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = (part.strip() for part in line.split("=", 1))
            if key == "allowed_actions":
                props[key] = {a.strip() for a in value.split(",") if a.strip()}
            elif key in props:
                props[key] = int(value)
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


def process(task_file):
    try:
        task = json.loads(task_file.read_text())
        task_id = str(task["id"])
    except Exception as exc:  # malformed: log, park it, never crash the loop
        log(f"{task_file.name} malformed ({exc}); moved to done/")
        task_file.rename(DONE / task_file.name)
        return

    result_path = OUTBOX / f"{task_id}.json"
    if result_path.exists():
        log(f"{task_id} duplicate id; skipped, not re-executed")
        task_file.rename(DONE / task_file.name)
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
    tmp = OUTBOX / f".{task_id}.tmp"
    tmp.write_text(json.dumps(result, indent=2) + "\n")
    tmp.rename(result_path)  # atomic: never a half-written result
    log(f"{task_id} {task.get('action')} -> {status} (exit {exit_code})")
    task_file.rename(DONE / task_file.name)
    heartbeat("idle")


def main():
    for folder in (INBOX, OUTBOX, DONE):
        folder.mkdir(parents=True, exist_ok=True)
    heartbeat("idle")
    log("runner started")
    print("runner started, watching agent/inbox - Ctrl-C to stop", flush=True)
    try:
        while True:
            for task_file in sorted(INBOX.glob("*.json")):
                process(task_file)
            heartbeat("idle")
            time.sleep(load_properties()["poll_seconds"])
    except KeyboardInterrupt:
        heartbeat("stopped")
        log("runner stopped")
        print("\nrunner stopped", flush=True)


if __name__ == "__main__":
    main()
