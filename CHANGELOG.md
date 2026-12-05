# Changelog

Generated from `CHANGELOG.json` by `scripts/release.py` - do not edit by hand.

## 2.2.0 - 2026-12-05

### Added
- Ensured the chat header (showing ai_provider, mode, key_details) in RightPanel.tsx is fully collapsible with a collapse/expand toggle button.

### Changed
- Renamed auto rate-limit mode to 'learn' across frontend components (RateLimitField.tsx, HeaderLimitFields.tsx, SettingsView.tsx) and documentation/labels.

### Fixed
- Added detection (hasGit) based on gitStatus?.is_git.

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
