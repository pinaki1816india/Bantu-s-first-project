# Nantu — Phase 1 runner

Nantu, Bantu's brother, is Bantu's hands on the Mac mini: task files in, result files out. Nothing else.

## Start / stop
- Start: `python3 agent/runner.py` (from the project folder)
- Stop: Ctrl-C. `agent/status.json` shows `idle` / `busy` / `stopped`.

## How a task works
1. A task JSON lands in `agent/inbox/` (named `<task-id>.json`).
2. The runner checks the action against the allowlist and confines every
   path to this project folder. Anything else is rejected, not run.
3. The result appears in `agent/outbox/<task-id>.json`; the task moves to
   `agent/done/`. The same task id never runs twice.

## Allowlisted actions (Phase 1)
- `run_python` — run a Python file inside the project (`file`, optional `args`)
- `list_files` — list names in a folder inside the project (read-only)
- `git_status` — current branch + `git status --porcelain` (read-only)

No shell commands, no deletion, no network, no credentials in task files.
Every task has a timeout (default 60s, max 600s) and an output cap.

## Safety model
Full guardrails: `AGENT.md` at the project root — read it first.
Task branches only, never push to `main`, Bantu reviews before merge.
The repo is the gate; this local copy is disposable.
