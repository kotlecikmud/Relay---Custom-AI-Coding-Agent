import json
import platform
import re
from typing import List, Dict, Any, Optional
from sqlalchemy.orm import Session
from backend.database.models import ProjectMemory, Project, SystemSetting
from backend.providers.base import ChatMessage, ToolCallRequest, ToolDefinition
from backend.tools.terminal import shell_description

MAX_CONTEXT_TOKENS = 16000
TOOL_OUTPUT_LIMIT = 12000   # chars of one tool result that are ever sent to the model
OLD_RESULT_LIMIT = 600      # chars kept of tool results that are no longer "recent"
RECENT_GROUPS_FULL = 3      # this many latest tool rounds keep their full output
CHARS_PER_TOKEN = 3         # conservative: code / JSON tokenise nearer 3 chars per token than 4

# ---- Editable agent instructions --------------------------------------------------------------
# These three sections of the system prompt can be overridden by the user (Settings -> Agent Prompt).
# Overrides are stored in the `system_settings` table; a missing/blank override means "use the default".
# The project facts (name, path, OS, languages, frameworks), the repository map and project memory
# are always generated automatically and are not part of these sections.
DEFAULT_SYSTEM_PROMPT = "You are an autonomous AI coding workstation agent."

DEFAULT_RULES = "\n".join([
    "1. Inspect before modifying: read the relevant code before proposing edits.",
    "2. Targeted patches: Prefer targeted search-and-replace using 'edit_file' over full rewrites. Copy the search block from the latest read_file output; include enough surrounding lines to make it unique. The editor tolerates indentation/whitespace-only differences, but ambiguous matches are rejected.",
    "2a. Recover from edit failures: Never repeat identical edit_file arguments after an error. Re-read the current file section, rebuild the search block from the latest contents, and try once with more context. If that still fails, explain the blocker instead of looping.",
    "2b. Large files: Do not rewrite an entire large source file. Use read_file with start_line/max_lines to inspect a focused region, then apply a small edit_file patch. After editing, re-read the changed region and verify the returned status is applied and verified.",
    "3. Validation: Test your changes using terminal commands when appropriate.",
    "4. Safety: Never access or modify files outside the authorized workspace.",
    "5. Plan: When starting a new task, formulate a clear concise numbered plan.",
])

DEFAULT_GUIDANCE = "\n".join([
    "- A repository map is given below. It already excludes virtualenvs, .git, dependency and build folders. "
    "Do NOT list or read the whole repo; start from the map.",
    "- Locate the code: use the 'most likely relevant files' list, then 'search_files' (text/regex) and "
    "'find_files' (by name). Prefer these over repeated 'list_dir'.",
    "- Search efficiently: search_files takes a regex, so combine synonyms in ONE call (e.g. 'thermal|label|barcode|print_chemistry') "
    "and issue several independent tool calls in a single response. Never repeat a search you already ran. "
    "After at most 3 searches, read the most promising file with read_file instead of searching again.",
    "- You have a limited number of steps. Do not spend them all exploring: once you understand the code, make the change.",
    "- Read narrowly: 'read_file' supports start_line/max_lines. Read the function you will change plus its callers/tests, not entire files.",
    "- For a bug: find the root cause and reproduce it (run the failing test or command) before editing, then re-run it afterwards.",
    "- For an update to functionality: find every place the behaviour is used (search for the symbol) so the change is complete and consistent.",
    "- Make the smallest change that solves the task, keep the existing code style, and do not touch unrelated files.",
    "- Finish with a short summary: what was wrong/changed, which files, and how it was verified.",
])

# setting key -> default text
PROMPT_SECTION_DEFAULTS: Dict[str, str] = {
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "rules": DEFAULT_RULES,
    "guidance": DEFAULT_GUIDANCE,
}
_PROMPT_SETTING_PREFIX = "agent_prompt_"
MAX_PROMPT_SECTION_CHARS = 20000


class AgentPromptSettings:
    """Reads/writes the user-editable parts of the agent system prompt."""

    @staticmethod
    def _key(section: str) -> str:
        return _PROMPT_SETTING_PREFIX + section

    @classmethod
    def get_overrides(cls, db: Session) -> Dict[str, str]:
        """Returns only the sections the user has customised."""
        keys = {cls._key(sec): sec for sec in PROMPT_SECTION_DEFAULTS}
        rows = db.query(SystemSetting).filter(SystemSetting.key.in_(list(keys))).all()
        return {keys[r.key]: r.value for r in rows if r.value and r.value.strip()}

    @classmethod
    def get_effective(cls, db: Session) -> Dict[str, str]:
        overrides = cls.get_overrides(db)
        return {sec: overrides.get(sec, default) for sec, default in PROMPT_SECTION_DEFAULTS.items()}

    @classmethod
    def save(cls, db: Session, values: Dict[str, Optional[str]]) -> None:
        """Saves sections. A blank value or one equal to the default clears the override."""
        for sec, value in values.items():
            if sec not in PROMPT_SECTION_DEFAULTS or value is None:
                continue
            value = value.replace("\r\n", "\n").strip()
            if len(value) > MAX_PROMPT_SECTION_CHARS:
                raise ValueError(f"'{sec}' is too long (max {MAX_PROMPT_SECTION_CHARS} characters).")
            rec = db.query(SystemSetting).filter(SystemSetting.key == cls._key(sec)).first()
            if not value or value == PROMPT_SECTION_DEFAULTS[sec]:
                if rec:
                    db.delete(rec)
                continue
            if rec:
                rec.value = value
            else:
                db.add(SystemSetting(key=cls._key(sec), value=value))
        db.commit()

    @classmethod
    def reset(cls, db: Session, sections: Optional[List[str]] = None) -> None:
        targets = [cls._key(sec) for sec in (sections or PROMPT_SECTION_DEFAULTS)]
        db.query(SystemSetting).filter(SystemSetting.key.in_(targets)).delete(synchronize_session=False)
        db.commit()


class ContextManager:
    @staticmethod
    def load_project_memory(db: Session, project_id: str) -> List[Dict[str, Any]]:
        memories = db.query(ProjectMemory).filter(ProjectMemory.project_id == project_id).all()
        return [{"key": m.key, "category": m.category, "content": m.content} for m in memories]

    @staticmethod
    def save_project_memory(db: Session, project_id: str, key: str, category: str, content: str):
        existing = db.query(ProjectMemory).filter(
            ProjectMemory.project_id == project_id,
            ProjectMemory.key == key
        ).first()
        if existing:
            existing.content = content
        else:
            mem = ProjectMemory(project_id=project_id, key=key, category=category, content=content)
            db.add(mem)
        db.commit()

    @staticmethod
    def build_system_prompt(
        project: Project,
        memories: List[Dict[str, Any]],
        repo_context: Optional[str] = None,
        overrides: Optional[Dict[str, str]] = None,
        unlimited_steps: bool = False,
        max_memory_chars: int = 9000,
    ) -> str:
        """
        `unlimited_steps` drops the guidance line that warns about a limited step budget.
        `max_memory_chars` bounds the persistent-memory section (newest entries win) so many reverse-engineering
        findings cannot crowd the context window of small local models.
        `overrides` maps a section name ('system_prompt', 'rules', 'guidance') to user-supplied text
        (see AgentPromptSettings). Missing/blank sections fall back to the defaults.
        """
        text = {**PROMPT_SECTION_DEFAULTS, **{k: v for k, v in (overrides or {}).items() if v and v.strip()}}

        prompt_lines = [
            text["system_prompt"],
            f"Current Project: {project.name}",
            f"Project Path: {project.path}",
            f"Operating System: {platform.system()} - terminal commands run in: {shell_description()}",
            f"Detected Languages: {', '.join(project.detected_languages or [])}",
            f"Detected Frameworks: {', '.join(project.detected_frameworks or [])}",
            "",
            "Rules & Policies:",
            text["rules"],
            "Maintain explicit self-notes, reasoning steps, hypotheses, and progress updates as you work so the user can follow your thoughts and progress in real time.",
            "",
            "Working in a large repository (fix a bug / change a feature):",
            text["guidance"],
        ]
        if unlimited_steps:
            prompt_lines = [ln for ln in prompt_lines if "limited number of steps" not in ln]

        if repo_context:
            prompt_lines += ["", repo_context]

        if memories:
            prompt_lines.append("\nProject Persistent Memory:")
            entries = [f"- [{m['category']}] {m['key']}: {m['content']}" for m in memories]
            kept, used = [], 0
            for entry in reversed(entries):               # newest first, stop at the budget
                if used + len(entry) > max_memory_chars and kept:
                    break
                kept.append(entry[:max_memory_chars])
                used += len(entry)
            if len(kept) < len(entries):
                prompt_lines.append(f"(showing the newest {len(kept)} of {len(entries)} entries)")
            prompt_lines += list(reversed(kept))

        return "\n".join(prompt_lines)

    @staticmethod
    def build_handoff_note(
        from_label: Optional[str],
        to_label: Optional[str],
        reason: Optional[str],
        main_goal: str,
        plan_steps: List[str],
        files_touched: List[str],
    ) -> str:
        lines = [
            f"[Handoff] The previous model/API key ({from_label or 'unknown'}) became unavailable"
            f"{f' ({reason})' if reason else ''}. You ({to_label or 'next model'}) are continuing the SAME task.",
            f"Task: {main_goal[:600]}",
        ]
        if plan_steps:
            lines.append("Plan so far: " + "; ".join(f"{i}. {d}" for i, d in enumerate(plan_steps[:10], 1)))
        if files_touched:
            lines.append("Files already touched: " + ", ".join(files_touched[:20]))
        lines.append(
            "Continue from the last tool result in the conversation. Do not restart or repeat work that is already done."
        )
        return "\n".join(lines)

    @staticmethod
    def parse_plan_steps(text: str) -> List[str]:
        """
        Extracts numbered steps from markdown plan like:
        1. Inspect repository
        2. Apply changes
        """
        steps = []
        for line in text.splitlines():
            line_str = line.strip()
            match = re.match(r"^(\d+)\.\s+(.+)$", line_str)
            if match:
                steps.append(match.group(2).strip("*_ "))
        return steps

    # ---- tool output / history hygiene -----------------------------------------
    @staticmethod
    def truncate_tool_output(text: str, limit: int = TOOL_OUTPUT_LIMIT) -> str:
        if text is None or len(text) <= limit:
            return text or ""
        head, tail = int(limit * 0.7), int(limit * 0.25)
        omitted = len(text) - head - tail
        return f"{text[:head]}\n... [{omitted} characters omitted; narrow the request (line range / search) to see more] ...\n{text[-tail:]}"

    @staticmethod
    def sanitize_history(messages: List[ChatMessage]) -> List[ChatMessage]:
        """
        Providers reject a conversation where an assistant tool call has no matching tool result
        (cancelled / crashed task) or a tool result has no matching call. Repair both so history can be
        replayed to ANY provider - essential when a task is handed off to another model.
        """
        out: List[ChatMessage] = []
        i, n = 0, len(messages)
        while i < n:
            m = messages[i]
            if m.role == "assistant" and m.tool_calls:
                j = i + 1
                results: Dict[str, ChatMessage] = {}
                while j < n and messages[j].role == "tool":
                    if messages[j].tool_call_id:
                        results.setdefault(messages[j].tool_call_id, messages[j])
                    j += 1
                out.append(m)
                for tc in m.tool_calls:
                    out.append(results.get(tc.id) or ChatMessage(
                        role="tool", tool_call_id=tc.id,
                        content="Tool call was interrupted before it produced a result.",
                    ))
                i = j
            elif m.role == "tool":
                i += 1  # orphan result: drop
            else:
                out.append(m)
                i += 1
        return out

    @staticmethod
    def _task_user(users: List[ChatMessage]) -> Optional[ChatMessage]:
        """The latest message the person actually wrote. Harness nudges are also 'user' messages and must not push it out."""
        return next((u for u in reversed(users) if not (u.content or "").lstrip().startswith("[Harness]")), None)

    @staticmethod
    def _size(m: ChatMessage) -> int:
        size = len(m.content or "") + 4000 * len(m.images or [])   # a picture costs roughly 1-1.5k tokens
        for tc in m.tool_calls or []:
            size += len(json.dumps(tc.arguments, default=str)) + len(tc.name)
        return size

    @staticmethod
    def _group_rounds(messages: List[ChatMessage]) -> List[List[ChatMessage]]:
        """Group [assistant+tool_calls, tool, tool...] so a call is never separated from its results."""
        groups: List[List[ChatMessage]] = []
        i, n = 0, len(messages)
        while i < n:
            m = messages[i]
            if m.role == "assistant" and m.tool_calls:
                j = i + 1
                while j < n and messages[j].role == "tool":
                    j += 1
                groups.append(messages[i:j])
                i = j
            else:
                groups.append([m])
                i += 1
        return groups

    @staticmethod
    def _digest(dropped: List[List[ChatMessage]]) -> str:
        read, edited, ran = [], [], 0
        for g in dropped:
            for m in g:
                for tc in m.tool_calls or []:
                    path = tc.arguments.get("filepath")
                    if tc.name in ("write_file", "edit_file") and path and path not in edited:
                        edited.append(path)
                    elif tc.name == "read_file" and path and path not in read:
                        read.append(path)
                    elif tc.name == "run_terminal":
                        ran += 1
        parts = []
        if read:
            parts.append("read " + ", ".join(read[:12]) + (" ..." if len(read) > 12 else ""))
        if edited:
            parts.append("edited " + ", ".join(edited[:12]) + (" ..." if len(edited) > 12 else ""))
        if ran:
            parts.append(f"ran {ran} command(s)")
        return ("Already done earlier in this task: " + "; ".join(parts) + ".") if parts else ""

    # ---- fitting a request under a hard per-request token limit ----------------
    @staticmethod
    def estimate_request_tokens(messages: List[ChatMessage], tools: Optional[List[ToolDefinition]] = None) -> int:
        """Rough size of one request (messages + tool schemas), erring on the high side."""
        chars = sum(ContextManager._size(m) + 16 for m in messages)
        if tools:
            chars += len(json.dumps([t.model_dump() for t in tools], default=str))
        return chars // CHARS_PER_TOKEN + 1

    @staticmethod
    def _clip_args(tc: ToolCallRequest, cap: int) -> ToolCallRequest:
        """Shorten very long string arguments (e.g. the full text of a write_file call) of an old tool call."""
        new_args = {}
        for k, v in (tc.arguments or {}).items():
            if isinstance(v, str) and len(v) > cap:
                new_args[k] = v[:cap] + f"... [{len(v) - cap} characters omitted from history]"
            else:
                new_args[k] = v
        return tc.model_copy(update={"arguments": new_args})

    @staticmethod
    def _squeeze(messages: List[ChatMessage], msg_chars: int, tool_cap: int, system_share: float,
                 clip_last_round: bool) -> List[ChatMessage]:
        """One harsher pass: shorter tool results / call arguments, shorter system prompt, fewer old rounds."""
        size = ContextManager._size
        system_msgs = [m for m in messages if m.role == "system"]
        system_msg = system_msgs[0] if system_msgs else None
        notes = system_msgs[1:]            # e.g. the "earlier turns were compacted" digest
        rest = [m for m in messages if m.role != "system"]
        users = [m for m in rest if m.role == "user"]
        task_user = ContextManager._task_user(users)
        pinned = {id(users[0]), id(users[-1])} | ({id(task_user)} if task_user else set()) if users else set()   # the task description is never dropped
        groups = ContextManager._group_rounds(rest)

        def shrink(m: ChatMessage, last: bool) -> ChatMessage:
            if m.role == "tool" and len(m.content or "") > tool_cap:
                return ChatMessage(role="tool", tool_call_id=m.tool_call_id,
                                   content=m.content[:tool_cap] + "\n... [shortened to fit the request size limit]")
            if m.role == "assistant" and m.tool_calls and (clip_last_round or not last):
                return m.model_copy(update={"tool_calls": [ContextManager._clip_args(tc, 400) for tc in m.tool_calls]})
            if m.role == "assistant" and (clip_last_round or not last) and len(m.content or "") > 2000:
                return m.model_copy(update={"content": m.content[:2000] + " ... [shortened]"})
            return m

        pinned_groups = {gi for gi, g in enumerate(groups) if any(id(m) in pinned for m in g)}
        groups = [[m if id(m) in pinned else shrink(m, gi == len(groups) - 1) for m in g] for gi, g in enumerate(groups)]

        sys_out: List[ChatMessage] = []
        if system_msg:
            allowed = max(1500, int(msg_chars * system_share))
            text = system_msg.content or ""
            if len(text) > allowed:
                head, tail = int(allowed * 0.7), int(allowed * 0.3)
                text = text[:head] + "\n... [system prompt shortened to fit the request size limit] ...\n" + text[-tail:]
            sys_out = [ChatMessage(role="system", content=text)]
        sys_out += [ChatMessage(role="system", content=(n.content or "")[:600]) for n in notes]

        # drop the oldest unpinned rounds until the rest fits (always keep the newest round)
        entries = list(enumerate(groups))
        total = lambda es: sum(size(m) + 16 for m in sys_out) + sum(size(m) + 16 for _, g in es for m in g)
        while total(entries) > msg_chars:
            victim = next((e for e in entries[:-1] if e[0] not in pinned_groups), None)
            if victim is None:
                break
            entries.remove(victim)
        return ContextManager.sanitize_history([*sys_out, *[m for _, g in entries for m in g]])

    @staticmethod
    def fit_to_limit(
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]],
        limit_tokens: int,
        safety: float = 0.85,
        completion_reserve: int = 1024,
    ) -> List[ChatMessage]:
        """
        Shrink a request so it stays under `limit_tokens` (a provider's hard per-request limit, e.g. Groq's
        free-tier 8000 tokens per minute). Order of preference: drop old rounds, shorten old tool results, shorten
        long call arguments, shorten the system prompt. Tool calls are never separated from their results.
        """
        est = ContextManager.estimate_request_tokens
        budget = max(1200, int(limit_tokens * safety) - completion_reserve)
        if est(messages, tools) <= budget:
            return messages
        tools_tokens = est([], tools) if tools else 0
        msg_chars = max(1500, budget - tools_tokens) * CHARS_PER_TOKEN
        out = ContextManager.compact_context(messages, max_tokens=msg_chars // 4)
        for tool_cap, share, clip_last in ((4000, 0.5, False), (1500, 0.4, False), (500, 0.3, True)):
            if est(out, tools) <= budget:
                break
            out = ContextManager._squeeze(out, msg_chars, tool_cap, share, clip_last)
        return out

    @staticmethod
    def compact_context(messages: List[ChatMessage], max_tokens: int = MAX_CONTEXT_TOKENS) -> List[ChatMessage]:
        """
        Keeps the system prompt, the first and the CURRENT user request, and as many of the most recent
        complete tool rounds as fit. Tool calls are never separated from their results, old tool results
        are shortened, and a digest of what was dropped is added so the model does not redo work.
        """
        size = ContextManager._size
        if sum(size(m) for m in messages) // 4 <= max_tokens:
            return messages

        system_msg = next((m for m in messages if m.role == "system"), None)
        rest = [m for m in messages if m.role != "system"]
        users = [m for m in rest if m.role == "user"]
        first_user, last_user = (users[0], users[-1]) if users else (None, None)
        task_user = ContextManager._task_user(users)
        if task_user is first_user or task_user is last_user:
            task_user = None

        groups = ContextManager._group_rounds(rest)
        pinned = [m for m in (system_msg, first_user, task_user, last_user) if m is not None]
        budget = int(max_tokens * 4 * 0.85) - sum(size(m) for m in pinned)

        kept: List[List[ChatMessage]] = []
        used = 0
        for rank, g in enumerate(reversed(groups)):
            fresh = rank < RECENT_GROUPS_FULL  # freshest rounds keep full output, older ones are shortened below
            g_size = sum(
                size(m) if (fresh or m.role != "tool") else min(size(m), OLD_RESULT_LIMIT + 40)
                for m in g
            )
            if kept and used + g_size > budget:
                break
            kept.append(g)
            used += g_size
        kept.reverse()
        dropped = groups[: len(groups) - len(kept)]

        # shorten results of rounds that are no longer the freshest
        shortened: List[ChatMessage] = []
        for gi, g in enumerate(kept):
            fresh = gi >= len(kept) - RECENT_GROUPS_FULL
            for m in g:
                if m.role == "tool" and not fresh and len(m.content or "") > OLD_RESULT_LIMIT:
                    m = ChatMessage(role="tool", tool_call_id=m.tool_call_id,
                                    content=m.content[:OLD_RESULT_LIMIT] + "\n... [older output shortened]")
                shortened.append(m)

        kept_ids = {id(m) for g in kept for m in g}
        out: List[ChatMessage] = []
        if system_msg:
            out.append(system_msg)
        if first_user and id(first_user) not in kept_ids:
            out.append(first_user)
        note = "[Note: Earlier conversation turns were compacted to conserve context window.] " + ContextManager._digest(dropped)
        out.append(ChatMessage(role="system", content=note.strip()))
        if task_user and id(task_user) not in kept_ids:
            out.append(task_user)
        if last_user and id(last_user) not in kept_ids and last_user is not first_user:
            out.append(last_user)
        out.extend(shortened)
        return ContextManager.sanitize_history(out)
