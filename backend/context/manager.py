import platform
import re
from typing import List, Dict, Any, Optional
from sqlalchemy.orm import Session
from backend.database.models import ProjectMemory, Project
from backend.providers.base import ChatMessage
from backend.tools.terminal import shell_description

MAX_CONTEXT_TOKENS = 16000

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
    def build_system_prompt(project: Project, memories: List[Dict[str, Any]]) -> str:
        prompt_lines = [
            "You are an autonomous AI coding workstation agent.",
            f"Current Project: {project.name}",
            f"Project Path: {project.path}",
            f"Operating System: {platform.system()} - terminal commands run in: {shell_description()}",
            f"Detected Languages: {', '.join(project.detected_languages or [])}",
            f"Detected Frameworks: {', '.join(project.detected_frameworks or [])}",
            "",
            "Rules & Policies:",
            "1. Inspect before modifying: Check directory structure and relevant files before proposing edits.",
            "2. Targeted patches: Prefer targeted search-and-replace using 'edit_file' over full rewrites.",
            "3. Validation: Test your changes using terminal commands when appropriate.",
            "4. Safety: Never access or modify files outside authorized workspace. Keep 'DPC/' completely untouched.",
            "5. Plan: When starting a new task, formulate a clear concise numbered plan.",
        ]

        if memories:
            prompt_lines.append("\nProject Persistent Memory:")
            for m in memories:
                prompt_lines.append(f"- [{m['category']}] {m['key']}: {m['content']}")

        return "\n".join(prompt_lines)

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

    @staticmethod
    def compact_context(messages: List[ChatMessage], max_tokens: int = MAX_CONTEXT_TOKENS) -> List[ChatMessage]:
        """
        Preserves original system prompt, user initial prompt, recent messages, and summarizes older turns.
        """
        # If total estimated tokens < max_tokens, return as is
        total_chars = sum(len(m.content) for m in messages)
        if total_chars // 4 <= max_tokens:
            return messages

        system_msg = [m for m in messages if m.role == "system"]
        user_initial = [m for m in messages if m.role == "user"][:1]
        recent = messages[-8:]

        compacted = []
        if system_msg:
            compacted.append(system_msg[0])
        if user_initial and user_initial[0] not in recent:
            compacted.append(user_initial[0])
        compacted.append(ChatMessage(
            role="system",
            content="[Note: Previous conversation turns have been compacted to conserve context window]",
        ))
        for m in recent:
            if m not in compacted:
                compacted.append(m)

        return compacted
