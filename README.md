# Autonomous Multi-Model AI Coding Agent

A local-first, provider-independent autonomous software development workstation built with Python (FastAPI, SQLAlchemy 2, Alembic) and React (TypeScript, Vite, Tailwind CSS, Monaco Editor).

## Key Features

- **Multi-Model Provider Independence**: First-class support for Anthropic Claude, Google Gemini, Groq, OpenAI, Ollama, LM Studio, vLLM, and a comprehensive offline Mock Provider.
- **Mid-Task Provider Switching**: Switch models seamlessly during active tasks without losing conversation history, plan progress, tool results, or project state.
- **Autonomous & Supervised Execution Modes**: Configure fine-grained approval policies for terminal commands, file deletions, and Git operations.
- **Full Coding Workstation UI**:
  - File Explorer with real-time directory tree
  - Monaco Code Editor with syntax highlighting and file tabs
  - Unified Git Diff Viewer
  - Real-time Agent Chat with markdown streaming and tool execution cards
  - Real-time event updates via Server-Sent Events (SSE)
- **Local & Remote Projects**:
  - Open local directory projects in place (strictly jailing execution to project workspace)
  - Clone remote Git repositories with branch management and credentials
- **Local Secret Encryption**: API keys stored at rest using AES / Fernet symmetric encryption.

## Getting Started

### Prerequisites

- Python 3.12+
- Node.js 18+ and npm

### Installation

1. Install Python backend dependencies:
```bash
pip install -r requirements.txt
```

2. Run database migrations:
```bash
alembic upgrade head
```

3. Build the frontend application:
```bash
cd frontend
npm install
npm run build
cd ..
```

### Running the Application

Start the backend server (which also serves the frontend SPA):
```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```
Open your browser at `http://localhost:8000`.

## Working in Large Repositories

**Environment understanding.** Before every task the agent scans the workspace once (`backend/context/repo_scanner.py`) and
gives the model a compact *repository map*: languages, key files, entry points, tests, folder structure with per-file
symbols (classes/functions), and a ranked list of files that look relevant to the task. The scan skips virtualenvs
(any folder with `pyvenv.cfg`, `venv`, `.venv`), `.git`, `node_modules`, build/cache output, vendored code, lockfiles,
minified/generated files, binaries, files over 1 MB and anything matched by the root `.gitignore`
(rules live in `backend/tools/ignore_rules.py` and are shared by every tool). 600 files scan in well under 100 ms.

New/changed tools for big repos: `find_files` (by name/glob), `read_file` with `start_line`/`max_lines`, capped `list_dir`,
`search_files` that really excludes dependency folders. Tool output sent to the model is bounded, and context compaction
never separates a tool call from its result and always keeps the current task prompt.

**Persistent index.** The scan result is stored in the database (`repo_indexes` table, one row per project; nothing is written
into your repository). It is built in the background when a project is created/imported, so even the first session starts with
it. Every later task, session or server restart only *verifies* it: one `stat()` per file, and only files whose size/mtime changed
(including edits the agent itself made) are re-read. The chat shows `Repository index up to date (N files)` or
`Index updated: 2 changed, 1 new`. A stored index is discarded and rebuilt automatically if the project path changed, the format
version changed, or the data is damaged. API: `GET /api/projects/{id}/index` (status) and
`POST /api/projects/{id}/index/rebuild` (force a full rescan; normally never needed).

**Chat progress.** The chat shows `Thinking...` while waiting for the AI provider and one live status line
(`Reading backend/api/routes.py`, `Editing ...`, `Running pytest ...`). Tool calls are no longer printed one by one: each run of
them collapses into a single row such as `Explored 6 · Edited 1 file · Ran 1 command` (click to expand, or use **Details** to show
everything). Backend events: `progress`, `repo_scanned`, `provider_switched`.

**Groq.** Add a `Groq` account in Settings (key starts with `gsk_`). Groq is OpenAI-compatible
(`https://api.groq.com/openai/v1`), but its model list also contains speech-to-text, text-to-speech and prompt-guard
classifier models that cannot chat. On save, Relay asks the key which models it can see (`GET /models`), drops the
non-chat ones, and tests the best coding model first (`openai/gpt-oss-120b`, then `qwen/qwen3.8-27b`, then
`openai/gpt-oss-20b`). Leave the model blank to auto-select, or use **Discover models for this key** to pick one.
Models that answer `requires terms acceptance` need the Groq org admin to accept the terms in the Groq console first.

**Quota / key handoff.** `backend/agent/provider_router.py` picks the API key for every model call:
current key -> other keys of the same provider -> other providers (each in queue priority order).

| Failure | Behaviour |
|---|---|
| quota exhausted / out of credits | key parked until the reset time in the error (default 1 h), next key used immediately |
| rate limit (429) | key parked for `retry-after` (default 60 s), next key used |
| 5xx / overloaded / network | retried on the same key (1 s, 3 s), then parked 30 s and next key used |
| key rejected (401/403) | key disabled, next key used |
| every key briefly rate-limited | waits (cancel-aware, max 90 s x 3) for the first reset instead of failing |
| every key unusable | task fails with a per-key explanation and the time the soonest key returns |

On a handoff the new model receives a continuation note (goal, plan, files touched), a model name from one provider is never
sent to another, and tool history is replayed safely (Gemini replays other providers' tool calls as text because it requires
its own thought signatures; interrupted tool calls are repaired for every provider).

### Local AI with Ollama or LM Studio

Relay can connect directly to a local model server; no cloud API key is required.

1. Install Ollama from [ollama.com/download](https://ollama.com/download), or install [LM Studio](https://lmstudio.ai/).
2. Start the local runtime. Ollama normally listens on `http://localhost:11434`; LM Studio normally listens on `http://localhost:1234/v1` after enabling **Local Server**.
3. Install/load a chat model. For example, with Ollama run `ollama pull qwen2.5-coder:7b` and make sure `ollama serve` is running. In LM Studio, download a model, load it into memory, and start the Local Server.
4. Open **Settings → Local AI Setup**, choose the runtime, and select **Scan environment**. Relay checks for the runtime CLI, a responding HTTP API, and available models.
5. Select an installed model and run **Test model inference**. A successful response enables **Add model to Relay provider queue**.
6. Open a new session and select the added `ollama` or `lmstudio` provider/model.

The wizard's CLI check runs on the machine hosting the Relay backend. If Relay is running in Docker, WSL, a VM, or on a remote server, `localhost` refers to that environment, not necessarily the desktop where the model app is installed. Set the server URL to an address reachable from the backend. Do not expose an unauthenticated local model endpoint to the public internet.

Diagnostics API: `GET /api/local-ai/diagnostics?provider=ollama|lmstudio&base_url=...`.
Inference smoke test: `POST /api/local-ai/test` with `provider`, `model`, and optional `base_url`.

### Running Tests

Run backend unit, provider, git, and end-to-end tests:
```bash
pytest
```
