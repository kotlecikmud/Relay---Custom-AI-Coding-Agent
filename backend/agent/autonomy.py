"""
Keeps the agent acting instead of talking.

A reply without tool calls ends a task ("Completed"). That is right for a final summary, but small / local models often use that
slot to answer "as an AI I cannot edit files, but here is the code ..." or to paste a code block for the user to apply. This module
detects such *passive* replies so the agent loop can push the model back into tool use (a few times) instead of giving up.

Deliberately conservative: it only fires when the task asks for a change, nothing has been modified yet, and the reply looks like
a refusal / code dump / announcement / empty answer. Pure questions are never nudged.
"""
from __future__ import annotations

import re
from typing import Optional

MAX_NUDGES = 3

_ACTION = re.compile(
    r"\b(fix|update|edit|change|modify|implement|add|create|write|refactor|remove|delete|rename|rewrite|patch|apply|build|generate|"
    r"integrate|install|configure|migrate|convert|replace|improve|optimi[sz]e|debug|resolve|correct|extend|allow|enable|disable|"
    r"toggle|port|make|set up|decompile|reverse|analy[sz]e|research|investigate|find out|reimplement|design|model|sculpt|sketch)\b", re.IGNORECASE)

_REFUSAL = re.compile(
    r"as an ai( language)? model|i'?m (just )?an ai\b|i am (just )?an ai\b|"
    r"\bi (cannot|can't|can not|am unable to|am not able to|'m unable to|don't have the ability to|do not have the ability to|"
    r"don't have access|do not have access)\b[^.\n]{0,80}\b(edit|modify|update|change|access|write|create|run|execute|read|open|interact|"
    r"directly|files?)\b|"
    r"\bi('m| am) unable to (directly )?(edit|modify|access|update|write)|"
    r"(here('s| is)|below (is|are)|following (is|are)) (how|what|the (updated|modified|corrected|fixed|complete|full|new)|an? (updated|example|modified))|"
    r"\byou (can|could|should|will need to|'ll need to|may|need to) (update|modify|change|edit|replace|add|create|copy|paste|apply|use the following)|"
    r"copy (and|&) paste|\bi (can )?(suggest|recommend) (the following|that you)|"
    r"(let me know|feel free to ask) if you('d| would)? (like|need|want)",
    re.IGNORECASE)

_ANNOUNCE_TAIL = re.compile(
    r"(?:let me|i('| wi)ll|i am going to|i'm going to|next,? i('| wi)ll|now,? i('| wi)ll|i will now|let's)\b[^\n]{0,220}[:.]?\s*$",
    re.IGNORECASE)
_FENCE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)

# Tools that change something (a reply after one of these is a normal wrap-up and is never nudged)
MUTATING_TOOLS = {
    "write_file", "edit_file", "delete_file", "git_commit", "git_init",
    "ghidra_rename", "ghidra_comment", "ghidra_set_signature", "ghidra_set_type", "ghidra_create_function",
    "ghidra_export", "ghidra_run_script", "ghidra_import", "record_finding",
    # 3D modeling mode: a project file was written / changed / removed
    "create_solidcraft_project", "modify_solidcraft_project", "create_blender_project", "modify_blender_project", "delete_3d_project",
}


# Verbs that mean "the files should be different afterwards" (narrower than _ACTION: analysing / researching changes nothing)
_CHANGE = re.compile(
    r"\b(fix|update|edit|change|modify|implement|add|create|write|refactor|remove|delete|rename|rewrite|patch|apply|build|generate|"
    r"integrate|install|configure|migrate|convert|replace|improve|optimi[sz]e|resolve|correct|extend|allow|enable|disable|toggle|"
    r"port|make|set up|reimplement|move|split|merge|clean up|redesign|restyle|translate)\b", re.IGNORECASE)
_INFO_START = re.compile(r"^\s*(what|why|how|where|when|who|which|explain|describe|summari[sz]e|list|show me|tell me|walk me)\b", re.IGNORECASE)
_STRONG = re.compile(r"\b(fix|implement|add|create|write|refactor|remove|delete|rename|rewrite|patch|update|change|edit|modify|replace|migrate|convert|make)\b", re.IGNORECASE)
# Tasks that are done by running commands, so "no file edited" is not a sign of failure
_COMMAND_TASK = re.compile(r"\b(run|execute|start|launch|install|test|pytest|build|compile|deploy|serve|npm|pip|git|commit|push|pull|clone|init|set up|setup|venv|lint|format|configure)\b", re.IGNORECASE)
_NO_CHANGE = re.compile(r"^\W*(no (code |file )?changes? (are |is )?(needed|required|necessary)|nothing (needs|to) (to )?(be )?chang)", re.IGNORECASE)


def expects_change(task_prompt: str) -> bool:
    """The task asks for files to be changed (as opposed to a question, an explanation or an analysis)."""
    text = task_prompt or ""
    if not _CHANGE.search(text):
        return False
    if _INFO_START.match(text) and not _STRONG.search(text):
        return False
    return True


def terminal_counts_as_work(task_prompt: str) -> bool:
    return bool(_COMMAND_TASK.search(task_prompt or ""))


def claims_no_change_needed(reply: Optional[str]) -> bool:
    return bool(_NO_CHANGE.match((reply or "").strip()))


def unchanged_message(attempt: int) -> str:
    """Sent when the model says it is finished but no file was modified although the task asks for a change."""
    return (
        "[Harness] You said the task is done, but you have not modified any file in this task, and the task asks for a change. "
        "Do not report success for work that was not done. Apply the change now with edit_file (targeted) or write_file (new/whole "
        "file) and then verify it. If the code ALREADY does what was asked, quote the exact existing lines that prove it and start "
        "your reply with 'NO CHANGES NEEDED:'. "
        + ("This is your last chance: either call a tool that changes a file now, or start with 'NO CHANGES NEEDED:' and justify it."
           if attempt >= 2 else "")
    ).strip()


def wants_action(task_prompt: str) -> bool:
    return bool(_ACTION.search(task_prompt or ""))


def passive_reason(content: Optional[str], task_prompt: str, *, mutated: bool) -> Optional[str]:
    """Why this text-only reply should not end the task ('empty' | 'refusal' | 'code_dump' | 'announced'), or None."""
    text = (content or "").strip()
    if not text:
        return "empty"
    if mutated or not wants_action(task_prompt):
        return None
    if _REFUSAL.search(text):
        return "refusal"
    if any(len([l for l in m.group(1).splitlines() if l.strip()]) >= 3 for m in _FENCE.finditer(text)):
        return "code_dump"
    if _ANNOUNCE_TAIL.search(text) and len(text) < 1200:
        return "announced"
    return None


def nudge_message(reason: str, attempt: int, mutated: bool = False) -> str:
    """The correction sent back to the model as a user message (not shown in the chat)."""
    if reason == "empty" and mutated:
        return ("[Harness] Your last reply was empty. If the task is complete, reply with a short summary of what you changed and how you "
                "verified it; otherwise continue by calling the next tool.")
    head = {
        "empty": "Your last reply was empty.",
        "refusal": "You DO have tools in this environment and can change files yourself; saying you cannot is wrong.",
        "code_dump": "You answered with code in the chat instead of applying it. The user wants the files changed, not code to copy.",
        "announced": "You said what you would do but did not do it.",
    }.get(reason, "Your last reply did not act on the task.")
    body = (
        f"[Harness] {head} Do the work now by calling a tool: inspect with read_file / search_files / find_files if you must, then apply "
        "the change with edit_file (targeted) or write_file (new/whole file), and verify with run_terminal where sensible. "
        "Do not paste code into the chat. "
    )
    if attempt >= 2:
        body += (
            "If your tool-calling interface is not working, write the call as text in exactly this form and it will be executed: "
            '<tool_call>{"name": "write_file", "arguments": {"filepath": "path/to/file", "content": "..."}}</tool_call> . '
        )
    body += "Only if the task genuinely needs no file changes, reply in 1-3 plain sentences without code blocks."
    return body
