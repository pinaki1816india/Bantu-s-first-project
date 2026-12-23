# Local Agent — Design Document

Status: design only, no coding yet (agreed Dec 21, 2026)
Owners: Pinaki (product/owner), Bantu (architect/reviewer), local agent (executor)

## 1. Why we are building this

Bantu (Muse) has no terminal or shell access on Pinaki's Mac mini. Bantu can
read/write files in approved folders and control native apps with permission,
but cannot run commands, start background processes, or call a local API on
the Mac. That restriction is by design and cannot be switched on.

The local agent solves this: a program running on the Mac itself has shell
access, so it can act as Bantu's hands on the Mac — execute code, run tests,
use git, and later browse the web and search a local knowledge base.

Secondary goal: token offload. Simple drafting work (small code, summaries,
first passes) can go to a free local Llama model instead of consuming Bantu's
tokens. Bantu still reviews everything, so the saving is partial; the main
value is local execution.

## 2. Roles

- **Pinaki** — owner. Approves scope, starts/stops the agent, final say.
- **Bantu** — planner and reviewer. Writes tasks, specifies exact commands,
  reviews commits and pull requests before anything merges to `main`.
- **Local runner** — a Python program on the Mac. Watches for tasks, executes
  approved actions, captures output, writes results back. This is the part
  with shell access.
- **Llama (later)** — local model (via Ollama) the runner invokes for
  drafting. Llama itself never runs commands; it only produces text/code.
- **MCP tools (later)** — Playwright for web navigation/recording, other MCP
  servers for crawling/search as needed.
- **RAG knowledge base (later)** — local vector database over documents and
  collected web content, searched before going to the web.

## 3. Communication: file-based task loop

Bantu cannot talk to the Mac directly, so communication goes through files in
the project folder (`/Users/pinakipal/Bantus code/Bantu-s-first-project`),
which Bantu can read and write.

Proposed layout:

```
agent/
  inbox/      # Bantu writes task files here (one JSON file per task)
  outbox/     # runner writes result files here (same task id)
  status.json # heartbeat: alive, busy/idle, current task, last seen
  log.txt     # append-only activity log
```

Task file (example shape, to finalize in Phase 1):

```json
{
  "id": "2026-12-21-001",
  "action": "run_python",
  "file": "hello.py",
  "timeout_seconds": 60,
  "requested_by": "bantu"
}
```

Result file: task id, status (done/failed/timeout), exit code, stdout,
stderr (truncated to a sane size), start/end timestamps.

Rules:
- Unique task id per task; the runner never executes the same id twice.
- The runner polls the inbox every few seconds (5s is plenty; 1–2s works
  but wastes cycles) or watches the folder for changes.
- Bantu specifies the exact command/action in the task. The runner does not
  invent commands on its own. When Llama proposes a command later, it is
  written to the shared file first so Bantu can review before execution.
- Heartbeat in `status.json` so Bantu knows if the agent is alive, busy, or
  stuck. Mac asleep = agent asleep; that is expected and visible.

## 4. Safety model

- **The repo is the gate.** The local copy is disposable: if it gets
  corrupted or deleted, re-sync a fresh copy from GitHub. What must stay
  pristine is the codebase in the repo.
- The agent never pushes to `main`. Work goes to a task branch; Bantu
  reviews the commit / pull request before merge. No arbitrary files merge
  into the codebase without review.
- Actions are allowlisted, not free-form shell: run Python files inside the
  project folder, run tests, git pull/push on task branches, read/write
  inside the project folder. Anything outside that list needs a design
  change, not a task.
- Every task has a timeout and an output-size cap. No endless loops.
- No credentials in task/result files. Git push uses Pinaki's existing
  GitHub sign-in on the Mac.
- Web actions (Phase 3) that submit, buy, delete, or send require Bantu's
  explicit task instruction and a report-back before committing, because a
  local browser may carry Pinaki's logged-in sessions.
- Personal project only. No office/work code or data without employer IT
  approval.

## 5. Phases

### Phase 1 — Runner only (no Llama)
Simple Python program: watch inbox, execute allowlisted actions, write
results, heartbeat, log. Auto-start on login (launchd) so Pinaki does not
have to start it manually each session. Success test: Bantu writes a task
to run `hello.py`; result file comes back with the output, no manual step
from Pinaki.

### Phase 2 — Add Llama
Install Ollama on the Mac; pick a Llama model sized to the Mac's RAM.
Confirmed Dec 21, 2026: Mac mini M1 (2020), 8 GB memory, 256 GB storage
(~110 GB free). That means a 3B-class model runs comfortably; an 8B model
only in quantized form and tight alongside macOS — expect modest speed and
draft-level quality. Runner
invokes Llama for drafting tasks: small code, summaries, first passes.
Llama output goes to a task branch; runner runs tests; Bantu reviews code
+ test result before merge.

### Phase 3 — MCP tools (web capability)
Add Playwright MCP so the agent can navigate websites, perform actions,
take screenshots, and record navigation paths — useful for testing and for
sites needing a real local browser. Add web-crawling MCP servers as needed
(e.g. Hugging Face-hosted options) after evaluating them.

### Phase 4 — RAG knowledge base
Local retrieval-augmented generation:
- Ingest documents Pinaki places in a folder, plus web content collected in
  Phase 3 (e.g. planted-tank references, ichthyology/species catalogs with
  pictures and details).
- Chunk, embed, and index into a local vector database on the Mac.
- On a question, search the local index first and answer from retrieved
  passages with sources; go to the web only when the local base has no
  good answer, then optionally add the new material to the index.
- The agent can also build and maintain catalogs/repos from collected
  material (e.g. a species catalog) under the same branch-and-review gate.

Open choices for Phase 4: embedding model (must run locally), vector store
(e.g. Chroma, LanceDB, sqlite-vec), chunking strategy, how images are
cataloged (file + metadata vs. image embeddings), and refresh policy so
stale web content is re-checked rather than trusted forever.

## 6. Known constraints

- Mac mini is M1 (2020) with 8 GB memory — caps Llama at 3B comfortable /
  8B quantized tight; embedding models for RAG are small and fine.
- Mac must be awake for the agent to work; sleep = paused, heartbeat shows it.
- File-based loop is near-real-time (seconds), not instant.
- 50 MB cap per file transfer between Bantu's computer and the Mac.
- External HD boundary stands: only the Aquahobby folder, unless Pinaki
  explicitly says otherwise. The agent inherits this boundary.
- Llama is much weaker than Bantu: drafts only, never final decisions,
  never customer/public-facing output without Bantu's review.

## 7. Open questions

1. Comfortable leaving the Mac awake while the agent is active, or
   agent runs only during set hours?
2. Task format final shape (JSON schema above) and action allowlist for
   Phase 1.
3. Branch naming and PR flow details for agent work.
4. Which documents/collections seed the RAG base first — planted tanks,
   species catalog, or Pinaki's own notes?
