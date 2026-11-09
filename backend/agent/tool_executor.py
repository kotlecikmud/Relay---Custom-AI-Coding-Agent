from pathlib import Path
from typing import Dict, Any, List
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
        description="Read file content from workspace.",
        parameters={
            "type": "object",
            "properties": {
                "filepath": {"type": "string", "description": "Relative file path to read"},
                "max_lines": {"type": "integer", "description": "Maximum lines to read (defaults to 1000)"},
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
        description="Targeted patch / search-and-replace modification of a file.",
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
                "is_regex": {"type": "boolean", "description": "Whether pattern is regex (defaults to false)"},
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

    async def execute_tool(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "list_dir":
            return self.fs.list_dir(subpath=args.get("subpath", "."), max_depth=args.get("max_depth", 3))
        elif tool_name == "read_file":
            return self.fs.read_file(filepath=args["filepath"], max_lines=args.get("max_lines", 1000))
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
                is_regex=args.get("is_regex", False),
            )
        elif tool_name == "run_terminal":
            return await self.terminal.run_command(command=args["command"], timeout=args.get("timeout", 60))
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
