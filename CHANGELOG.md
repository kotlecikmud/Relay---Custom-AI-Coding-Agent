# Changelog

Generated from `CHANGELOG.json` by `scripts/release.py` - do not edit by hand.

## 3.1.0 - 2026-12-06

### Added
- 1. Collapsible chat headerIn RightPanel.tsx, the "Autonomous Agent" title row is now a toggle with a chevron.Collapsing hides the provider, safety, mode, step-limit and API key details, and shows a one-line summary instead (provider · mode · key label).The task status bar and the Chat/Notes/Console tabs stay visible, and the state is remembered in the browser.
- 2. "Learn" modeRename: auto is now "learn" in the settings dialogs and the chat header.While learn is on: every 10 calls without a rate limit lower the delay by 0.1 s.On a rate limit: 0.5 s is added to the current value, learn switches itself off (the learned state), and the router moves on to the next key. Quota and outage errors leave the delay alone.Manual control: typing a value always works, and with learn on the probing restarts from it. Ticking learn on again probes from the saved value.

### Changed
- 3. Git tab disabled without a repositoryIn LeftSidebar.tsx, the Git tab is greyed out with a tooltip once the git status says the project root isn't a repo. If you were on that tab, it falls back to Files.The backend only checks the root folder, not parent folders, so a repo in a parent directory doesn't count.This tab is in the left sidebar in this codebase, and I assumed that's the one you meant.The tab stays enabled while the status is still loading, and is only disabled once the status reports no repo.

## 3.0.0 - 2026-12-06

**3_1_1**

### Fixed
- fixed mambo jumbo with commits

## 2.1.1 - 2026-12-04

**Updater fix**

### Fixed
- Fixed updater

## 2.1.0 - 2026-12-04

### Changed
- -

## 2.0.0 - 2026-12-04

**Initial release**

### Added
- init?

## 1.1.0 - 2026-12-03

**Automatic updates from GitHub, Polish and English interface**

### Added
- Update system: Relay checks the GitHub release branch, shows a notification when a new version is available and installs it with one click.
- Every update is fetched into a separate ref and verified first: the commit SHA is cross-checked with the GitHub API and every file against SHA-256 hashes in update-manifest.json.
- Configuration (.env, database, settings) is backed up before each update; if the new version fails to start, the old code and the backup are restored automatically.
- "What's new" window after an update, read from CHANGELOG.json.
- Polish and English user interface with a language switch in the sidebar and in Settings.
- Versioning (VERSION file, semantic versions) and a bilingual changelog maintained with scripts/release.py.

### Changed
- start.bat now launches the new supervisor (scripts/run_server.py), which applies updates between server runs.
- upload.bat pushes to the dev branch and can prepare a release; GitHub Actions then tests it and publishes it to the release branch used by end users.

## 1.0.0 - 2026-11-30

**Baseline release (initial changelog entry)**

### Added
- Large-repository support: repository map, persistent index, compact chat progress and bounded tool output.
- Quota / key handoff: automatic switching to the next API key or provider on quota, rate-limit, overload or rejected-key errors.
- Groq provider with automatic selection of the best coding model.
- Local AI setup wizard for Ollama and LM Studio, with an agent-readiness test.
- Step limit switch (60 / 120 or unlimited), also while a task is running.
- Ghidra integration (decompile, disassemble, xrefs, scripts) and REA (Reverse Engineer Anything) MCP integration.
- One rate-limit delay per API key, with an automatic learning mode.
- Export / import bundle of everything configurable, with encrypted API keys.

### Changed
- "Reverse engineering" mode became Advanced mode: document-driven planning with plan review, findings and /replan.

### Fixed
- Local models (Qwen and others) now act instead of only talking: native Ollama chat with a configurable context window and recovery of text-style tool calls.
