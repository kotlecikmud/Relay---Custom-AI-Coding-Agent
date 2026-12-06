import asyncio
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional
from backend.providers.base import ToolDefinition
from backend.tools.filesystem import FilesystemTools
from backend.tools.terminal import TerminalRunner, shell_description
from backend.vcs.manager import GitManager
from backend.ghidra_bridge.tools import (
    GHIDRA_TOOL_DEFINITIONS, GHIDRA_TOOL_NAMES, GHIDRA_NEEDS_APPROVAL, GhidraToolRunner, describe_ghidra_call,
)
from backend.rea_bridge.tools import REA_TOOL_DEFINITIONS, REA_TOOL_NAMES, ReaToolRunner, describe_rea_call
from backend.cad_3d_bridge.tools import (
    CAD3D_TOOL_NAMES, Cad3DToolRunner, describe_cad3d_call, get_cad3d_tool_definitions,
)

TOOL_DEFINITIONS = [
    ToolDefinition(
        name="list_dir",
        description="List directories and files in workspace.",
        parameters={
            "type": "object",
            "properties": {
                "subpath": {"type": "string", "description": "Subdirectory to list (defaults to '.')"},
                "max_depth": {"type": "integer", "description": "Maximum directory depth to traverse (defaults to 3)"},
            },
        },
    ),
    ToolDefinition(
        name="read_file",
        description="Read a file (or a line range of it) from the workspace. Large files are returned in sections; use start_line/max_lines.",
        parameters={
            "type": "object",
            "properties": {
                "filepath": {"type": "string", "description": "Relative file path to read"},
                "start_line": {"type": "integer", "description": "1-based first line to read (defaults to 1). Use with max_lines to read a section of a large file."},
                "max_lines": {"type": "integer", "description": "Maximum lines to read (defaults to 400)"},
            },
            "required": ["filepath"],
        },
    ),
    ToolDefinition(
        name="write_file",
        description="Write or overwrite a file in workspace.",
        parameters={
            "type": "object",
            "properties": {
                "filepath": {"type": "string", "description": "Relative file path to write"},
                "content": {"type": "string", "description": "Full file content to write"},
            },
            "required": ["filepath", "content"],
        },
    ),
    ToolDefinition(
        name="edit_file",
        description=("Targeted patch / search-and-replace modification of a file. Provide a unique multi-line search_block copied from the CURRENT file. "
                         "The editor first tries exact matching, then a unique whitespace/indentation-normalized whole-line match. "
                         "If it fails, re-read the current target lines and construct a new block; never repeat the same failed arguments. "
                         "Python edits are syntax-checked when the original file is valid and writes are atomic."),
        parameters={
            "type": "object",
            "properties": {
                "filepath": {"type": "string", "description": "Relative file path to edit"},
                "search_block": {"type": "string", "description": "Exact text block to replace"},
                "replace_block": {"type": "string", "description": "Replacement text block"},
            },
            "required": ["filepath", "search_block", "replace_block"],
        },
    ),
    ToolDefinition(
        name="delete_file",
        description="Delete a file or directory in workspace.",
        parameters={
            "type": "object",
            "properties": {
                "filepath": {"type": "string", "description": "Relative path to delete"},
            },
            "required": ["filepath"],
        },
    ),
    ToolDefinition(
        name="search_files",
        description="Search workspace files by text pattern or regex using ripgrep or python search.",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Text or regex pattern to search"},
                "subpath": {"type": "string", "description": "Subdirectory to search (defaults to '.')"},
                "is_regex": {"type": "boolean", "description": "Optional. Auto-detected by default: 'a|b' or 'foo.*bar' work as regex, plain text is literal. Search is case-insensitive."},
            },
            "required": ["pattern"],
        },
    ),
    ToolDefinition(
        name="find_files",
        description=(
            "Find files by name. 'pattern' is a glob ('*.py', 'test_*auth*') or a case-insensitive substring of the path ('routes'). "
            "Skips virtualenvs, .git, node_modules, build output, lockfiles and binaries. Use this instead of list_dir in big repos."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob or path substring"},
                "subpath": {"type": "string", "description": "Subdirectory to search (defaults to '.')"},
            },
            "required": ["pattern"],
        },
    ),
    ToolDefinition(
        name="run_terminal",
        description=(
            "Execute a shell command, test runner, build tool, or linter in the workspace. "
            f"Runs in: {shell_description()}. Commands cannot read stdin (no interactive prompts)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute"},
                "timeout": {"type": "integer", "description": "Timeout in seconds (defaults to 60)"},
            },
            "required": ["command"],
        },
    ),
    ToolDefinition(
        name="git_init",
        description="Initialize a Git repository in the workspace (does nothing if one already exists). Use git_commit afterwards to make the first commit.",
        parameters={"type": "object", "properties": {}},
    ),
    ToolDefinition(
        name="git_status",
        description="Get the Git status, branch, and modified files in the repository.",
        parameters={"type": "object", "properties": {}},
    ),
    ToolDefinition(
        name="git_diff",
        description="Get the current uncommitted Git diff in the repository.",
        parameters={
            "type": "object",
            "properties": {
                "cached": {"type": "boolean", "description": "Whether to view staged changes (defaults to false)"},
            },
        },
    ),
    ToolDefinition(
        name="git_commit",
        description="Stage all changes and create a Git commit.",
        parameters={
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Commit message"},
            },
            "required": ["message"],
        },
    ),
]

# ---- reverse-engineering mode helper tools (handled by the agent loop, which owns the database session) -------------
RE_TOOL_DEFINITIONS = [
    ToolDefinition(
        name="record_finding",
        description=("Save a durable finding (protocol detail, struct layout, function purpose, constant, open question). Saved findings are "
                     "shown to you in every later step even after old messages are dropped. Reusing a key updates it."),
        parameters={
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Short unique id, e.g. 'fw_packet_header' or 'func_0x401a20_send_cmd'"},
                "content": {"type": "string", "description": "The finding, concise but complete (addresses, field offsets, values)"},
                "category": {"type": "string", "description": "protocol | structure | function | hardware | api | question | decision"},
            },
            "required": ["key", "content"],
        },
    ),
    ToolDefinition(
        name="update_plan_step",
        description="Mark a step of the approved plan as in_progress, completed, skipped or failed, with a one-line result.",
        parameters={
            "type": "object",
            "properties": {
                "step_number": {"type": "integer", "description": "Step number from the plan"},
                "status": {"type": "string", "enum": ["in_progress", "completed", "skipped", "failed"]},
                "note": {"type": "string", "description": "One-line result / reason"},
            },
            "required": ["step_number", "status"],
        },
    ),
]
# ---- documents dropped onto the chat (available whenever the session has any) -------------------------------------
DOCUMENT_TOOL_DEFINITIONS = [
    ToolDefinition(
        name="read_document",
        description=("Read a document the user dropped onto the chat (TXT / MD / PDF) - by name, from character `start`, up to `length` "
                     "characters (default 12000, max 40000). The result says whether there is more; call again with a higher start."),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Document name as shown by list_documents (optional when only one exists)"},
                "start": {"type": "integer", "description": "Character offset to start at (default 0)"},
                "length": {"type": "integer", "description": "How many characters to read"},
            },
        },
    ),
    ToolDefinition(name="list_documents", description="List the documents the user dropped onto the chat with their sizes.",
                   parameters={"type": "object", "properties": {}}),
]
DOCUMENT_TOOL_NAMES = {t.name for t in DOCUMENT_TOOL_DEFINITIONS}
RE_TOOL_NAMES = {t.name for t in RE_TOOL_DEFINITIONS} | DOCUMENT_TOOL_NAMES


def get_tool_definitions(ghidra_enabled: bool = False, re_mode: bool = False, rea_enabled: bool = False, documents: bool = False,
                         cad3d_engine: Optional[str] = None):
    """Core tools, plus Ghidra tools when enabled, plus the REA gateway tools, plus the reverse-engineering helpers in RE mode,
    plus the Blender / SolidCraft tools when `cad3d_engine` is given ("auto" | "blender" | "solidcraft": a 3D modeling session with the integration on)."""
    tools = list(TOOL_DEFINITIONS)
    if cad3d_engine is not None:
        tools += get_cad3d_tool_definitions(cad3d_engine)
    if ghidra_enabled:
        tools += GHIDRA_TOOL_DEFINITIONS
    if rea_enabled:
        tools += REA_TOOL_DEFINITIONS
    if re_mode:
        tools += RE_TOOL_DEFINITIONS
    if documents:
        tools += DOCUMENT_TOOL_DEFINITIONS
    return tools


# ---- tolerance for imprecise models --------------------------------------------------------------------------------
# Small / local models often call "edit" instead of "edit_file" or pass "path" instead of "filepath". Instead of failing
# the step (and burning one of the agent's steps on an error round-trip), map the obvious variants onto the real tools.
TOOL_NAME_ALIASES = {
    "read": "read_file", "cat": "read_file", "open_file": "read_file", "view_file": "read_file", "readfile": "read_file", "view": "read_file",
    "write": "write_file", "create_file": "write_file", "save_file": "write_file", "writefile": "write_file", "create": "write_file",
    "edit": "edit_file", "replace": "edit_file", "str_replace": "edit_file", "patch_file": "edit_file", "modify_file": "edit_file",
    "update_file": "edit_file", "editfile": "edit_file", "replace_in_file": "edit_file",
    "delete": "delete_file", "remove_file": "delete_file", "rm": "delete_file",
    "ls": "list_dir", "list_directory": "list_dir", "list_files": "list_dir", "listdir": "list_dir",
    "grep": "search_files", "search": "search_files", "search_code": "search_files", "ripgrep": "search_files",
    "find": "find_files", "glob": "find_files",
    "bash": "run_terminal", "shell": "run_terminal", "execute": "run_terminal", "run_command": "run_terminal", "run": "run_terminal",
    "terminal": "run_terminal", "exec": "run_terminal", "cmd": "run_terminal", "execute_command": "run_terminal",
}
_PATH_KEYS = ("path", "file_path", "file", "filename", "file_name", "filePath", "target_file", "target")
_ARG_ALIASES = {
    "read_file": {"filepath": _PATH_KEYS, "start_line": ("start", "line_start", "from_line", "offset"), "max_lines": ("limit", "lines", "num_lines")},
    "write_file": {"filepath": _PATH_KEYS, "content": ("contents", "text", "code", "data", "file_content", "body")},
    "edit_file": {"filepath": _PATH_KEYS,
                  "search_block": ("search", "old_string", "old_str", "old", "original", "find", "old_text", "target_block", "search_text"),
                  "replace_block": ("replace", "new_string", "new_str", "new", "replacement", "replace_text", "new_text")},
    "delete_file": {"filepath": _PATH_KEYS},
    "list_dir": {"subpath": ("path", "dir", "directory", "folder", "dir_path"), "max_depth": ("depth",)},
    "search_files": {"pattern": ("query", "regex", "text", "search", "term", "keyword"), "subpath": ("path", "dir", "directory")},
    "find_files": {"pattern": ("name", "glob", "query", "filename", "file_pattern"), "subpath": ("path", "dir", "directory")},
    "run_terminal": {"command": ("cmd", "shell_command", "script", "commands", "bash"), "timeout": ("timeout_seconds", "time_limit")},
}


def resolve_tool_name(name: str) -> str:
    n = (name or "").strip()
    if n in TOOL_NAME_ALIASES and n not in {t.name for t in TOOL_DEFINITIONS}:
        return TOOL_NAME_ALIASES[n]
    low = n.lower().replace("-", "_").replace(" ", "_")
    if low in {t.name for t in TOOL_DEFINITIONS} or low in GHIDRA_TOOL_NAMES or low in RE_TOOL_NAMES or low in REA_TOOL_NAMES or low in CAD3D_TOOL_NAMES:
        return low
    if low in TOOL_NAME_ALIASES:
        return TOOL_NAME_ALIASES[low]
    if low.startswith("functions."):      # some models prefix the namespace
        return resolve_tool_name(low.split(".", 1)[1])
    return n


def normalize_tool_arguments(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """Map common alternative argument names onto the schema's names (never overrides a correctly named argument)."""
    args = dict(args or {})
    spec = _ARG_ALIASES.get(name)
    if not spec:
        return args
    for canonical, alts in spec.items():
        if canonical in args and args[canonical] not in (None, ""):
            continue
        for alt in alts:
            if alt in args and args[alt] not in (None, ""):
                val = args.pop(alt)
                if canonical == "command" and isinstance(val, list):
                    val = " && ".join(str(v) for v in val)
                args[canonical] = val
                break
    return args


def describe_tool_call(name: str, args: Dict[str, Any]) -> str:
    """One short, human line for a tool call, e.g. 'Reading backend/api/routes.py'. Used for the compact chat progress."""
    args = args or {}
    if name in GHIDRA_TOOL_NAMES:
        return describe_ghidra_call(name, args)
    if name in REA_TOOL_NAMES:
        return describe_rea_call(name, args)
    if name in CAD3D_TOOL_NAMES:
        return describe_cad3d_call(name, args)
    if name == "record_finding":
        return f"Recording finding: {str(args.get('key', ''))[:50]}"
    if name == "read_document":
        return f"Reading document {str(args.get('name') or '')[:50]}"
    if name == "list_documents":
        return "Listing documents"
    if name == "update_plan_step":
        return f"Plan step {args.get('step_number', '?')}: {args.get('status', '')}"

    def clip(text: Any, n: int = 60) -> str:
        text = str(text or "").replace("\n", " ").strip()
        return text if len(text) <= n else text[: n - 1] + "…"

    path = clip(args.get("filepath") or args.get("subpath") or ".", 70)
    if name == "list_dir":
        return f"Listing {path}"
    if name == "read_file":
        start = args.get("start_line")
        return f"Reading {path}" + (f" (from line {start})" if start and int(start) > 1 else "")
    if name == "write_file":
        return f"Writing {path}"
    if name == "edit_file":
        return f"Editing {path}"
    if name == "delete_file":
        return f"Deleting {path}"
    if name == "search_files":
        return f"Searching for \"{clip(args.get('pattern'), 40)}\""
    if name == "find_files":
        return f"Finding files matching \"{clip(args.get('pattern'), 40)}\""
    if name == "run_terminal":
        return f"Running command:\n{str(args.get('command', ''))}"
    if name.startswith("git_"):
        return {"git_status": "Checking git status", "git_diff": "Reading git diff",
                "git_commit": "Committing changes", "git_init": "Initialising git"}.get(name, f"Running {name}")
    return f"Running {name}"


class ToolExecutor:
    def __init__(self, workspace_path: Path, ghidra: Optional[GhidraToolRunner] = None, rea: Optional[ReaToolRunner] = None,
                 cad3d: Optional[Cad3DToolRunner] = None):
        self.workspace_path = Path(workspace_path).resolve()
        self.fs = FilesystemTools(self.workspace_path)
        self.terminal = TerminalRunner(self.workspace_path)
        self.ghidra = ghidra
        self.rea = rea
        self.cad3d = cad3d
        # name -> async callable(args) for tools that need state owned by the agent loop (database, plan)
        self.local_tools: Dict[str, Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = {}

    def check_requires_approval(self, tool_name: str, args: Dict[str, Any], approval_mode: str) -> bool:
        """
        Supervised mode: requires approval for sensitive actions (terminal run, delete, git_commit).
        Autonomous mode: runs permitted operations automatically.
        Custom mode: check custom rules.
        """
        if tool_name in CAD3D_TOOL_NAMES:
            # delete_3d_project always asks; Blender scripts (arbitrary Python) ask in Supervised mode; SolidCraft commands never do
            return Cad3DToolRunner.needs_approval(tool_name, approval_mode)
        if approval_mode == "Autonomous":
            # In Autonomous mode, only destructive delete and commits require explicit approval
            return tool_name in ["delete_file", "git_commit"]
        elif approval_mode == "Supervised":
            # Supervised requires approval for terminal commands, file deletions, git commits and arbitrary Ghidra scripts
            if tool_name in REA_TOOL_NAMES:
                # rea_call: approval unless REA marks the tool read-only and every path argument stays inside the workspace
                return self.rea.needs_approval(tool_name, args) if self.rea is not None else False
            return tool_name in ["run_terminal", "delete_file", "git_commit"] or tool_name in GHIDRA_NEEDS_APPROVAL
        return False

    # Files bigger than this are not streamed to the browser for the diff view (the edit itself still happens).
    MAX_DIFF_BYTES = 1_500_000
    CHANGE_TOOLS = ("write_file", "edit_file", "delete_file")

    def _snapshot_text(self, filepath: str):
        """Current text of a workspace file: str, None if it does not exist / is a directory, False if not viewable."""
        try:
            target = self.fs._resolve(filepath)
            if not target.is_file():
                return None
            if target.stat().st_size > self.MAX_DIFF_BYTES:
                return False
            data = target.read_bytes()
            if b"\0" in data[:8192]:
                return False
            return data.decode("utf-8", errors="replace").replace("\r\n", "\n")
        except Exception:
            return False

    async def execute_tool_tracked(self, tool_name: str, args: Dict[str, Any]):
        """
        Runs a tool like execute_tool and, for write/edit/delete, also returns the file's content before and after
        so the UI can open it in a diff tab. The snapshot travels in a side channel (never in the tool result), so it
        is not stored with the result and does not eat the model's context.
        Returns (result, change) where change is None or {path, before, after, created, deleted}.
        """
        if tool_name not in self.CHANGE_TOOLS or not args.get("filepath"):
            return await self.execute_tool(tool_name, args), None
        filepath = args["filepath"]
        before = await asyncio.to_thread(self._snapshot_text, filepath)
        result = await self.execute_tool(tool_name, args)
        after = await asyncio.to_thread(self._snapshot_text, filepath)
        if before is False or after is False or (before is None and after is None):
            return result, None   # binary / huge / a directory: nothing sensible to diff
        change = {
            "path": str(result.get("path") or filepath).replace("\\", "/") if isinstance(result, dict) else filepath,
            "before": before or "",
            "after": after or "",
            "created": before is None,
            "deleted": after is None,
        }
        return result, change

    # Required arguments per tool. A model reply that was cut off (output token limit) or a weak model often leaves one out;
    # "Tool error: 'filepath'" tells nobody anything, so say exactly what is missing.
    REQUIRED_ARGS = {
        "read_file": ("filepath",), "write_file": ("filepath", "content"),
        "edit_file": ("filepath", "search_block", "replace_block"), "delete_file": ("filepath",),
        "search_files": ("pattern",), "find_files": ("pattern",), "run_terminal": ("command",), "git_commit": ("message",),
    }

    @classmethod
    def validate_args(cls, tool_name: str, args: Dict[str, Any]) -> None:
        missing = [k for k in cls.REQUIRED_ARGS.get(tool_name, ()) if k not in args or args[k] is None]
        if missing:
            raise ValueError(
                f"{tool_name} was called without: {', '.join(missing)}. Required arguments: {', '.join(cls.REQUIRED_ARGS[tool_name])}. "
                "If your reply was cut off because it was too long, send a smaller change (edit_file with a short block) "
                "instead of one huge call."
            )

    async def execute_tool(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """File/search/git work is blocking (subprocess, disk walks): run it in a worker thread so a slow search on a
        big repo can never freeze the server, the event stream or the UI."""
        self.validate_args(tool_name, args)
        if tool_name == "run_terminal":
            return await self.terminal.run_command(command=args["command"], timeout=args.get("timeout", 60))
        if tool_name in GHIDRA_TOOL_NAMES:
            if self.ghidra is None:
                raise ValueError("The Ghidra integration is not enabled. Enable it in Settings -> Ghidra (needs a Ghidra install and a JDK).")
            return await self.ghidra.run(tool_name, args)
        if tool_name in REA_TOOL_NAMES:
            if self.rea is None:
                raise ValueError("The REA integration is not enabled. Enable it in Settings -> REA (needs Node.js 22+).")
            return await self.rea.run(tool_name, args)
        if tool_name in CAD3D_TOOL_NAMES:
            if self.cad3d is None:
                raise ValueError("The 3D modeling integration is not enabled. Enable it in Settings -> 3D Modeling and use a session in 3D Modeling mode.")
            return await self.cad3d.run(tool_name, args)
        if tool_name in self.local_tools:
            return await self.local_tools[tool_name](args)
        return await asyncio.to_thread(self._execute_blocking, tool_name, args)

    def _execute_blocking(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "list_dir":
            return self.fs.list_dir(subpath=args.get("subpath", "."), max_depth=args.get("max_depth", 3))
        elif tool_name == "read_file":
            def _int(value, default):
                try:
                    return int(value) if value not in (None, "") else default
                except (TypeError, ValueError):
                    return default
            return self.fs.read_file(
                filepath=args["filepath"],
                max_lines=_int(args.get("max_lines"), 400),
                start_line=_int(args.get("start_line"), 1),
            )
        elif tool_name == "find_files":
            return self.fs.find_files(pattern=args["pattern"], subpath=args.get("subpath", "."))
        elif tool_name == "write_file":
            return self.fs.write_file(filepath=args["filepath"], content=args["content"])
        elif tool_name == "edit_file":
            return self.fs.edit_file_diff(
                filepath=args["filepath"],
                search_block=args["search_block"],
                replace_block=args["replace_block"],
            )
        elif tool_name == "delete_file":
            return self.fs.delete_file(filepath=args["filepath"])
        elif tool_name == "search_files":
            return self.fs.search_files(
                pattern=args["pattern"],
                subpath=args.get("subpath", "."),
                is_regex=args.get("is_regex"),
            )
        elif tool_name == "git_init":
            return GitManager.init_repo(self.workspace_path)
        elif tool_name == "git_status":
            return GitManager.get_status(self.workspace_path)
        elif tool_name == "git_diff":
            return {"diff": GitManager.get_diff(self.workspace_path, cached=args.get("cached", False))}
        elif tool_name == "git_commit":
            return GitManager.commit(self.workspace_path, message=args["message"])
        else:
            valid = ", ".join(sorted(t.name for t in TOOL_DEFINITIONS))
            raise ValueError(f"Unknown tool name: {tool_name}. Available tools: {valid}. Call one of them with its exact name.")
