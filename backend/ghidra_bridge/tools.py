"""
Agent-facing Ghidra tools: schemas (what the model sees) and the runner that maps a tool call onto a worker command.

Design notes
  * 23 tools instead of one-per-API-method: each covers a family (listing, decompiling, patching the database ...) and
    `ghidra_run_script` gives access to the *entire* Ghidra API for anything not covered, so nothing is out of reach.
  * Schemas are deliberately terse: local models run with small context windows and every schema costs tokens.
  * File paths are resolved inside the project workspace only (same jail as read_file / write_file).
  * Tools are only offered to the model when Ghidra is enabled for the install (see `ghidra_tools_for`).
"""
from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from backend.providers.base import ToolDefinition
from backend.security.manager import security_manager
from backend.ghidra_bridge.manager import (
    GhidraConfig, GhidraError, GhidraBridge, ghidra_manager, diagnose,
)

# Extensions treated as "a binary worth importing" when a directory is given to ghidra_import.
BINARY_EXTENSIONS = {
    ".exe", ".dll", ".sys", ".ocx", ".drv", ".scr", ".cpl", ".efi", ".so", ".dylib", ".o", ".a", ".lib", ".ko",
    ".bin", ".elf", ".axf", ".out", ".class", ".dex", ".apk", ".vxd", ".386", ".com",
}
MAX_IMPORT_FILES = 60


def _p(type_: str, desc: str, **extra) -> Dict[str, Any]:
    d = {"type": type_, "description": desc}
    d.update(extra)
    return d


PROGRAM = _p("string", "Program name (default: the current one)")


def _tool(name: str, desc: str, props: Optional[Dict[str, Any]] = None, required: Optional[List[str]] = None,
          program: bool = True) -> ToolDefinition:
    properties = dict(props or {})
    if program:
        properties["program"] = PROGRAM
    schema: Dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return ToolDefinition(name=name, description=desc, parameters=schema)


PAGING = {"limit": _p("integer", "Max rows (default 100)"), "offset": _p("integer", "Skip rows (paging)")}

GHIDRA_TOOL_DEFINITIONS: List[ToolDefinition] = [
    _tool("ghidra_status", "Check the Ghidra integration (install, JDK, bridge) and list imported programs.", program=False),
    _tool("ghidra_import",
          "Import binaries (exe/dll/sys/so/...) from the workspace into Ghidra and auto-analyze them. 'paths' may be files, "
          "directories (all binaries inside) or globs. Slow for big files; do this first.",
          {"paths": _p("array", "Workspace-relative files, folders or globs", items={"type": "string"}),
           "analyze": _p("boolean", "Run auto-analysis (default true)"),
           "language": _p("string", "Force a Ghidra language id, e.g. 'x86:LE:32:default' (only for raw/unknown files)"),
           "compiler": _p("string", "Compiler spec id, e.g. 'windows' (with language)"),
           "name": _p("string", "Name inside the Ghidra project (single file only)"),
           "overwrite": _p("boolean", "Re-import if already imported"),
           "analysis_timeout": _p("integer", "Seconds before analysis stops (default 3600)")},
          ["paths"], program=False),
    _tool("ghidra_programs", "Manage programs in the Ghidra project: list | open | close | save | analyze. open selects the current program.",
          {"action": _p("string", "list, open, close, save or analyze", enum=["list", "open", "close", "save", "analyze"]),
           "name": _p("string", "Program name for open/close")}, ["action"], program=True),
    _tool("ghidra_program_info", "Format, architecture, image base, entry points, external libraries and counts of a program."),
    _tool("ghidra_functions", "List functions (name, address, size, signature). Use filter (regex) / sort=size to find the interesting ones.",
          {"filter": _p("string", "Regex on the function name"), "sort": _p("string", "address (default), size or name"),
           "only_named": _p("boolean", "Hide auto-named FUN_/SUB_ functions"),
           "include_external": _p("boolean", "Include imported (external) functions"), **PAGING}),
    _tool("ghidra_function", "Details of one function: signature, parameters, locals, callers, callees.",
          {"target": _p("string", "Function name or address")}, ["target"]),
    _tool("ghidra_decompile", "Decompile a function to C pseudocode.",
          {"target": _p("string", "Function name or address"), "timeout": _p("integer", "Seconds (default 60)"),
           "line_numbers": _p("boolean", "Prefix line numbers")}, ["target"]),
    _tool("ghidra_disassemble", "Disassemble a function or address range (address, bytes, instruction).",
          {"target": _p("string", "Function name or address"), "count": _p("integer", "Max instructions (default 60)"),
           "force": _p("boolean", "Disassemble even if no code is defined there"),
           "past_function": _p("boolean", "Do not stop at the end of the function")}, ["target"]),
    _tool("ghidra_strings", "Defined strings with the functions that reference them. Great for finding protocol/driver/device names.",
          {"filter": _p("string", "Regex on the string"), "min_length": _p("integer", "Default 4"), **PAGING}),
    _tool("ghidra_symbols", "Search symbols (functions, labels, data, namespaces).",
          {"filter": _p("string", "Regex on the name"), "kind": _p("string", "function, label, ... (substring of the type)"),
           "include_default": _p("boolean", "Include auto-generated DAT_/LAB_ names"), **PAGING}),
    _tool("ghidra_externals", "Imported functions per library (with call sites) or exported entry points.",
          {"kind": _p("string", "imports (default) or exports", enum=["imports", "exports"]),
           "filter": _p("string", "Regex on 'library!name'"), **PAGING}),
    _tool("ghidra_memory", "Memory map (blocks with permissions) or a hex dump of memory.",
          {"action": _p("string", "blocks (default) or read", enum=["blocks", "read"]),
           "address": _p("string", "Address or function name (read)"), "length": _p("integer", "Bytes (default 64, max 4096)")}),
    _tool("ghidra_xrefs", "Cross-references to and/or from an address or function (who calls it / what it touches).",
          {"target": _p("string", "Function name or address"), "direction": _p("string", "to (default), from or both"),
           "limit": _p("integer", "Max rows per direction (default 100)")}, ["target"]),
    _tool("ghidra_callgraph", "Call graph around a function: callees (what it calls) or callers, up to a depth.",
          {"target": _p("string", "Function name or address"), "direction": _p("string", "callees (default) or callers"),
           "depth": _p("integer", "1-6 (default 2)"), "limit": _p("integer", "Max edges (default 150)")}, ["target"]),
    _tool("ghidra_search_bytes", "Search memory for a byte pattern with ?? wildcards, e.g. '68 ?? ?? 00 00 ff 15'.",
          {"pattern": _p("string", "Hex bytes separated by spaces"), "start": _p("string", "Start address"),
           "limit": _p("integer", "Max matches (default 50)")}, ["pattern"]),
    _tool("ghidra_datatypes", "Data types: list | get (struct fields) | define (parse C declarations into the program).",
          {"action": _p("string", "list, get or define", enum=["list", "get", "define"]), "filter": _p("string", "Regex (list)"),
           "name": _p("string", "Type name (get)"), "source": _p("string", "C struct/enum/typedef declarations (define)"), **PAGING},
          ["action"]),
    _tool("ghidra_rename", "Rename a function, a label/global at an address, or a local variable (as named in the decompiled code).",
          {"kind": _p("string", "function (default), label or variable", enum=["function", "label", "variable"]),
           "target": _p("string", "Function name/address, or address for label"),
           "new_name": _p("string", "New name"), "old_name": _p("string", "Current variable name (kind=variable)")},
          ["target", "new_name"]),
    _tool("ghidra_comment", "Add a comment at an address or function (plate = header above a function).",
          {"address": _p("string", "Address or function name"), "text": _p("string", "Comment text"),
           "type": _p("string", "plate, pre, eol (default), post or repeatable")}, ["address", "text"]),
    _tool("ghidra_set_signature", "Set a function's prototype from C, e.g. 'int fw_send(HANDLE h, void *buf, DWORD len)'; improves decompilation.",
          {"target": _p("string", "Function name or address"), "signature": _p("string", "C prototype")}, ["target", "signature"]),
    _tool("ghidra_set_type", "Apply a data type (e.g. 'int', 'char[16]', a struct name) to the data at an address; optionally name it.",
          {"address": _p("string", "Address"), "type": _p("string", "Data type"), "name": _p("string", "Optional label")},
          ["address", "type"]),
    _tool("ghidra_create_function", "Create a function at an address where Ghidra did not find one.",
          {"address": _p("string", "Entry address"), "name": _p("string", "Optional name")}, ["address"]),
    _tool("ghidra_export",
          "Decompile all (or filtered) functions of a program into workspace files (INDEX.md, ALL.c, one .c per function) so "
          "you can search_files / read_file them. Default folder: analysis/ghidra/<program>/decompiled.",
          {"out_dir": _p("string", "Workspace-relative output folder"), "filter": _p("string", "Regex on function name"),
           "max_functions": _p("integer", "Default 500"), "include_thunks": _p("boolean", "Include thunk functions")}),
    _tool("ghidra_run_script",
          "Run Python (PyGhidra) with full access to the Ghidra API. Pre-defined: currentProgram, flat (FlatProgramAPI), monitor, "
          "println(), toAddr(), decompile(func). Set `result` to return a value. Runs in one transaction (rolled back on error).",
          {"code": _p("string", "Python source"), "script_path": _p("string", "Workspace-relative .py file (alternative to code)"),
           "script_args": _p("object", "Dict available to the script as `args`"),
           "timeout": _p("integer", "Seconds (default 300)")}),
]

GHIDRA_TOOL_NAMES = {t.name for t in GHIDRA_TOOL_DEFINITIONS}
# Calls that execute arbitrary code: Supervised mode asks the user first (like run_terminal).
GHIDRA_NEEDS_APPROVAL = {"ghidra_run_script"}

# tool name -> (worker command, call timeout seconds)
_ROUTES: Dict[str, tuple] = {
    "ghidra_programs": ("programs", 3700),
    "ghidra_program_info": ("program_info", 120),
    "ghidra_functions": ("list_functions", 180),
    "ghidra_function": ("get_function", 120),
    "ghidra_decompile": ("decompile", 300),
    "ghidra_disassemble": ("disassemble", 120),
    "ghidra_strings": ("list_strings", 300),
    "ghidra_symbols": ("list_symbols", 180),
    "ghidra_externals": ("list_externals", 180),
    "ghidra_memory": ("memory", 120),
    "ghidra_xrefs": ("xrefs", 180),
    "ghidra_callgraph": ("call_graph", 180),
    "ghidra_search_bytes": ("search_bytes", 600),
    "ghidra_datatypes": ("datatypes", 180),
    "ghidra_rename": ("rename", 180),
    "ghidra_comment": ("set_comment", 120),
    "ghidra_set_signature": ("set_signature", 180),
    "ghidra_set_type": ("set_type", 120),
    "ghidra_create_function": ("create_function", 180),
    "ghidra_export": ("export_decompiled", 3600),
    "ghidra_run_script": ("run_script", 300),
}


def ghidra_tools_for(cfg: Optional[GhidraConfig]) -> List[ToolDefinition]:
    """The tools to offer the model: none unless Ghidra is switched on (saves context for everyone else)."""
    return list(GHIDRA_TOOL_DEFINITIONS) if cfg is not None and cfg.enabled else []


def describe_ghidra_call(name: str, args: Dict[str, Any]) -> str:
    a = args or {}
    t = str(a.get("target") or a.get("address") or a.get("name") or "")[:60]
    verbs = {
        "ghidra_import": f"Importing into Ghidra: {', '.join(map(str, a.get('paths') or []))[:80] or 'binaries'}",
        "ghidra_decompile": f"Ghidra: decompiling {t}", "ghidra_function": f"Ghidra: inspecting {t}",
        "ghidra_functions": "Ghidra: listing functions", "ghidra_strings": f"Ghidra: strings {str(a.get('filter') or '')[:40]}",
        "ghidra_xrefs": f"Ghidra: xrefs for {t}", "ghidra_callgraph": f"Ghidra: call graph of {t}",
        "ghidra_rename": f"Ghidra: renaming {t} -> {a.get('new_name', '')}", "ghidra_comment": f"Ghidra: commenting {t}",
        "ghidra_export": "Ghidra: exporting decompiled code", "ghidra_run_script": "Ghidra: running a script",
        "ghidra_externals": f"Ghidra: {a.get('kind') or 'imports'}", "ghidra_disassemble": f"Ghidra: disassembling {t}",
    }
    return verbs.get(name, f"Ghidra: {name.replace('ghidra_', '').replace('_', ' ')} {t}".strip())


class GhidraToolRunner:
    """Executes ghidra_* tool calls for one project/workspace."""

    def __init__(self, project_id: str, workspace_path: Path, cfg: GhidraConfig,
                 bridge_factory: Optional[Callable[[], GhidraBridge]] = None):
        self.project_id = project_id
        self.workspace = Path(workspace_path).resolve()
        self.cfg = cfg
        self._bridge_factory = bridge_factory

    @property
    def bridge(self) -> GhidraBridge:
        if self._bridge_factory:
            return self._bridge_factory()
        return ghidra_manager.bridge(self.project_id, self.cfg)

    def _resolve(self, p: str) -> Path:
        return security_manager.validate_workspace_path(self.workspace, p)

    def _rel(self, p: Path) -> str:
        try:
            return str(p.relative_to(self.workspace)).replace("\\", "/")
        except ValueError:
            return str(p)

    # ---- helpers
    def _expand_import_paths(self, paths: Any) -> List[Path]:
        if isinstance(paths, str):
            paths = [paths]
        if not paths:
            raise GhidraError("paths is required: a file, a folder or a glob inside the workspace, e.g. ['bin/scanner.dll'].")
        found: List[Path] = []
        for raw in paths:
            raw = str(raw).strip()
            if not raw:
                continue
            if any(ch in raw for ch in "*?["):
                base = self.workspace
                for p in sorted(base.glob(raw.replace("\\", "/"))):
                    resolved = self._resolve(str(p))
                    if resolved.is_file():
                        found.append(resolved)
                continue
            target = self._resolve(raw)
            if target.is_dir():
                for root, _dirs, files in os.walk(target):
                    for f in sorted(files):
                        fp = Path(root) / f
                        if fp.suffix.lower() in BINARY_EXTENSIONS:
                            found.append(fp)
            elif target.is_file():
                found.append(target)
            else:
                raise GhidraError(f"Not found in the workspace: {raw}")
        uniq: List[Path] = []
        for f in found:
            if f not in uniq:
                uniq.append(f)
        if not uniq:
            raise GhidraError("No binary files matched. Look for .exe/.dll/.sys/.so/.bin files; list_dir/find_files hide binaries, "
                              "so pass the folder (e.g. 'bin') or a glob (e.g. 'drivers/*.sys') directly.")
        if len(uniq) > MAX_IMPORT_FILES:
            raise GhidraError(f"{len(uniq)} files matched; import at most {MAX_IMPORT_FILES} at once (narrow the paths).")
        return uniq

    # ---- entry point
    async def run(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        args = dict(args or {})
        if name == "ghidra_status":
            return await self._status()
        if not self.cfg.enabled:
            raise GhidraError("The Ghidra integration is switched off. Enable it in Settings -> Ghidra.")
        if name == "ghidra_import":
            return await self._import(args)
        route = _ROUTES.get(name)
        if route is None:
            raise GhidraError(f"Unknown Ghidra tool '{name}'.")
        cmd, timeout = route
        if name == "ghidra_export":
            prog = args.get("program") or ""
            out = args.get("out_dir") or f"analysis/ghidra/{(prog or 'program').replace('/', '_')}/decompiled"
            args["out_dir"] = str(self._resolve(out))
        if name == "ghidra_run_script":
            if args.get("script_path"):
                args["script_path"] = str(self._resolve(args["script_path"]))
            timeout = int(args.get("timeout") or timeout)
        if name == "ghidra_rename":
            args.setdefault("kind", "function")
        result = await self.bridge.call(cmd, args, timeout=timeout)
        if name == "ghidra_export" and isinstance(result, dict):
            result["out_dir"] = self._rel(Path(result.get("out_dir", args["out_dir"])))
        return result

    async def _status(self) -> Dict[str, Any]:
        import asyncio
        diag = await asyncio.to_thread(diagnose, self.cfg)
        out: Dict[str, Any] = {
            "enabled": self.cfg.enabled, "ready": diag["ready"], "ghidra_version": diag.get("ghidra_version"),
            "problems": [f"{c['label']}: {c['detail']}" for c in diag["checks"] if not c["ok"]],
            "bridge_running": self.bridge.running,
        }
        if self.cfg.enabled and diag["ready"]:
            try:
                out["worker"] = await self.bridge.call("status", {}, timeout=300)
            except GhidraError as exc:
                out["worker_error"] = str(exc)
        return out

    async def _import(self, args: Dict[str, Any]) -> Dict[str, Any]:
        files = self._expand_import_paths(args.get("paths") or args.get("path"))
        if args.get("name") and len(files) > 1:
            raise GhidraError("'name' can only be used when importing a single file.")
        results, errors = [], []
        for f in files:
            call_args = {"path": str(f), "analyze": args.get("analyze", True), "language": args.get("language"),
                         "compiler": args.get("compiler"), "name": args.get("name"), "overwrite": bool(args.get("overwrite")),
                         "analysis_timeout": args.get("analysis_timeout") or 3600}
            try:
                res = await self.bridge.call("import_binary", call_args, timeout=int(call_args["analysis_timeout"]) + 600)
                keep = {k: res.get(k) for k in ("name", "imported", "format", "language", "compiler", "image_base", "functions",
                                                "symbols", "analysis", "note") if k in res}
                keep["file"] = self._rel(f)
                results.append(keep)
            except GhidraError as exc:
                errors.append({"file": self._rel(f), "error": str(exc)})
        out: Dict[str, Any] = {"imported": results}
        if errors:
            out["errors"] = errors
        if results:
            out["current_program"] = results[-1].get("name")
            out["hint"] = ("Next: ghidra_program_info, ghidra_externals (imports), ghidra_strings, ghidra_functions sort=size. "
                           "Use the 'program' parameter to pick a program when several are imported.")
        elif errors:
            raise GhidraError("; ".join(f"{e['file']}: {e['error']}" for e in errors))
        return out
