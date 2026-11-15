import asyncio
from pathlib import Path
from typing import Dict, Any
from backend.providers.base import ToolDefinition
from backend.tools.filesystem import FilesystemTools
from backend.tools.terminal import TerminalRunner, shell_description
from backend.vcs.manager import GitManager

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

def describe_tool_call(name: str, args: Dict[str, Any]) -> str:
    """One short, human line for a tool call, e.g. 'Reading backend/api/routes.py'. Used for the compact chat progress."""
    args = args or {}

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
    def __init__(self, workspace_path: Path):
        self.workspace_path = Path(workspace_path).resolve()
        self.fs = FilesystemTools(self.workspace_path)
        self.terminal = TerminalRunner(self.workspace_path)

    def check_requires_approval(self, tool_name: str, args: Dict[str, Any], approval_mode: str) -> bool:
        """
        Supervised mode: requires approval for sensitive actions (terminal run, delete, git_commit).
        Autonomous mode: runs permitted operations automatically.
        Custom mode: check custom rules.
        """
        if approval_mode == "Autonomous":
            # In Autonomous mode, only destructive delete and commits require explicit approval
            return tool_name in ["delete_file", "git_commit"]
        elif approval_mode == "Supervised":
            # Supervised requires approval for terminal commands, file deletions, git commits
            return tool_name in ["run_terminal", "delete_file", "git_commit"]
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

    async def execute_tool(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """File/search/git work is blocking (subprocess, disk walks): run it in a worker thread so a slow search on a
        big repo can never freeze the server, the event stream or the UI."""
        if tool_name == "run_terminal":
            return await self.terminal.run_command(command=args["command"], timeout=args.get("timeout", 60))
        return await asyncio.to_thread(self._execute_blocking, tool_name, args)

    def _execute_blocking(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "list_dir":
            return self.fs.list_dir(subpath=args.get("subpath", "."), max_depth=args.get("max_depth", 3))
        elif tool_name == "read_file":
            return self.fs.read_file(
                filepath=args["filepath"],
                max_lines=args.get("max_lines") or 400,
                start_line=args.get("start_line") or 1,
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
            raise ValueError(f"Unknown tool name: {tool_name}")
