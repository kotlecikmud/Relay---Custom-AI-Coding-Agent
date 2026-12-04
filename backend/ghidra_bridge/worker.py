"""
Ghidra bridge worker.

Runs in its OWN process (never inside the web server): it starts a JVM through PyGhidra, keeps the Ghidra project and
the opened programs alive between requests, and answers newline-delimited JSON commands on stdin:

    -> {"id": 1, "cmd": "decompile", "args": {"target": "main"}}
    <- {"id": 1, "ok": true, "result": {...}}          or   {"id": 1, "ok": false, "error": "...", "trace": "..."}

Why a separate process: the JVM cannot be restarted inside a Python process, a crash/hang must not take the server
down, and a stuck analysis can simply be killed. Keeping the process alive is what makes each call fast (no JVM start,
no re-analysis).

stdout is reserved for the protocol: the real fd 1 is duplicated for it and fd 1 is then pointed at stderr, so
anything Ghidra / Java prints can never corrupt a response.

Needs: JDK 21+, a Ghidra install (GHIDRA_INSTALL_DIR / --install-dir) and `pip install pyghidra`.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import pathlib
import re
import sys
import time
import traceback

# ---------------------------------------------------------------------------------- protocol channel
_PROTO = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8", newline="\n")
os.dup2(2, 1)
sys.stdout = sys.stderr


def _send(obj) -> None:
    _PROTO.write(json.dumps(obj, default=str, ensure_ascii=False) + "\n")
    _PROTO.flush()


def log(msg: str) -> None:
    sys.stderr.write(f"[ghidra-worker] {msg}\n")
    sys.stderr.flush()


MAX_OUTPUT_CHARS = 200_000
COMMANDS = {}
MUTATING = set()


def command(name=None, mutating=False):
    def deco(fn):
        n = name or fn.__name__
        COMMANDS[n] = fn
        if mutating:
            MUTATING.add(n)
        return fn
    return deco


class WorkerError(Exception):
    """An error whose message is meant for the model (bad address, unknown function, ...)."""


# ---------------------------------------------------------------------------------- state
class State:
    install_dir = None
    project_dir = None
    project_name = "relay"
    project = None            # ghidra.base.project.GhidraProject
    programs = {}             # name -> Program (opened)
    order = []                # LRU order of opened program names
    current = None            # name of the current program
    decomps = {}              # name -> DecompInterface
    max_open = 4
    meta_path = None
    meta = {"programs": {}}   # name -> {"source": path}


S = State()


def _load_meta():
    S.meta_path = pathlib.Path(S.project_dir) / "relay_programs.json"
    try:
        S.meta = json.loads(S.meta_path.read_text(encoding="utf-8"))
    except Exception:
        S.meta = {"programs": {}}


def _set_current(name):
    """The current program survives a worker restart (timeouts and cancelled tasks restart the worker on purpose)."""
    S.current = name
    if S.meta.get("current") != name:
        S.meta["current"] = name
        _save_meta()


def _save_meta():
    try:
        S.meta_path.write_text(json.dumps(S.meta, indent=2), encoding="utf-8")
    except Exception:
        log("could not write project metadata")


def start_ghidra(install_dir, project_dir, max_heap_mb):
    import pyghidra

    S.install_dir = pathlib.Path(install_dir)
    S.project_dir = pathlib.Path(project_dir)
    S.project_dir.mkdir(parents=True, exist_ok=True)
    launcher = pyghidra.HeadlessPyGhidraLauncher(install_dir=S.install_dir)
    if max_heap_mb:
        launcher.add_vmargs(f"-Xmx{int(max_heap_mb)}m")
    launcher.start()

    from ghidra.base.project import GhidraProject
    from ghidra.framework.model import ProjectLocator

    # We own this project directory (one worker per project): a lock left behind by a crash is stale.
    for stale in (S.project_dir / f"{S.project_name}.lock", S.project_dir / f"{S.project_name}.lock~"):
        with contextlib.suppress(Exception):
            stale.unlink()
    loc = str(S.project_dir)
    if ProjectLocator(loc, S.project_name).exists():
        S.project = GhidraProject.openProject(loc, S.project_name, True)
    else:
        S.project = GhidraProject.createProject(loc, S.project_name, False)
    _load_meta()
    cur = S.meta.get("current")
    if cur and S.project.getRootFolder().getFile(cur):
        S.current = cur        # opened lazily on first use


# ---------------------------------------------------------------------------------- helpers
def _clip(text, n=MAX_OUTPUT_CHARS):
    text = "" if text is None else str(text)
    return text if len(text) <= n else text[:n] + f"\n... [{len(text) - n} more characters cut]"


def _a(addr):
    return "" if addr is None else str(addr)


def _page(items, args, default_limit=100, max_limit=1000):
    limit = int(args.get("limit") or default_limit)
    limit = max(1, min(limit, max_limit))
    offset = max(0, int(args.get("offset") or 0))
    window = items[offset:offset + limit]
    out = {"total": len(items), "offset": offset, "count": len(window), "items": window}
    if offset + limit < len(items):
        out["next_offset"] = offset + limit
    return out


def _match(text, flt):
    if not flt:
        return True
    flt = str(flt)
    try:
        return re.search(flt, text, re.IGNORECASE) is not None
    except re.error:
        return flt.lower() in text.lower()


def _prog(args=None):
    """The program a command works on: args['program'] if given, else the current one."""
    name = (args or {}).get("program") or S.current
    if not name:
        raise WorkerError("No program is open. Use ghidra_import to import a binary (or ghidra_programs action=open).")
    return _open(name)


def _touch(name):
    if name in S.order:
        S.order.remove(name)
    S.order.append(name)


def _open(name):
    if name in S.programs:
        _touch(name)
        return S.programs[name]
    root = S.project.getRootFolder()
    if not root.getFile(name):
        known = [f.getName() for f in root.getFiles()]
        raise WorkerError(f"No program named '{name}' in the Ghidra project. Programs: {known or 'none yet'}")
    while len(S.programs) >= S.max_open:
        _close(S.order[0])
    prog = S.project.openProgram("/", name, False)
    S.programs[name] = prog
    _touch(name)
    if S.current is None:
        _set_current(name)
    return prog


def _close(name):
    prog = S.programs.pop(name, None)
    if name in S.order:
        S.order.remove(name)
    di = S.decomps.pop(name, None)
    if di is not None:
        with contextlib.suppress(Exception):
            di.dispose()
    if prog is not None:
        with contextlib.suppress(Exception):
            S.project.save(prog)
        with contextlib.suppress(Exception):
            S.project.close(prog)
    if S.current == name:
        S.current = S.order[-1] if S.order else None   # (not persisted: closing is not forgetting)


def _name_of(prog):
    return str(prog.getName())


def _decomp(prog):
    name = _name_of(prog)
    di = S.decomps.get(name)
    if di is None:
        from ghidra.app.decompiler import DecompInterface
        di = DecompInterface()
        if not di.openProgram(prog):
            raise WorkerError("The decompiler could not be opened for this program: " + str(di.getLastMessage()))
        S.decomps[name] = di
    return di


def _monitor():
    from ghidra.util.task import TaskMonitor
    return TaskMonitor.DUMMY


@contextlib.contextmanager
def _tx(prog, desc):
    tx = prog.startTransaction(desc)
    ok = False
    try:
        yield
        ok = True
    finally:
        prog.endTransaction(tx, ok)


def _autosave(prog):
    with contextlib.suppress(Exception):
        S.project.save(prog)


def _addr(prog, text):
    """'0x401000', '00401000', 'ram:00401000', 'seg:off' -> Address (or None)."""
    if text is None:
        return None
    t = str(text).strip()
    if not t:
        return None
    af = prog.getAddressFactory()
    candidates = [t]
    if re.fullmatch(r"(?:0x)?[0-9a-fA-F]+", t):
        candidates = [t[2:] if t.lower().startswith("0x") else t, t]
    for cand in candidates:
        try:
            a = af.getAddress(cand)
            if a is not None:
                return a
        except Exception:
            continue
    return None


def _addr_or_func(prog, text):
    """An address, or the entry point of a function given by name."""
    a = _addr(prog, text)
    if a is not None:
        return a
    f = _resolve_function(prog, text, required=False)
    return f.getEntryPoint() if f is not None else None


def _functions(prog, include_external=False):
    fm = prog.getFunctionManager()
    it = fm.getFunctions(True)
    out = []
    for f in it:
        if not include_external and f.isExternal():
            continue
        out.append(f)
    return out


def _resolve_function(prog, target, required=True):
    """A function from a name, an address (inside the function) or 'FUN_00401000'."""
    fm = prog.getFunctionManager()
    t = str(target or "").strip()
    if not t:
        raise WorkerError("A function name or address is required.")
    a = _addr(prog, t)
    if a is not None:
        f = fm.getFunctionAt(a) or fm.getFunctionContaining(a)
        if f is not None:
            return f
    low = t.lower()
    exact, loose = [], []
    for f in fm.getFunctions(True):
        n = str(f.getName())
        if n == t:
            return f
        if n.lower() == low:
            exact.append(f)
        elif low in n.lower():
            loose.append(f)
    if exact:
        return exact[0]
    if len(loose) == 1:
        return loose[0]
    if required:
        hint = ""
        if loose:
            hint = " Similar: " + ", ".join(str(f.getName()) for f in loose[:8])
        raise WorkerError(f"No function matches '{target}'.{hint}")
    return None


def _func_brief(f):
    body = f.getBody()
    return {
        "name": str(f.getName()),
        "address": _a(f.getEntryPoint()),
        "size": int(body.getNumAddresses()),
        "signature": str(f.getSignature().getPrototypeString(True)),
        "external": bool(f.isExternal()),
        "thunk": bool(f.isThunk()),
    }


# ---------------------------------------------------------------------------------- commands: lifecycle
@command()
def ping(args):
    return {"pong": True, "time": time.time()}


@command()
def status(args):
    import ghidra.framework as gf
    ver = None
    with contextlib.suppress(Exception):
        ver = str(gf.Application.getApplicationVersion())
    return {
        "ghidra_version": ver,
        "install_dir": str(S.install_dir),
        "project_dir": str(S.project_dir),
        "current_program": S.current,
        "open_programs": list(S.order),
        "programs_in_project": sorted(f.getName() for f in S.project.getRootFolder().getFiles()),
    }


def _analyze(prog, timeout):
    import pyghidra
    t0 = time.time()
    try:
        from ghidra.util.task import TimeoutTaskMonitor
        from java.util.concurrent import TimeUnit
        mon = TimeoutTaskMonitor.timeoutIn(int(timeout), TimeUnit.SECONDS)
    except Exception:
        mon = _monitor()
    if hasattr(pyghidra, "analyze"):
        report = pyghidra.analyze(prog, mon)
    else:  # older PyGhidra
        from ghidra.app.plugin.core.analysis import AutoAnalysisManager
        mgr = AutoAnalysisManager.getAnalysisManager(prog)
        tx = prog.startTransaction("analysis")
        try:
            mgr.initializeOptions()
            mgr.reAnalyzeAll(None)
            mgr.startAnalysis(mon)
        finally:
            prog.endTransaction(tx, True)
        report = ""
    elapsed = time.time() - t0
    # NB: pyghidra.analyze() cancels its own monitor when it finishes, so isCancelled() cannot tell a timeout apart.
    timed_out = elapsed >= float(timeout) - 1.0
    _autosave(prog)
    out = {"seconds": round(elapsed, 1), "timed_out": timed_out, "report": _clip(report, 1500)}
    if timed_out:
        out["note"] = "Analysis hit the time limit and is incomplete; run ghidra_programs action=analyze to continue it."
    return out


def _summary(prog):
    fm = prog.getFunctionManager()
    mem = prog.getMemory()
    return {
        "program": _name_of(prog),
        "format": str(prog.getExecutableFormat()),
        "language": str(prog.getLanguageID()),
        "compiler": str(prog.getCompilerSpec().getCompilerSpecID()),
        "image_base": _a(prog.getImageBase()),
        "min_address": _a(prog.getMinAddress()),
        "max_address": _a(prog.getMaxAddress()),
        "functions": int(fm.getFunctionCount()),
        "symbols": int(prog.getSymbolTable().getNumSymbols()),
        "memory_blocks": int(len(list(mem.getBlocks()))),
        "executable_path": str(prog.getExecutablePath()),
        "md5": str(prog.getExecutableMD5()),
    }


@command("import_binary", mutating=True)
def import_binary(args):
    from java.io import File
    path = args.get("path")
    if not path or not os.path.isfile(path):
        raise WorkerError(f"File not found: {path}")
    name = args.get("name") or os.path.basename(path)
    root = S.project.getRootFolder()
    existing = root.getFile(name)
    src = S.meta["programs"].get(name, {}).get("source")
    if existing and not args.get("overwrite"):
        if src and os.path.normcase(os.path.abspath(src)) != os.path.normcase(os.path.abspath(path)) and not args.get("name"):
            base, n = name, 2     # same file name from a different folder: keep both
            while root.getFile(f"{base}~{n}"):
                n += 1
            name = f"{base}~{n}"
            existing = None
    if existing and args.get("overwrite"):
        _close(name)
        with contextlib.suppress(Exception):
            existing.delete()
        existing = None
    freshly = False
    if existing is None:
        language, compiler = args.get("language"), args.get("compiler")
        if language:
            from pyghidra.core import _get_language, _get_compiler_spec  # type: ignore
            lang = _get_language(language)
            comp = _get_compiler_spec(lang, compiler)
            prog = S.project.importProgram(File(path), lang, comp)
        else:
            prog = S.project.importProgram(File(path))
        if prog is None:
            raise WorkerError(
                f"Ghidra could not import '{os.path.basename(path)}' (unknown/unsupported format). "
                "Pass language (e.g. 'x86:LE:32:default') and optionally compiler to import it as raw code."
            )
        S.project.saveAs(prog, "/", name, True)
        S.programs[name] = prog
        _touch(name)
        freshly = True
        while len(S.programs) > S.max_open:
            victim = next((n for n in S.order if n != name), None)
            if victim is None:
                break
            _close(victim)
    else:
        prog = _open(name)
    S.meta["programs"][name] = {"source": os.path.abspath(path)}
    _save_meta()
    _set_current(name)
    out = {"imported": freshly, "name": name}
    if args.get("analyze", True) and (freshly or args.get("force_analyze")):
        out["analysis"] = _analyze(prog, args.get("analysis_timeout") or 3600)
    elif not freshly:
        out["note"] = "Program was already in the project; it was opened (no re-analysis)."
    out.update(_summary(prog))
    _autosave(prog)
    return out


@command()
def programs(args):
    action = (args.get("action") or "list").lower()
    root = S.project.getRootFolder()
    if action == "list":
        return {
            "current": S.current,
            "programs": [
                {"name": f.getName(), "open": f.getName() in S.programs,
                 "source": S.meta["programs"].get(f.getName(), {}).get("source")}
                for f in root.getFiles()
            ],
        }
    name = args.get("name")
    if action == "open":
        prog = _open(name)
        _set_current(name)
        return _summary(prog)
    if action == "close":
        _close(name or S.current)
        return {"closed": name, "current": S.current}
    if action == "save":
        prog = _prog(args)
        S.project.save(prog)
        return {"saved": _name_of(prog)}
    if action == "analyze":
        prog = _prog(args)
        return _analyze(prog, args.get("analysis_timeout") or 3600)
    raise WorkerError("action must be one of: list, open, close, save, analyze")


@command()
def program_info(args):
    prog = _prog(args)
    info = _summary(prog)
    entries = []
    with contextlib.suppress(Exception):
        for a in prog.getSymbolTable().getExternalEntryPointIterator():
            sym = prog.getSymbolTable().getPrimarySymbol(a)
            entries.append({"address": _a(a), "name": str(sym.getName()) if sym else ""})
    info["entry_points"] = entries[:50]
    libs = []
    with contextlib.suppress(Exception):
        libs = [str(x) for x in prog.getExternalManager().getExternalLibraryNames()]
    info["external_libraries"] = libs
    opts = {}
    with contextlib.suppress(Exception):
        po = prog.getOptions("Program Information")
        for k in po.getOptionNames():
            opts[str(k)] = str(po.getValueAsString(k))
    info["properties"] = dict(list(opts.items())[:60])
    return info


# ---------------------------------------------------------------------------------- commands: browsing
@command()
def list_functions(args):
    prog = _prog(args)
    flt = args.get("filter")
    items = []
    for f in _functions(prog, bool(args.get("include_external"))):
        if not _match(str(f.getName()), flt):
            continue
        items.append(_func_brief(f))
    key = args.get("sort") or "address"
    if key == "size":
        items.sort(key=lambda x: -x["size"])
    elif key == "name":
        items.sort(key=lambda x: x["name"].lower())
    if args.get("only_named"):
        items = [i for i in items if not re.match(r"^(FUN|thunk_FUN|SUB|LAB)_", i["name"])]
    return _page(items, args)


@command()
def get_function(args):
    prog = _prog(args)
    f = _resolve_function(prog, args.get("target"))
    mon = _monitor()
    body = f.getBody()
    callers = [str(c.getName()) for c in f.getCallingFunctions(mon)]
    callees = [str(c.getName()) for c in f.getCalledFunctions(mon)]
    params = [{"name": str(p.getName()), "type": str(p.getDataType().getDisplayName()),
               "storage": str(p.getVariableStorage())} for p in f.getParameters()]
    locals_ = [{"name": str(v.getName()), "type": str(v.getDataType().getDisplayName()),
                "storage": str(v.getVariableStorage())} for v in f.getLocalVariables()]
    out = _func_brief(f)
    out.update({
        "calling_convention": str(f.getCallingConventionName()),
        "return_type": str(f.getReturnType().getDisplayName()),
        "range": f"{_a(body.getMinAddress())}-{_a(body.getMaxAddress())}",
        "parameters": params,
        "locals": locals_[:60],
        "callers": callers[:60], "callers_total": len(callers),
        "callees": callees[:60], "callees_total": len(callees),
        "comment": str(f.getComment() or ""),
        "stack_frame_size": int(f.getStackFrame().getFrameSize()) if not f.isExternal() else 0,
    })
    return out


def _decompile(prog, f, timeout):
    di = _decomp(prog)
    res = di.decompileFunction(f, int(timeout), _monitor())
    if not res.decompileCompleted():
        return None, str(res.getErrorMessage() or "decompilation failed")
    return res, None


@command()
def decompile(args):
    prog = _prog(args)
    f = _resolve_function(prog, args.get("target"))
    if f.isExternal():
        raise WorkerError(f"'{f.getName()}' is an external (imported) function; there is no body to decompile.")
    res, err = _decompile(prog, f, args.get("timeout") or 60)
    if res is None:
        raise WorkerError(f"Decompilation of {f.getName()} failed: {err}")
    code = str(res.getDecompiledFunction().getC())
    if args.get("line_numbers"):
        code = "\n".join(f"{i + 1:4d}  {l}" for i, l in enumerate(code.splitlines()))
    return {"function": str(f.getName()), "address": _a(f.getEntryPoint()), "code": _clip(code, 60_000)}


@command()
def disassemble(args):
    prog = _prog(args)
    listing = prog.getListing()
    target = args.get("target")
    count = max(1, min(int(args.get("count") or 60), 1000))
    f = _resolve_function(prog, target, required=False)
    start = f.getEntryPoint() if f is not None else _addr(prog, target)
    if start is None:
        raise WorkerError(f"'{target}' is neither a function nor an address.")
    ins = listing.getInstructionAt(start)
    if ins is None:
        if args.get("force"):
            from ghidra.app.cmd.disassemble import DisassembleCommand
            with _tx(prog, "disassemble"):
                DisassembleCommand(start, None, True).applyTo(prog)
            ins = listing.getInstructionAt(start)
        if ins is None:
            raise WorkerError(f"No instruction at {start}. Pass force=true to disassemble there.")
    end = None
    if f is not None and not args.get("past_function"):
        end = f.getBody().getMaxAddress()
    lines = []
    while ins is not None and len(lines) < count:
        a = ins.getAddress()
        if end is not None and a.compareTo(end) > 0:
            break
        raw = " ".join(f"{b & 0xFF:02x}" for b in ins.getBytes())
        row = f"{a}  {raw:<24} {ins}"
        eol = listing.getComment(0, a)  # EOL_COMMENT == 0
        if eol:
            row += f"   ; {eol}"
        lines.append(row)
        ins = ins.getNext()
    return {"start": _a(start), "function": str(f.getName()) if f else None, "instructions": len(lines),
            "listing": "\n".join(lines)}


def _iter_strings(prog):
    try:
        from ghidra.program.util import DefinedStringIterator
        it = DefinedStringIterator.forProgram(prog)
        for d in it:
            yield d
        return
    except Exception:
        pass
    from ghidra.program.model.data import StringDataInstance
    for d in prog.getListing().getDefinedData(True):
        try:
            if StringDataInstance.getStringDataInstance(d) is not StringDataInstance.NULL_INSTANCE:
                yield d
        except Exception:
            continue


@command()
def list_strings(args):
    prog = _prog(args)
    flt, minlen = args.get("filter"), int(args.get("min_length") or 4)
    refs = prog.getReferenceManager()
    items = []
    for d in _iter_strings(prog):
        try:
            val = str(d.getValue())
        except Exception:
            continue
        if len(val) < minlen or not _match(val, flt):
            continue
        a = d.getAddress()
        xr = []
        if args.get("with_xrefs", True):
            for r in refs.getReferencesTo(a):
                f = prog.getFunctionManager().getFunctionContaining(r.getFromAddress())
                xr.append(f"{r.getFromAddress()}" + (f" ({f.getName()})" if f else ""))
                if len(xr) >= 5:
                    break
        items.append({"address": _a(a), "value": val if len(val) <= 300 else val[:300] + "…", "length": len(val), "xrefs": xr})
    return _page(items, args, default_limit=100)


@command()
def list_symbols(args):
    prog = _prog(args)
    flt, kind = args.get("filter"), (args.get("kind") or "").lower()
    symtab = prog.getSymbolTable()
    items = []
    for s in symtab.getAllSymbols(True):
        name = str(s.getName())
        if not _match(name, flt):
            continue
        st = str(s.getSymbolType())
        if kind and kind not in st.lower():
            continue
        if not args.get("include_default") and str(s.getSource()) == "DEFAULT" and re.match(r"^(DAT|LAB|SUB|FUN|UNK|PTR)_", name) and not flt:
            continue
        items.append({"name": name, "address": _a(s.getAddress()), "type": st, "namespace": str(s.getParentNamespace().getName()), "source": str(s.getSource())})
    return _page(items, args)


@command()
def list_externals(args):
    prog = _prog(args)
    kind = (args.get("kind") or "imports").lower()
    flt = args.get("filter")
    items = []
    if kind == "imports":
        em = prog.getExternalManager()
        refs = prog.getReferenceManager()
        for lib in em.getExternalLibraryNames():
            for loc in em.getExternalLocations(lib):
                label = str(loc.getLabel() or loc.getOriginalImportedName() or "")
                if not _match(f"{lib}!{label}", flt):
                    continue
                users = []
                probes = []
                with contextlib.suppress(Exception):
                    probes.append(loc.getExternalSpaceAddress())
                with contextlib.suppress(Exception):
                    sym = loc.getSymbol()
                    if sym is not None:
                        probes.append(sym.getAddress())
                thunks = []
                with contextlib.suppress(Exception):
                    ext_fn = loc.getFunction()
                    if ext_fn is not None:
                        for ta in ext_fn.getFunctionThunkAddresses(True) or []:
                            thunks.append(_a(ta))
                            probes.append(ta)      # call sites reference the PLT/IAT thunk, not the external address
                for probe in probes:
                    if probe is None:
                        continue
                    for r in refs.getReferencesTo(probe):
                        fn = prog.getFunctionManager().getFunctionContaining(r.getFromAddress())
                        users.append(_a(r.getFromAddress()) + (f" ({fn.getName()})" if fn else ""))
                        if len(users) >= 4:
                            break
                    if len(users) >= 4:
                        break
                shown = loc.getAddress() or (probes[0] if probes else None)
                row = {"library": str(lib), "name": label, "address": _a(shown), "used_at": users}
                if thunks:
                    row["thunk"] = thunks[0]
                items.append(row)
    elif kind == "exports":
        symtab = prog.getSymbolTable()
        for a in symtab.getExternalEntryPointIterator():
            sym = symtab.getPrimarySymbol(a)
            name = str(sym.getName()) if sym else ""
            if _match(name, flt):
                f = prog.getFunctionManager().getFunctionAt(a)
                items.append({"name": name, "address": _a(a), "is_function": f is not None})
    else:
        raise WorkerError("kind must be 'imports' or 'exports'")
    return _page(items, args, default_limit=200)


@command()
def memory(args):
    prog = _prog(args)
    mem = prog.getMemory()
    action = (args.get("action") or "blocks").lower()
    if action == "blocks":
        return {"blocks": [{
            "name": str(b.getName()), "start": _a(b.getStart()), "end": _a(b.getEnd()), "size": int(b.getSize()),
            "perm": ("r" if b.isRead() else "-") + ("w" if b.isWrite() else "-") + ("x" if b.isExecute() else "-"),
            "initialized": bool(b.isInitialized()), "overlay": bool(b.isOverlay()),
        } for b in mem.getBlocks()]}
    if action == "read":
        a = _addr_or_func(prog, args.get("address"))
        if a is None:
            raise WorkerError(f"Bad address: {args.get('address')}")
        n = max(1, min(int(args.get("length") or 64), 4096))
        from jpype import JArray, JByte
        buf = JArray(JByte)(n)
        try:
            got = int(mem.getBytes(a, buf))
        except Exception as exc:
            raise WorkerError(f"Cannot read {n} bytes at {a}: {exc}")
        data = bytes(x & 0xFF for x in buf[:got])
        rows = []
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            hexpart = " ".join(f"{b:02x}" for b in chunk)
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            rows.append(f"{a.add(i)}  {hexpart:<47}  {asc}")
        return {"address": _a(a), "length": got, "hexdump": "\n".join(rows), "hex": data.hex()}
    raise WorkerError("action must be 'blocks' or 'read'")


@command()
def xrefs(args):
    prog = _prog(args)
    refs = prog.getReferenceManager()
    fm = prog.getFunctionManager()
    target = args.get("target")
    direction = (args.get("direction") or "to").lower()
    limit = max(1, min(int(args.get("limit") or 100), 1000))
    f = _resolve_function(prog, target, required=False)
    a = f.getEntryPoint() if f is not None else _addr(prog, target)
    if a is None:
        raise WorkerError(f"'{target}' is neither a function nor an address.")

    def row(r, frm_side):
        other = r.getFromAddress() if frm_side else r.getToAddress()
        of = fm.getFunctionContaining(other)
        return {"from": _a(r.getFromAddress()), "to": _a(r.getToAddress()), "type": str(r.getReferenceType()),
                "function": str(of.getName()) if of else None}

    out = {"target": _a(a), "function": str(f.getName()) if f else None}
    if direction in ("to", "both"):
        rows = [row(r, True) for r in refs.getReferencesTo(a)]
        out["to_total"] = len(rows)
        out["to"] = rows[:limit]
    if direction in ("from", "both"):
        rows = []
        if f is not None:
            for ins in prog.getListing().getInstructions(f.getBody(), True):
                for r in ins.getReferencesFrom():
                    if r.getReferenceType().isFlow() or r.getReferenceType().isData():
                        rows.append(row(r, False))
                if len(rows) > 5000:
                    break
        else:
            rows = [row(r, False) for r in refs.getReferencesFrom(a)]
        out["from_total"] = len(rows)
        out["from"] = rows[:limit]
    return out


@command()
def call_graph(args):
    prog = _prog(args)
    f = _resolve_function(prog, args.get("target"))
    direction = (args.get("direction") or "callees").lower()
    depth = max(1, min(int(args.get("depth") or 2), 6))
    cap = max(10, min(int(args.get("limit") or 150), 500))
    mon = _monitor()
    seen, edges, frontier = {str(f.getName())}, [], [f]
    for _ in range(depth):
        nxt = []
        for fn in frontier:
            rel = fn.getCalledFunctions(mon) if direction == "callees" else fn.getCallingFunctions(mon)
            for r in rel:
                edges.append(f"{fn.getName()} -> {r.getName()}" if direction == "callees" else f"{r.getName()} -> {fn.getName()}")
                if str(r.getName()) not in seen:
                    seen.add(str(r.getName()))
                    nxt.append(r)
                if len(edges) >= cap:
                    break
            if len(edges) >= cap:
                break
        frontier = nxt
        if not frontier or len(edges) >= cap:
            break
    return {"root": str(f.getName()), "direction": direction, "depth": depth, "edges": edges,
            "truncated": len(edges) >= cap, "functions": sorted(seen)}


@command()
def search_bytes(args):
    prog = _prog(args)
    raw = str(args.get("pattern") or "").replace(",", " ").split()
    if not raw:
        raise WorkerError("pattern is required, e.g. '48 8b ?? 05' (?? = wildcard)")
    vals, mask = [], []
    for tok in raw:
        tok = tok.lower().replace("0x", "")
        if tok in ("??", "?", "**"):
            vals.append(0); mask.append(0)
        else:
            if not re.fullmatch(r"[0-9a-f]{2}", tok):
                raise WorkerError(f"Bad byte '{tok}' in pattern.")
            b = int(tok, 16)
            vals.append(b - 256 if b > 127 else b); mask.append(-1)
    from jpype import JArray, JByte
    jv, jm = JArray(JByte)(vals), JArray(JByte)(mask)
    mem = prog.getMemory()
    limit = max(1, min(int(args.get("limit") or 50), 500))
    start = _addr(prog, args.get("start")) or prog.getMinAddress()
    hits, mon = [], _monitor()
    cur = start
    while cur is not None and len(hits) < limit:
        found = mem.findBytes(cur, jv, jm, True, mon)
        if found is None:
            break
        f = prog.getFunctionManager().getFunctionContaining(found)
        hits.append({"address": _a(found), "function": str(f.getName()) if f else None})
        cur = found.next()
    return {"pattern": " ".join(raw), "matches": hits, "truncated": len(hits) >= limit}


# ---------------------------------------------------------------------------------- commands: data types
@command()
def datatypes(args):
    prog = _prog(args)
    dtm = prog.getDataTypeManager()
    action = (args.get("action") or "list").lower()
    if action == "list":
        flt = args.get("filter")
        items = []
        for dt in dtm.getAllDataTypes():
            name = str(dt.getPathName())
            if not _match(name, flt):
                continue
            items.append({"name": name, "kind": type(dt).__name__.replace("DataType", ""), "size": int(dt.getLength())})
        return _page(items, args)
    if action == "get":
        name = args.get("name")
        found = None
        for dt in dtm.getAllDataTypes():
            if str(dt.getName()) == name or str(dt.getPathName()) == name:
                found = dt
                break
        if found is None:
            raise WorkerError(f"No data type named '{name}'.")
        out = {"name": str(found.getPathName()), "size": int(found.getLength()), "description": str(found.getDescription() or "")}
        with contextlib.suppress(Exception):
            out["fields"] = [{"offset": int(c.getOffset()), "name": str(c.getFieldName() or ""), "type": str(c.getDataType().getDisplayName()),
                              "size": int(c.getLength()), "comment": str(c.getComment() or "")} for c in found.getComponents()]
        return out
    if action == "define":
        src = args.get("source")
        if not src:
            raise WorkerError("source (C declarations, e.g. 'struct pkt { int len; char data[4]; };') is required")
        from ghidra.app.util.cparser.C import CParser
        with _tx(prog, "define types"):
            parser = CParser(dtm, True, None)
            parser.parse(src)
        _autosave(prog)
        return {"defined": True, "note": "Types parsed into the program's data type manager."}
    raise WorkerError("action must be one of: list, get, define")


# ---------------------------------------------------------------------------------- commands: modification
@command(mutating=True)
def rename(args):
    from ghidra.program.model.symbol import SourceType
    prog = _prog(args)
    kind = (args.get("kind") or "function").lower()
    new = str(args.get("new_name") or "").strip()
    if not new:
        raise WorkerError("new_name is required")
    with _tx(prog, f"rename {kind}"):
        if kind == "function":
            f = _resolve_function(prog, args.get("target"))
            old = str(f.getName())
            f.setName(new, SourceType.USER_DEFINED)
            res = {"renamed": old, "to": new, "address": _a(f.getEntryPoint())}
        elif kind in ("label", "data", "symbol"):
            a = _addr(prog, args.get("target"))
            if a is None:
                raise WorkerError(f"Bad address: {args.get('target')}")
            symtab = prog.getSymbolTable()
            sym = symtab.getPrimarySymbol(a)
            old = str(sym.getName()) if sym else ""
            if sym is not None:
                sym.setName(new, SourceType.USER_DEFINED)
            else:
                symtab.createLabel(a, new, SourceType.USER_DEFINED)
            res = {"renamed": old, "to": new, "address": _a(a)}
        elif kind == "variable":
            from ghidra.program.model.pcode import HighFunctionDBUtil
            f = _resolve_function(prog, args.get("target"))
            old = args.get("old_name")
            if not old:
                raise WorkerError("old_name (the variable to rename, as shown in the decompiled code) is required")
            dres, err = _decompile(prog, f, 60)
            if dres is None:
                raise WorkerError(f"Cannot rename: decompilation failed: {err}")
            hf = dres.getHighFunction()
            done = False
            for sym in hf.getLocalSymbolMap().getSymbols():
                if str(sym.getName()) == old:
                    HighFunctionDBUtil.updateDBVariable(sym, new, None, SourceType.USER_DEFINED)
                    done = True
                    break
            if not done:
                names = [str(s.getName()) for s in hf.getLocalSymbolMap().getSymbols()]
                raise WorkerError(f"No variable '{old}' in {f.getName()}. Variables: {names[:40]}")
            res = {"renamed": old, "to": new, "function": str(f.getName())}
        else:
            raise WorkerError("kind must be function, label or variable")
    _autosave(prog)
    return res


_COMMENT_KINDS = {"plate": "PLATE", "pre": "PRE", "eol": "EOL", "post": "POST", "repeatable": "REPEATABLE"}


@command(mutating=True)
def set_comment(args):
    prog = _prog(args)
    a = _addr(prog, args.get("address"))
    if a is None:
        f = _resolve_function(prog, args.get("address"), required=False)
        a = f.getEntryPoint() if f else None
    if a is None:
        raise WorkerError(f"Bad address: {args.get('address')}")
    kind = _COMMENT_KINDS.get((args.get("type") or "eol").lower())
    if not kind:
        raise WorkerError("type must be one of: plate, pre, eol, post, repeatable")
    text = str(args.get("text") or "")
    listing = prog.getListing()
    with _tx(prog, "comment"):
        try:
            from ghidra.program.model.listing import CommentType
            listing.setComment(a, getattr(CommentType, kind), text)
        except ImportError:
            from ghidra.program.model.listing import CodeUnit
            listing.setComment(a, getattr(CodeUnit, kind + "_COMMENT"), text)
    _autosave(prog)
    return {"address": _a(a), "type": args.get("type") or "eol", "text": text}


@command(mutating=True)
def set_signature(args):
    from ghidra.app.cmd.function import ApplyFunctionSignatureCmd
    from ghidra.app.util.parser import FunctionSignatureParser
    from ghidra.program.model.symbol import SourceType
    prog = _prog(args)
    f = _resolve_function(prog, args.get("target"))
    text = str(args.get("signature") or "").strip().rstrip(";")
    if not text:
        raise WorkerError("signature is required, e.g. 'int send_packet(char *msg, int len)'")
    try:
        parser = FunctionSignatureParser(prog.getDataTypeManager(), None)
        fdef = parser.parse(f.getSignature(), text)
    except Exception as exc:
        raise WorkerError(f"Could not parse signature '{text}': {exc}")
    with _tx(prog, "set signature"):
        cmd = ApplyFunctionSignatureCmd(f.getEntryPoint(), fdef, SourceType.USER_DEFINED)
        if not cmd.applyTo(prog):
            raise WorkerError("Ghidra rejected the signature: " + str(cmd.getStatusMsg()))
    _autosave(prog)
    return {"function": str(f.getName()), "signature": str(f.getSignature().getPrototypeString(True))}


@command(mutating=True)
def set_type(args):
    from ghidra.util.data import DataTypeParser
    prog = _prog(args)
    a = _addr(prog, args.get("address"))
    if a is None:
        raise WorkerError(f"Bad address: {args.get('address')}")
    dtm = prog.getDataTypeManager()
    try:
        dt = DataTypeParser(dtm, dtm, None, DataTypeParser.AllowedDataTypes.ALL).parse(str(args.get("type")))
    except Exception as exc:
        raise WorkerError(f"Unknown data type '{args.get('type')}': {exc}")
    if dt is None:
        raise WorkerError(f"Unknown data type '{args.get('type')}'")
    listing = prog.getListing()
    with _tx(prog, "set data type"):
        end = a.add(max(1, int(dt.getLength())) - 1)
        listing.clearCodeUnits(a, end, False)
        listing.createData(a, dt)
        if args.get("name"):
            from ghidra.program.model.symbol import SourceType
            prog.getSymbolTable().createLabel(a, str(args["name"]), SourceType.USER_DEFINED)
    _autosave(prog)
    return {"address": _a(a), "type": str(dt.getDisplayName()), "size": int(dt.getLength())}


@command(mutating=True)
def create_function(args):
    from ghidra.program.flatapi import FlatProgramAPI
    prog = _prog(args)
    a = _addr(prog, args.get("address"))
    if a is None:
        raise WorkerError(f"Bad address: {args.get('address')}")
    flat = FlatProgramAPI(prog)
    with _tx(prog, "create function"):
        f = flat.createFunction(a, args.get("name") or None)
    if f is None:
        raise WorkerError(f"Could not create a function at {a} (no valid code there? try ghidra_disassemble force=true first).")
    _autosave(prog)
    return _func_brief(f)


# ---------------------------------------------------------------------------------- commands: export / scripting
@command()
def export_decompiled(args):
    prog = _prog(args)
    out_dir = pathlib.Path(args.get("out_dir") or "")
    if not str(out_dir):
        raise WorkerError("out_dir is required")
    out_dir.mkdir(parents=True, exist_ok=True)
    flt = args.get("filter")
    cap = max(1, min(int(args.get("max_functions") or 500), 20000))
    per_timeout = int(args.get("timeout") or 30)
    skip_thunks = not args.get("include_thunks")
    funcs = [f for f in _functions(prog) if _match(str(f.getName()), flt) and not (skip_thunks and f.isThunk())]
    funcs.sort(key=lambda f: f.getEntryPoint())
    done, failed, rows = 0, [], []
    combined = io.StringIO()
    t0 = time.time()
    mon = _monitor()
    for f in funcs[:cap]:
        res, err = _decompile(prog, f, per_timeout)
        if res is None:
            failed.append({"function": str(f.getName()), "error": err})
            continue
        code = str(res.getDecompiledFunction().getC())
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(f.getName()))[:80]
        fname = f"{str(f.getEntryPoint()).replace(':', '_')}_{safe}.c"
        (out_dir / fname).write_text(code, encoding="utf-8")
        combined.write(f"// ===== {f.getName()} @ {f.getEntryPoint()} =====\n{code}\n")
        callers = len(list(f.getCallingFunctions(mon)))
        rows.append((str(f.getEntryPoint()), str(f.getName()), int(f.getBody().getNumAddresses()), callers, fname))
        done += 1
    (out_dir / "ALL.c").write_text(combined.getvalue(), encoding="utf-8")
    idx = ["# Decompiled functions", f"Program: {_name_of(prog)}", "", "| address | name | size | callers | file |", "|---|---|---|---|---|"]
    idx += [f"| {a} | {n} | {s} | {c} | {fn} |" for a, n, s, c, fn in rows]
    (out_dir / "INDEX.md").write_text("\n".join(idx) + "\n", encoding="utf-8")
    return {"out_dir": str(out_dir), "decompiled": done, "failed": failed[:20], "failed_total": len(failed),
            "skipped_over_cap": max(0, len(funcs) - cap), "seconds": round(time.time() - t0, 1),
            "files": ["INDEX.md", "ALL.c", "<address>_<name>.c per function"]}


@command(mutating=True)
def run_script(args):
    from ghidra.program.flatapi import FlatProgramAPI
    prog = _prog(args)
    code = args.get("code")
    if not code and args.get("script_path"):
        try:
            code = pathlib.Path(args["script_path"]).read_text(encoding="utf-8")
        except OSError as exc:
            raise WorkerError(f"Cannot read script: {exc}")
    if not code:
        raise WorkerError("code (Python source) or script_path is required")
    flat = FlatProgramAPI(prog)
    buf = io.StringIO()

    def println(*a):
        buf.write(" ".join(str(x) for x in a) + "\n")

    ns = {
        "currentProgram": prog, "flat": flat, "monitor": _monitor(), "println": println, "print": println,
        "toAddr": flat.toAddr, "getFunctionAt": flat.getFunctionAt, "getFunction": flat.getFunction,
        "decompile": lambda f, t=60: (lambda r: str(r.getDecompiledFunction().getC()) if r.decompileCompleted() else None)(_decomp(prog).decompileFunction(f, t, _monitor())),
        "args": args.get("script_args") or {}, "result": None, "__name__": "ghidra_script",
    }
    with _tx(prog, "relay script"):
        try:
            exec(compile(code, "<ghidra_script>", "exec"), ns)
        except WorkerError:
            raise
        except Exception:
            raise WorkerError("Script raised an exception (the Ghidra transaction was rolled back):\n" + traceback.format_exc(limit=6))
    _autosave(prog)
    res = ns.get("result")
    try:
        json.dumps(res, default=str)
    except Exception:
        res = repr(res)
    return {"output": _clip(buf.getvalue(), 60_000), "result": res if res is None or isinstance(res, (str, int, float, bool, list, dict)) else str(res)}


@command()
def shutdown(args):
    for name in list(S.programs):
        _close(name)
    with contextlib.suppress(Exception):
        S.project.close()
    return {"bye": True}


# ---------------------------------------------------------------------------------- main loop
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--install-dir", required=True)
    ap.add_argument("--project-dir", required=True)
    ap.add_argument("--max-heap-mb", type=int, default=0)
    ns = ap.parse_args()
    try:
        start_ghidra(ns.install_dir, ns.project_dir, ns.max_heap_mb)
    except BaseException as exc:  # noqa: BLE001 - report, then die: the manager shows this to the user
        _send({"event": "startup_failed", "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc(limit=8)})
        return 2
    _send({"event": "ready", "pid": os.getpid()})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        rid, cmd, args = req.get("id"), req.get("cmd"), req.get("args") or {}
        fn = COMMANDS.get(cmd)
        if fn is None:
            _send({"id": rid, "ok": False, "error": f"unknown command '{cmd}'"})
            continue
        try:
            result = fn(args)
            _send({"id": rid, "ok": True, "result": result})
        except WorkerError as exc:
            _send({"id": rid, "ok": False, "error": str(exc)})
        except BaseException as exc:  # noqa: BLE001
            msg = re.sub(r"^((?:[\w.$]+): )\1", r"\1", str(exc).strip())   # JPype prints Java exception names twice
            msg = re.sub(rf"^{re.escape(type(exc).__name__)}: ", "", msg) if msg.startswith(type(exc).__name__ + ": ") else msg
            _send({"id": rid, "ok": False, "error": f"{type(exc).__name__}: {msg}", "trace": traceback.format_exc(limit=8)})
        if cmd == "shutdown":
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
