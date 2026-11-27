# Changes in this update

**Agent edits** - `edit_file` now matches through CRLF files, shifted indentation, blank-line differences and typo-level near-misses (>=90 % similar, unambiguous); failures show the closest real text with line numbers. Missing/truncated tool arguments are named in the error. Anthropic `max_tokens` raised (4096 -> 8192/16000 by model family). Repeated edit failures no longer end the task at 6: hint -> `edit_file` locked for that file (use `write_file`) -> stop only after 10.

**Live edits** - OpenAI-compatible providers (OpenAI, Groq, vLLM, LM Studio) and Anthropic now really stream. The chat shows an edit card (red/green lines) while the model types it. Gemini/Ollama show the full edit before the tool runs.

**Git / tree refresh** - tree and git are fetched independently, forced refresh never waits on a hung poll, 30 s client timeout, backend coalesces and times out reads, git child processes are killed after 20 s.

**Rate limit** - editable per key (Automatic / Manual) in the Add and Edit dialogs. Learned mode: never reset by the clock; -0.1 s per 10 good calls, +0.2 s on a rate limit; limit = median of the last 200 good delays.

**Bundle** - Settings -> Export / Import: one zip with keys (passphrase-encrypted, re-encrypted for the new machine), settings, projects (+ optional files / .git).

**Change root directory** - folder icon on a project card and in the workspace sidebar; `PATCH /api/projects/{id}`.

Also fixed: single-project export crashed on memories (`.value` vs `.content`).

**Custom step limit** - the fixed 60/120 is replaced by a number you choose: per chat in the chat header, or as the default in Settings. A custom number is exact (no auto-extension) and also applies to a task that is already running. Empty = old behaviour (60, extended to 120 while progressing).

**Header autosave** - step limit and the API key's rate-limit delay are editable in the chat header; both save 660 ms after the last keystroke (and on blur / Enter).
