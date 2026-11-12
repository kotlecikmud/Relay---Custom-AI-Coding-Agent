import json
import platform
import re
from typing import List, Dict, Any, Optional
from sqlalchemy.orm import Session
from backend.database.models import ProjectMemory, Project
from backend.providers.base import ChatMessage
from backend.tools.terminal import shell_description

MAX_CONTEXT_TOKENS = 16000
TOOL_OUTPUT_LIMIT = 12000   # chars of one tool result that are ever sent to the model
OLD_RESULT_LIMIT = 600      # chars kept of tool results that are no longer "recent"
RECENT_GROUPS_FULL = 3      # this many latest tool rounds keep their full output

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
    ) -> str:
        prompt_lines = [
            "You are an autonomous AI coding workstation agent.",
            f"Current Project: {project.name}",
            f"Project Path: {project.path}",
            f"Operating System: {platform.system()} - terminal commands run in: {shell_description()}",
            f"Detected Languages: {', '.join(project.detected_languages or [])}",
            f"Detected Frameworks: {', '.join(project.detected_frameworks or [])}",
            "",
            "Rules & Policies:",
            "1. Inspect before modifying: read the relevant code before proposing edits.",
            "2. Targeted patches: Prefer targeted search-and-replace using 'edit_file' over full rewrites.",
            "3. Validation: Test your changes using terminal commands when appropriate.",
            "4. Safety: Never access or modify files outside authorized workspace. Keep 'DPC/' completely untouched.",
            "5. Plan: When starting a new task, formulate a clear concise numbered plan.",
            "",
            "Working in a large repository (fix a bug / change a feature):",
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
        ]

        if repo_context:
            prompt_lines += ["", repo_context]

        if memories:
            prompt_lines.append("\nProject Persistent Memory:")
            for m in memories:
                prompt_lines.append(f"- [{m['category']}] {m['key']}: {m['content']}")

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
    def _size(m: ChatMessage) -> int:
        size = len(m.content or "")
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

        groups = ContextManager._group_rounds(rest)
        pinned = [m for m in (system_msg, first_user, last_user) if m is not None]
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
        if last_user and id(last_user) not in kept_ids and last_user is not first_user:
            out.append(last_user)
        out.extend(shortened)
        return ContextManager.sanitize_history(out)
