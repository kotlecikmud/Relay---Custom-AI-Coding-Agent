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

## Updates

Relay updates itself from the `release` branch (Settings -> Updates, or `python scripts/relay_update.py --check|--apply`). The release is verified against `update-manifest.json` (SHA-256 of every file), your configuration (`.env`, database, `data/`) is backed up first, and the previous version is restored automatically if anything fails or the new version does not start. Start the app with `start.bat` / `python scripts/run_server.py` so the supervisor can apply updates between runs.

There are two ways to install, and both update the same way:

| Install | How | Updates |
|---|---|---|
| **Git clone** | `git clone -b release <repo-url>` | `git fetch` + `git reset --keep` to the verified commit |
| **ZIP (no git needed)** | download the ZIP of the **release** branch from GitHub and unpack it | the verified release ZIP is downloaded and only the files listed in the manifest are replaced / removed |

For the ZIP install: `.env`, `data/`, the virtual environment, `node_modules` and your projects are never touched; a file of the release that you edited blocks the update (nothing is changed) and is listed in the UI; the replaced files are also kept in the backup folder, and an update cut off half-way (crash, power loss) is rolled back on the next start. A ZIP of the `dev` branch has no manifest and does not update itself.

## REA (Reverse Engineer Anything) integration

Relay can drive [REA](https://github.com/morluto/rea), an MCP server for reverse engineering native binaries, Electron / JavaScript
apps, .NET assemblies, firmware, Android apps and recorded traffic. It is separate from the built-in Ghidra tools and can be used with or
without them.

**Setup.** Install Node.js 22.23+ (provides `npx`), open **Settings -> REA**, tick *Enable*, save and press *Start REA & test*.
The first start downloads the pinned `rea-agents` package (default `npx -y rea-agents@6.10.1 mcp`; change the version in Settings).
Native decompilation additionally needs Hopper, Ghidra, IDA or Kuna installed (REA finds them); JavaScript / .NET analysis needs none.
Headless setups can use `REA_ENABLED=true`, `REA_COMMAND`, `REA_ARGS`.

**How the agent uses it.** REA exposes 260+ tools, so Relay does not put them all into the model's context. Two gateway tools are offered
instead: `rea_tools` (list / search / describe, read live from the server so new REA releases need no Relay change) and `rea_call`
(call one REA tool). One REA server process runs per project, started on first use with the workspace as its working directory, and is
stopped when Relay exits (`backend/rea_bridge/`: a small stdio MCP client, config manager and the gateway).

**Safety.** In *Supervised* mode `rea_call` asks for approval when REA marks the tool destructive (it runs or instruments a target,
drives a debugger / device, or edits the analysis database), when the tool is unknown, or when an argument is an absolute path outside the
workspace. *Autonomous* mode does not ask. The agent is told to treat REA output as untrusted data, since it originates from the analysed
target. REA reads files by absolute path anywhere on the host, so enable it only for projects you trust the agent with.

## 3D Modeling mode (SolidCraft & Blender)

A third chat mode next to Standard and Advanced: **Mode → 3D Modeling**. The agent builds parametric CAD parts with
[SolidCraft](https://github.com/tangency-labs/solidcraft) and meshes / scenes with [Blender](https://www.blender.org/), then checks its own work from
measurements and a rendered preview. It is off until you enable it in **Settings → 3D Modeling** (either engine alone is enough).

| | SolidCraft | Blender |
| --- | --- | --- |
| Good for | mechanical parts, enclosures, exact millimetres, later parameter changes | organic shapes, meshes, materials, lighting, scenes |
| Files | `.sc` (+ STEP, STL, 3MF, IGES, OBJ, GLB exports) | `.blend` (+ STL, OBJ, GLB, FBX exports) |
| How Relay drives it | `solidcraft-cli mcp` (MCP over stdio): `batch` with rollback and `expect`, `set_parameter`, `measure`, `screenshot` | `blender --background` running a `bpy` job (default), or a running Blender through the `mcp-for-blender` add-on (`uvx mcp-for-blender`, port 9876) |
| Needs | the SolidCraft CLI | Blender 3.0+ (live mode also `uv` and the add-on) |

* **Agent tools** (only in this mode, only when enabled): `create_/modify_solidcraft_project`, `create_/modify_blender_project`, `inspect_3d_project`,
  `cad3d_list`, `solidcraft_commands` (the live command catalog, so no command ids are baked into Relay) and `delete_3d_project`.
* **Self-verification:** every build returns volume / bounding box / object table / problems (`status: ok | needs_attention`) and a PNG preview. The preview is
  shown in the chat and, if the model can see pictures, attached to its next step. Turn that off for text-only models in the settings.
* **Safety:** files stay inside the project folder. `delete_3d_project` always asks (even in Autonomous mode) and moves files to `.relay3d/trash/` so they can
  be restored; modify keeps a `.bak` of the previous version. Blender scripts are arbitrary Python: Supervised mode asks first, an AST guard blocks
  processes, network, file deletion, `eval`/`exec` and save/export calls, and live mode adds the add-on's own safe mode. The guard is a safety net, not a sandbox.
* **Reference pictures:** attach a sketch or photo to the message like any other image; the agent is told to write down the proportions it reads before modelling.
* **Indexing:** `.blend`, `.sc`, `.stl`, `.step`, `.glb`, ... are listed in the repository map from their file headers and a small `<name>.3d.json` sidecar
  (objects, parameters, bounding box); they are never read as text. `.relay3d/` (previews, trash) is ignored.
* **Local models:** Settings → Local AI Setup has a "3D & CAD local models" section (one-click Ollama download of `qwen2.5-coder:14b`, `gemma3:12b`, ...).
  Pick a tool-calling model to drive the agent. BlenderLLM can be served with vLLM; CAD-Coder produces CadQuery and cannot drive these tools.
* **API:** `GET /api/3d/status`, `POST /api/3d/configure`, `POST /api/3d/test?engine=`, `GET /api/3d/models`, `GET /api/3d/preview`, `POST /api/local-ai/pull`.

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

#### Making local models (Qwen, ...) act instead of talk

Local models used to answer "as an AI I cannot edit files, here is the code" instead of editing. Three causes are fixed:

1. **Context truncation.** Ollama's OpenAI-compatible `/v1` endpoint cannot set the context size, so Ollama silently cut the start of the prompt (the agent instructions and the tool list). Relay now talks to Ollama's native `/api/chat` and requests `OLLAMA_NUM_CTX` tokens (default 16384). If the prompt would not fit, the history is shortened instead of truncated.
2. **Tool calls written as text.** Qwen often writes `<tool_call>{...}</tool_call>`, a fenced JSON block or `<function=...>` XML instead of a structured call; Ollama does not convert these, so the agent saw "no tool call" and ended the task. Relay now recovers them (known tool names only). Models whose template has no tool support fall back to a text protocol automatically.
3. **A text reply ended the task.** If the model refuses, pastes code for you to apply, announces work it does not do, or answers empty, Relay sends it back to work (at most 3 times per task) before accepting the reply. Questions and tasks that already changed files are never nudged. Imprecise tool use (`edit` instead of `edit_file`, `path` instead of `filepath`, ...) is also mapped automatically.

**Settings -> Local AI Setup -> Test model inference** now also reports whether the model is *agent-ready* (native tool calls / text tool calls / none). Bigger or tool-trained models (`qwen2.5-coder:14b` and up, `qwen3`, `qwen3-coder`) work much better than 7B ones.

### Step limit

A task normally stops after 60 steps (auto-extended by 30, twice, to 120 while it keeps making progress). In the session panel, **Step limit** switches this boundary **On (60 / 120)** or **Off (unlimited)**. It also works while a task is running (it takes effect at the next step) and via `PATCH /api/sessions/{id}` with `{"unlimited_steps": true}`. With the limit off, Relay still stops a task that keeps failing or not changing the same file (6 edits in a row), and you can always Pause or Cancel; there is no cost cap, so watch usage on paid APIs.

### Ghidra integration

Give the agent full access to [Ghidra](https://github.com/NationalSecurityAgency/ghidra): import and auto-analyze binaries, decompile, disassemble, strings, imports/exports, xrefs, call graphs, memory, byte search, data types/structs, renaming, comments, function signatures, bulk export of decompiled code, and `ghidra_run_script` (Python with the entire Ghidra API) for anything else.

Setup: download and unzip Ghidra, install a **full JDK 21+** (a JRE is not enough), run `pip install -r requirements-ghidra.txt`, then open **Settings -> Ghidra**, enter the Ghidra folder, tick *Enable*, and press *Start Ghidra & test*. The page also shows what is missing.

How it works: Ghidra runs in its own worker process (PyGhidra) per Relay project and stays alive between calls, so a decompile takes milliseconds; the Ghidra project lives in `data/ghidra/<project id>` and survives restarts. A hung call or a cancelled task stops the worker, which restarts on the next call. Binaries are imported from the workspace only (`list_dir`/`find_files` hide binaries, so `ghidra_import` takes folders and globs). In Supervised mode `ghidra_run_script` asks for approval; everything else Ghidra-related only changes the Ghidra project. Tested with Ghidra 12.1.3 / PyGhidra 3.2.

### Advanced mode

Set **Mode -> Advanced** in the session panel (formerly "Reverse engineering"; this also turns the step limit off, you can turn it back on). It is a framework for large, document-driven work: **building an extensive project from its documentation**, analysing existing source code, and researching binaries with Ghidra / REA (both optional).

**Give it the documentation by dropping a TXT, MD or PDF file onto the chat** (or use the attach button). Relay does *not* search the repository for markdown files. The text is extracted on the server and stored with the message; the agent can re-read any part later through the `read_document` tool. Examples:

> *(drop `spec.pdf`)* Build the service described in the specification, in Python with tests.

> *(drop `scanner.md`)* Use Ghidra to find out how `bin/*.dll` control the scanner over FireWire, then design a Python implementation.

1. **Read.** The dropped documents are read in **one request** when they fit the model's context; otherwise they are chunked by headings, condensed into notes, and planned from the notes.
2. **Plan.** The model writes a digest and a numbered plan sized to the project (up to ~40 steps): skeleton, interfaces, one step per module, integration, tests, docs, final review against the requirements. When binaries are present, Ghidra triage steps are added.
3. **Review.** *Supervised:* the plan appears as a card where you can edit, delete or add steps, comment for a revised plan, approve, or cancel; nothing runs before approval. *Autonomous:* the plan is shown and execution starts immediately.
4. **Work.** The agent follows the plan with the workspace tools (+ Ghidra / REA when enabled), marks steps in progress/done and stores durable findings (`record_finding`, kept in the prompt even after old messages are dropped). Send `/replan` (or drop a new document) to re-plan.

Old sessions created in "Reverse engineering" mode are converted to Advanced automatically.

For local models use `OLLAMA_NUM_CTX=32768` here. The plan, digest and findings occupy part of the context on every step.

### Running Tests

Run backend unit, provider, git, and end-to-end tests:
```bash
pytest
```
The tests that drive a real Ghidra are skipped unless `GHIDRA_INSTALL_DIR` is set (and a JDK, `pyghidra` and `gcc` are present).


### Rate-limit delay (one setting per API key)

Each key has **one** delay value (seconds between two calls) and a **learn** switch.

- **Learn on** - every 10 calls in a row without a rate limit lower the delay by 0.1 s. When a rate limit is detected, 0.5 s is added to the current value, learn switches itself **off** (the delay is now the learned state) and the next key takes over.
- **Learn off** - the delay stays exactly as typed.
- You can always type a value by hand (with learn on, the probe restarts from it) or switch learn on again (it probes from the saved value). Both work in the chat header and in Settings -> API keys.

### Export / import (everything configurable)

**Settings -> Bundle** exports one `.zip` in which every part is optional, on export and on import: *settings, Ghidra configuration, REA configuration, Local AI setup, API keys, projects (+ files), chats, sessions, Ghidra cache*. API keys are encrypted with a passphrase. Chats (messages with attached images and dropped documents) and sessions (provider/model/mode, step limits, Advanced plan, tasks, usage) can be moved separately. Version-1 bundles still import.
