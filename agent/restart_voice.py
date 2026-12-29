#!/usr/bin/env python3
"""Restart Nantu voice window (Pinaki approved Dec 28, 2026).
Kills old agent/voice.py only (never runner), relaunches detached
with .venv-voice python, verifies /api/health. Prints evidence."""
import json, os, re, signal, subprocess, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT = ROOT / "agent"

def voice_pids():
    out = subprocess.run(["pgrep", "-f", "agent/voice.py"],
                         capture_output=True, text=True).stdout
    return [int(p) for p in out.split() if p.isdigit()
            and int(p) != os.getpid()]

old = voice_pids()
print(f"old voice pids: {old}")
for pid in old:
    try: os.kill(pid, signal.SIGTERM)
    except ProcessLookupError: pass
for _ in range(20):
    if not voice_pids(): break
    time.sleep(0.5)
for pid in voice_pids():
    try: os.kill(pid, signal.SIGKILL)
    except ProcessLookupError: pass
print(f"voice pids after kill: {voice_pids()}")

venv_py = ROOT / ".venv-voice" / "bin" / "python3"
py = str(venv_py) if venv_py.exists() else sys.executable
log = open(AGENT / "voice.log", "ab")
proc = subprocess.Popen([py, "agent/voice.py"], cwd=ROOT,
                        stdout=log, stderr=subprocess.STDOUT,
                        start_new_session=True)
print(f"launched pid {proc.pid} with {py}")

url = None
for _ in range(60):
    time.sleep(0.5)
    try:
        text = (AGENT / "voice.log").read_bytes()[-4000:].decode(
            "utf-8", "replace")
    except OSError:
        continue
    m = list(re.finditer(r"http://127\.0\.0\.1:(\d+)/", text))
    if m:
        url = f"http://127.0.0.1:{m[-1].group(1)}/"
        try:
            with urllib.request.urlopen(url + "api/health",
                                        timeout=3) as r:
                health = json.loads(r.read())
            print(f"url: {url}")
            print("health:", json.dumps(health)[:1200])
            print("banner tail:")
            print("\n".join(text.strip().splitlines()[-12:]))
            sys.exit(0)
        except Exception:
            pass
print("FAILED: voice health endpoint did not answer")
try:
    print((AGENT / "voice.log").read_bytes()[-2000:].decode(
        "utf-8", "replace"))
except OSError:
    pass
sys.exit(1)
