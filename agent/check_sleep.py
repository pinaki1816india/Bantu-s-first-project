#!/usr/bin/env python3
"""Nantu task: report Mac power/sleep settings; fix narrowly if needed.
Pinaki approved Dec 28 2026: system sleep never on AC, wake for network,
restart after power failure — only if no admin password required.
Never handles credentials. Prints exact before/after as JSON lines.
"""
import json, subprocess, sys

def run(argv):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        return {"argv": argv, "rc": p.returncode,
                "stdout": p.stdout.strip(), "stderr": p.stderr.strip()}
    except Exception as e:
        return {"argv": argv, "rc": None, "stdout": "", "stderr": str(e)}

def snapshot(label):
    out = {"label": label,
           "pmset_g_custom": run(["/usr/bin/pmset", "-g", "custom"]),
           "pmset_g": run(["/usr/bin/pmset", "-g"]),
           "pmset_g_assertions": run(["/usr/bin/pmset", "-g", "assertions"]),
           "systemsetup_getcomputersleep": run(["/usr/sbin/systemsetup", "-getcomputersleep"]),
           "systemsetup_getdisplaysleep": run(["/usr/sbin/systemsetup", "-getdisplaysleep"]),
           "systemsetup_getharddisksleep": run(["/usr/sbin/systemsetup", "-getharddisksleep"]),
           "systemsetup_getwakeonnetworkaccess": run(["/usr/sbin/systemsetup", "-getwakeonnetworkaccess"]),
           "systemsetup_getrestartpowerfailure": run(["/usr/sbin/systemsetup", "-getrestartpowerfailure"])}
    print(json.dumps(out))
    return out

def ac_sleep_minutes(custom_stdout):
    # parse 'sleep' value under 'AC Power:' section of pmset -g custom
    section = None
    for line in custom_stdout.splitlines():
        s = line.strip()
        if s.endswith("Power:"):
            section = s
        elif section and section.startswith("AC") and s.startswith("sleep"):
            parts = s.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1])
    return None

before = snapshot("before")
sleep_min = ac_sleep_minutes(before["pmset_g_custom"]["stdout"])
print(json.dumps({"ac_system_sleep_minutes_before": sleep_min}))

if sleep_min == 0:
    print(json.dumps({"action": "none_needed", "detail": "AC system sleep already 0 (never)"}))
else:
    # Narrow fix attempt WITHOUT sudo/password. pmset/systemsetup normally
    # require admin; if so they fail and we report, never prompt for credentials.
    attempts = [
        run(["/usr/bin/pmset", "-c", "sleep", "0", "disksleep", "0", "womp", "1", "autorestart", "1"]),
        run(["/usr/sbin/systemsetup", "-setcomputersleep", "Never"]),
        run(["/usr/sbin/systemsetup", "-setwakeonnetworkaccess", "on"]),
        run(["/usr/sbin/systemsetup", "-setrestartpowerfailure", "on"]),
    ]
    print(json.dumps({"fix_attempts_no_admin": attempts}))

after = snapshot("after")
sleep_after = ac_sleep_minutes(after["pmset_g_custom"]["stdout"])
print(json.dumps({"ac_system_sleep_minutes_after": sleep_after,
                  "verdict": "stays_awake" if sleep_after == 0 else "will_sleep_or_unknown"}))
