import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session as DBSession

from backend.database.models import (
    Session as SessionModel,
    Task as TaskModel,
    TaskStep as TaskStepModel,
    ToolExecution as ToolExecutionModel,
    Message as MessageModel,
    UsageRecord as UsageRecordModel,
    Checkpoint as CheckpointModel,
    Project as ProjectModel,
    SessionLocal,
)
from backend.providers.base import ChatMessage, ImageAttachment, ToolCallRequest
from backend.agent.provider_router import ProviderRouter, AllProvidersExhausted
from backend.agent.tool_executor import (
    ToolExecutor, TOOL_DEFINITIONS, describe_tool_call, get_tool_definitions, resolve_tool_name, normalize_tool_arguments, RE_TOOL_NAMES,
)
from backend.agent.autonomy import (
    MAX_NUDGES, MUTATING_TOOLS, claims_no_change_needed, expects_change, nudge_message, passive_reason,
    terminal_counts_as_work, unchanged_message,
)
from backend.tools.venv import venv_note
from backend.agent.loop_guard import CallOutcome, LoopGuard, call_signature
from backend.agent.advanced import AdvancedController, PlanDecision, context_budget_chars, read_document_tool, list_documents_tool
from backend.agent.modes import is_advanced, is_3d_modeling, normalize_engine_3d
from backend.ghidra_bridge.manager import load_config as load_ghidra_config
from backend.ghidra_bridge.tools import GhidraToolRunner
from backend.rea_bridge.manager import load_config as load_rea_config
from backend.rea_bridge.tools import ReaToolRunner, REA_SYSTEM_NOTE
from backend.cad_3d_bridge.manager import load_config as load_cad3d_config
from backend.cad_3d_bridge.tools import Cad3DToolRunner, cad3d_system_note
from backend.cad_3d_bridge.preview import preview_attachments
from backend.context.manager import ContextManager, AgentPromptSettings
from backend.context.repo_index import RepoIndexStore
from backend.api.sse import sse_manager
from backend.providers.partial_json import string_fields
from backend.agent.step_limit import effective_step_limit

logger = logging.getLogger(__name__)

_INTERRUPTED = object()   # marker: a model call was dropped because the user paused / cancelled

class AgentLoop:
    def __init__(self, task_id: str):
        self.task_id = task_id
        self._cancel_requested = False
        self._pause_requested = False
        self._interrupt = asyncio.Event()          # set by pause / cancel: aborts a model call that is in flight
        self._resume_event = asyncio.Event()       # cleared while paused; the loop sleeps on it at its checkpoints
        self._resume_event.set()
        self._tool_executor: Optional[ToolExecutor] = None
        self._pending_approval_event = asyncio.Event()
        self._approval_decision: Optional[str] = None # "approved", "rejected", "cancelled"
        self._plan_event = asyncio.Event()
        self._plan_decision: Optional[PlanDecision] = None
        self._awaiting_plan = False

    def cancel(self):
        """Stop NOW: wake everything that waits and kill the command that is running."""
        self._cancel_requested = True
        self._pending_approval_event.set()
        self._plan_event.set()
        self._resume_event.set()
        self._interrupt.set()
        if self._tool_executor is not None:
            try:
                self._tool_executor.terminal.kill_running()
            except Exception:
                logger.exception("Could not stop the running command")

    def submit_plan_decision(self, decision: str, comments: str = "", steps: Optional[List[str]] = None) -> bool:
        """Advanced mode: the user's answer to the proposed plan. False if no plan is being reviewed."""
        if not self._awaiting_plan:
            return False
        self._plan_decision = PlanDecision(decision=decision, comments=comments, steps=steps)
        self._plan_event.set()
        return True

    async def _wait_plan_decision(self) -> PlanDecision:
        self._plan_event.clear()
        self._plan_decision = None
        self._awaiting_plan = True
        try:
            await self._plan_event.wait()
        finally:
            self._awaiting_plan = False
        if self._cancel_requested or self._plan_decision is None:
            return PlanDecision(decision="cancelled")
        return self._plan_decision

    def pause(self):
        """Pause NOW: a model call that is in flight is dropped (and redone on resume); the loop parks at its next checkpoint."""
        self._pause_requested = True
        self._resume_event.clear()
        self._interrupt.set()

    def resume(self):
        self._pause_requested = False
        if not self._cancel_requested:
            self._interrupt.clear()
        self._resume_event.set()

    async def _interruptible(self, coro):
        """Await `coro`, but give up as soon as pause / cancel is requested. Returns _INTERRUPTED in that case."""
        if self._interrupt.is_set():
            coro.close()
            return _INTERRUPTED
        work = asyncio.ensure_future(coro)
        waiter = asyncio.ensure_future(self._interrupt.wait())
        try:
            await asyncio.wait({work, waiter}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            work.cancel()
            waiter.cancel()
            raise
        if work.done():
            waiter.cancel()
            return work.result()
        work.cancel()
        try:
            await work
        except BaseException:
            pass
        return _INTERRUPTED

    async def _checkpoint(self, db: DBSession, task: TaskModel, session_id: str) -> None:
        """If paused, park here (status Paused) until resumed or cancelled."""
        if not self._pause_requested or self._cancel_requested:
            return
        task.status = "Paused"
        db.commit()
        await sse_manager.broadcast_event(session_id, "task_status", {"task_id": task.id, "status": "Paused"})
        await self._progress(session_id, "idle")
        await self._resume_event.wait()
        if self._cancel_requested:
            return
        task.status = "Running"
        db.commit()
        await sse_manager.broadcast_event(session_id, "task_status", {"task_id": task.id, "status": "Running"})

    async def _finish_cancelled(self, db: DBSession, task: TaskModel, session_id: str) -> None:
        task.status = "Cancelled"
        db.commit()
        await sse_manager.broadcast_event(session_id, "task_status", {"task_id": task.id, "status": "Cancelled"})

    def submit_approval(self, decision: str):
        self._approval_decision = decision
        self._pending_approval_event.set()

    async def _progress(self, session_id: str, phase: str, text: str = ""):
        """Single-line live status for the chat ('thinking', 'tool', 'scanning', 'switching', 'waiting', 'idle')."""
        await sse_manager.broadcast_event(session_id, "progress", {"task_id": self.task_id, "phase": phase, "text": text})

    @staticmethod
    def _files_touched(db: DBSession, task_id: str) -> List[str]:
        files: List[str] = []
        for te in db.query(ToolExecutionModel).filter(ToolExecutionModel.task_id == task_id).all():
            if te.parameters and isinstance(te.parameters, dict):
                f = te.parameters.get("filepath")
                if f and f not in files:
                    files.append(f)
        return files

    async def _fail(self, db: DBSession, task: TaskModel, session_id: str, message: str):
        task.status = "Failed"
        task.error_message = message[:2000]
        db.commit()
        await sse_manager.broadcast_event(session_id, "task_error", {"task_id": task.id, "error": task.error_message})
        await sse_manager.broadcast_event(session_id, "task_status", {"task_id": task.id, "status": "Failed", "error": task.error_message})

    async def run(self):
        db: DBSession = SessionLocal()
        session_id: Optional[str] = None
        try:
            task = db.query(TaskModel).filter(TaskModel.id == self.task_id).first()
            if not task:
                return

            session = db.query(SessionModel).filter(SessionModel.id == task.session_id).first()
            project = db.query(ProjectModel).filter(ProjectModel.id == session.project_id).first()
            
            session_id = session.id
            workspace_path = Path(project.path)
            ghidra_cfg = load_ghidra_config(db)
            rea_cfg = load_rea_config(db)
            re_mode = is_advanced(session.mode)      # Advanced mode
            # 3D modeling mode: Blender / SolidCraft tools, only when the integration is switched on in Settings
            cad3d_cfg = load_cad3d_config(db)
            cad3d_mode = is_3d_modeling(session.mode)
            cad3d_engine: Optional[str] = None
            cad3d_runner: Optional[Cad3DToolRunner] = None
            if cad3d_mode and cad3d_cfg.enabled:
                try:
                    cad3d_engine = normalize_engine_3d(getattr(session, "active_3d_engine", None))
                except ValueError:
                    cad3d_engine = "auto"
                cad3d_runner = Cad3DToolRunner(project.id, workspace_path, cad3d_cfg, cad3d_engine)
            tool_executor = ToolExecutor(
                workspace_path,
                ghidra=GhidraToolRunner(project.id, workspace_path, ghidra_cfg) if ghidra_cfg.enabled else None,
                rea=ReaToolRunner(project.id, workspace_path, rea_cfg) if rea_cfg.enabled else None,
                cad3d=cad3d_runner,
            )

            self._tool_executor = tool_executor

            task.status = "Running"
            db.commit()
            await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Running"})

            # Environment understanding: scan the repo once (off the event loop) and give the model a map
            repo_context = None
            try:
                await self._progress(session.id, "scanning", "Checking repository index...")
                # Loads the stored index and only re-reads files that changed since; builds + saves it the first time.
                repo_map, index_info = await RepoIndexStore.refresh(db, project.id, workspace_path)
                focus = repo_map.relevant_files(task.prompt, limit=8)
                repo_context = repo_map.render(focus_files=focus)
                await self._progress(session.id, "scanning", index_info["message"])
                await sse_manager.broadcast_event(session.id, "repo_scanned", {
                    "task_id": task.id,
                    "files": len(repo_map.files),
                    "folders": len(repo_map.dir_counts),
                    "languages": repo_map.languages,
                    "focus_files": focus,
                    "seconds": repo_map.scan_seconds,
                    "source": index_info["source"],          # built | updated | cached
                    "reused": index_info.get("reused", 0),
                    "reparsed": index_info.get("reparsed", 0),
                    "added": index_info.get("added", 0),
                    "removed": index_info.get("removed", 0),
                })
            except Exception:
                logger.exception("Repository scan failed for task %s; continuing without a map", self.task_id)

            # Load project memories
            prompt_overrides = AgentPromptSettings.get_overrides(db)

            def build_base() -> str:
                return ContextManager.build_system_prompt(
                    project,
                    ContextManager.load_project_memory(db, project.id),
                    repo_context=repo_context,
                    overrides=prompt_overrides,
                    unlimited_steps=bool(session.unlimited_steps),
                )

            base_system_prompt = build_base()

            # Reconstruct conversation history (repaired so any provider can replay it after a handoff)
            messages: List[ChatMessage] = [ChatMessage(role="system", content=base_system_prompt)]
            history = db.query(MessageModel).filter(MessageModel.session_id == session.id).order_by(MessageModel.created_at.asc()).all()
            hist_msgs: List[ChatMessage] = []
            # Only the newest message that carries pictures sends them to the model; resending every old screenshot on every
            # step would burn the context window. Older ones stay in the transcript as a short note.
            last_with_images = max((i for i, m_ in enumerate(history) if m_.role == "user" and m_.images), default=-1)
            for idx_, msg in enumerate(history):
                tc_objs = None
                if msg.tool_calls:
                    tc_objs = [ToolCallRequest(**tc) for tc in msg.tool_calls]
                content_ = msg.content or ""
                imgs_ = None
                if msg.role == "user" and msg.images:
                    if idx_ == last_with_images:
                        imgs_ = [ImageAttachment(**im) for im in msg.images]
                    else:
                        content_ += f"\n[{len(msg.images)} image(s) were attached to this message earlier; they are no longer shown.]"
                hist_msgs.append(ChatMessage(
                    role=msg.role,
                    content=content_,
                    tool_call_id=msg.tool_call_id,
                    tool_calls=tc_objs,
                    images=imgs_,
                ))
            messages.extend(ContextManager.sanitize_history(hist_msgs))

            # Current active provider & model (can be switched mid-task)
            current_provider_name = session.provider or "mock"
            # None lets each real provider use its own default model; only the mock needs a placeholder
            current_model = session.model or ("mock-model" if current_provider_name == "mock" else None)
            if current_provider_name != "mock" and current_model == "mock-model":
                current_model = None

            async def emit(event_type: str, payload: Dict[str, Any]):
                await sse_manager.broadcast_event(session.id, event_type, {"task_id": task.id, **payload})

            notes: Dict[str, Optional[str]] = {"handoff": None, "wrapup": None, "stuck": None, "loop": None, "env": venv_note(workspace_path), "steps": None, "ghidra": None, "rea": None, "re": None, "explored": None}
            counters = {"dupes": 0, "empty": 0, "lockout": 0, "extensions": 0, "last_progress": 0, "mutated": 0, "nudges": 0, "terminal_runs": 0, "verify": 0}
            edit_streaks: Dict[str, Any] = {}     # filepath -> [consecutive failed/no-op edits, kind]
            # Failing edits escalate instead of ending the task: a clear error with the real file text, then edit_file is
            # locked for that file and the agent must rewrite it with write_file. Only a model that ignores all of that is stopped.
            EDIT_LOCK_AT = 3
            MAX_EDIT_STREAK = 10
            edit_locked: Dict[str, str] = {}
            if ghidra_cfg.enabled and not re_mode:
                notes["ghidra"] = ("Ghidra is available through the ghidra_* tools (import and analyze exe/dll/so files, decompile, xrefs, strings, "
                                   "rename, run scripts). Use them whenever the task involves a compiled binary; list_dir/find_files hide "
                                   "binaries, so give ghidra_import the folder or glob.")
            if rea_cfg.enabled:
                notes["rea"] = REA_SYSTEM_NOTE
            if cad3d_mode:
                notes["cad3d"] = (cad3d_system_note(cad3d_engine or "auto", cad3d_cfg.vision_feedback) if cad3d_runner else
                                  "3D MODELING MODE is selected, but the 3D integration is switched off, so there are no 3D tools. Tell the user to enable it in "
                                  "Settings -> 3D Modeling (Blender / SolidCraft paths), then continue with whatever can be done without it.")
            terminal_command_counts: Dict[str, int] = {}
            EXPLORE_TOOLS = {"search_files", "find_files", "list_dir"}
            MAX_AUTO_EXTENSIONS, AUTO_EXTEND_STEPS, PROGRESS_WINDOW = 2, 30, 15

            def compose_system() -> str:
                return "\n\n".join([base_system_prompt, *[n for n in notes.values() if n]])

            messages[0] = ChatMessage(role="system", content=compose_system())   # includes notes known up front (Python environment)

            def refresh_system():
                messages[0] = ChatMessage(role="system", content=compose_system())

            def build_handoff_prompt(from_label, to_label, reason) -> str:
                steps = [s_.description for s_ in db.query(TaskStepModel).filter(TaskStepModel.task_id == task.id).order_by(TaskStepModel.step_number).all()]
                notes["handoff"] = ContextManager.build_handoff_note(from_label, to_label, reason, task.prompt, steps, self._files_touched(db, task.id))
                return compose_system()

            # Identical read-only lookups are answered from "already done" instead of burning a step again
            seen_lookups: set = set()
            seen_failed_edits: set = set()
            # The earlier output of each read-only / terminal call. Context compaction shortens old tool results, so "see the result
            # above" is not always true; on the first repeat the real output is handed back instead of a note that points at nothing.
            lookup_cache: Dict[Any, str] = {}
            dupe_counts: Dict[Any, int] = {}
            # General no-progress detector (Standard mode; Advanced mode legitimately re-queries the same analysis state).
            guard: Optional[LoopGuard] = None if re_mode else LoopGuard()

            # Working memory of what this task has already looked at. Old tool output is shortened by context compaction and weaker
            # models then rediscover the same things again and again; this short note survives compaction, so they do not have to.
            explored_reads: Dict[str, List[str]] = {}
            explored_searches: Dict[str, str] = {}

            def render_explored() -> Optional[str]:
                if not explored_reads and not explored_searches:
                    return None
                lines = ["ALREADY EXPLORED in this task - use these locations directly and do NOT search or read them again "
                         "(line numbers can shift after edits to a file):"]
                for q, hits in list(explored_searches.items())[-25:]:
                    lines.append(f'- searched "{q[:80]}": {hits}')
                for path, ranges in list(explored_reads.items())[-25:]:
                    lines.append(f"- read {path} (lines {', '.join(ranges[-4:])})")
                return "\n".join(lines)[:3500]

            def note_explored(name: str, args: Dict[str, Any], result: Any) -> None:
                if not isinstance(result, dict):
                    return
                if name == "read_file":
                    rng = f"{result.get('start_line')}-{result.get('end_line')} of {result.get('total_lines')}"
                    ranges = explored_reads.setdefault(str(args.get("filepath", "")), [])
                    if rng not in ranges:
                        ranges.append(rng)
                elif name == "search_files":
                    locs: List[str] = []
                    for h in result.get("results") or []:
                        loc = f"{h.get('file')}:{h.get('line')}"
                        if loc not in locs:
                            locs.append(loc)
                    explored_searches[str(args.get("pattern", ""))] = (
                        ", ".join(locs[:6]) + (f" (+{len(locs) - 6} more)" if len(locs) > 6 else "") if locs else "no matches")
                else:
                    return
                notes["explored"] = render_explored()
                refresh_system()

            def remember_result(key, result) -> None:
                text = json.dumps(result, default=str) if isinstance(result, dict) else str(result)
                lookup_cache[key] = ContextManager.truncate_tool_output(text, 6000)
                dupe_counts.pop(key, None)

            def repeat_payload(key, note: str, **extra) -> Dict[str, Any]:
                n = dupe_counts[key] = dupe_counts.get(key, 0) + 1
                payload: Dict[str, Any] = {"duplicate": True, **extra, "note": note}
                if n == 1 and key in lookup_cache:
                    payload["previous_result"] = lookup_cache[key]
                    payload["note"] += " The earlier output is repeated in previous_result because it may have been trimmed from your context; use it."
                else:
                    payload["note"] += f" You have now repeated this {n} times. Stop and do something different, or finish with a summary."
                return payload
            WRITE_TOOLS = {"write_file", "edit_file", "delete_file", "run_terminal", "git_commit"}

            def handoff_hook(msgs, from_label, to_label, reason):
                if not msgs or msgs[0].role != "system":
                    return msgs
                return [ChatMessage(role="system", content=build_handoff_prompt(from_label, to_label, reason)), *msgs[1:]]

            router = ProviderRouter(
                session_id=session.id,
                provider_name=current_provider_name,
                model=current_model,
                emit=emit,
                should_cancel=lambda: self._cancel_requested,
                handoff_hook=handoff_hook,
            )

            # ---- live view of edits: what the model is typing is shown in the chat while it is generated -----------------------
            LIVE_EDIT_TOOLS = {"edit_file", "write_file"}
            live = {"stream_id": uuid.uuid4().hex[:8], "pending": {}, "last": {}}

            async def emit_tool_stream(index: int, call_id: str, name: str, fields: Dict[str, str], fields_done, final: bool):
                await emit("tool_stream", {
                    "stream_id": live["stream_id"], "index": index, "call_id": call_id, "name": name,
                    "filepath": fields.get("filepath", fields.get("path", "")),
                    "search_block": fields.get("search_block"), "replace_block": fields.get("replace_block"),
                    "content": fields.get("content"), "fields_done": sorted(fields_done), "final": final,
                })

            async def on_delta(ev: Dict[str, Any]):
                """Called for every streamed token by providers that really stream; throttled to ~8 updates/s per tool call."""
                if ev.get("kind") != "tool":
                    return
                name = resolve_tool_name(ev.get("name") or "")
                if name not in LIVE_EDIT_TOOLS:
                    return
                idx = int(ev.get("index", 0))
                live["pending"][idx] = ev
                now = time.monotonic()
                if now - live["last"].get(idx, 0.0) < 0.12:
                    return
                live["last"][idx] = now
                pending = live["pending"].pop(idx, ev)
                fields, done = string_fields(pending.get("arguments_text") or "")
                if fields.get("filepath") or fields.get("path") or name == "write_file":
                    await emit_tool_stream(idx, pending.get("id") or "", name, fields, done, False)

            router.on_delta = on_delta     # must come after on_delta is defined

            async def record_route(route):
                """Account for one model call: handoff bookkeeping, usage record, usage event."""
                nonlocal current_provider_name
                response = route.response
                current_provider_name = route.provider_name
                used_model = route.model or getattr(route.provider, "default_model", None) or "unknown"

                if route.switched:
                    session.provider = route.provider_name
                    session.model = route.model
                    db.commit()
                    # Keep the handoff note in the context for the following iterations too
                    messages[0] = ChatMessage(
                        role="system",
                        content=build_handoff_prompt(route.from_label, route.account_label, route.switch_reason),
                    )

                db.add(UsageRecordModel(
                    session_id=session.id,
                    task_id=task.id,
                    account_id=route.account_id,   # which API key paid for this call (per-key token counters)
                    provider=current_provider_name,
                    model=used_model,
                    is_simulated=response.usage.is_simulated,
                    is_estimated=response.usage.is_estimated,
                    prompt_tokens=response.usage.prompt_tokens,
                    completion_tokens=response.usage.completion_tokens,
                    total_tokens=response.usage.total_tokens,
                    cost_usd=response.usage.cost_usd,
                ))
                db.commit()
                await sse_manager.broadcast_event(session.id, "usage_update", {
                    "account_id": route.account_id,
                    "account_label": route.account_label,
                    "provider": current_provider_name,
                    "model": used_model,
                    "is_simulated": response.usage.is_simulated,
                    "is_estimated": response.usage.is_estimated,
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                })

            # ---- helper tools handled here because they need the database (findings, plan progress) ----
            async def tool_record_finding(args: Dict[str, Any]) -> Dict[str, Any]:
                key = str(args.get("key") or "").strip()[:100]
                content = str(args.get("content") or "").strip()
                if not key or not content:
                    raise ValueError("record_finding needs both 'key' and 'content'")
                category = str(args.get("category") or "finding").strip()[:50]
                ContextManager.save_project_memory(db, project.id, key, f"re_{category}", content)
                nonlocal base_system_prompt
                base_system_prompt = build_base()       # the new finding is part of the system prompt from the next step on
                refresh_system()
                return {"saved": key, "category": category}

            def session_documents() -> List[Dict[str, Any]]:
                """Every document dropped onto this chat, oldest first (their text is stored with the messages)."""
                out: List[Dict[str, Any]] = []
                for m_ in db.query(MessageModel).filter(MessageModel.session_id == session.id).order_by(MessageModel.created_at.asc()).all():
                    for d_ in (m_.documents or []):
                        if isinstance(d_, dict) and d_.get("text") is not None:
                            out = [x for x in out if x.get("name") != d_.get("name")] + [d_]     # a re-dropped name replaces the old one
                return out

            async def tool_read_document(args: Dict[str, Any]) -> Dict[str, Any]:
                return read_document_tool(session_documents(), args)

            async def tool_list_documents(args: Dict[str, Any]) -> Dict[str, Any]:
                return list_documents_tool(session_documents())

            tool_executor.local_tools["read_document"] = tool_read_document
            tool_executor.local_tools["list_documents"] = tool_list_documents
            if not re_mode and session_documents():
                notes["documents"] = ("The user dropped document(s) onto this chat (" + ", ".join(d_["name"] for d_ in session_documents())
                                      + "). Read them with read_document(name, start, length) before working; list_documents shows them.")
                refresh_system()

            re_ctrl: Optional[AdvancedController] = None
            if re_mode:
                async def re_llm(msgs: List[ChatMessage]) -> str:
                    route = await router.complete(db, msgs, None)
                    await record_route(route)
                    return route.response.content or ""

                async def re_post(text: str):
                    db.add(MessageModel(session_id=session.id, role="assistant", content=text))
                    db.commit()
                    await emit("message", {"role": "assistant", "content": text, "tool_calls": []})

                async def re_status(status: str):
                    task.status = status
                    db.commit()
                    await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": status})

                async def re_record_steps(descs: List[str]):
                    db.query(TaskStepModel).filter(TaskStepModel.task_id == task.id).delete()
                    for idx, d in enumerate(descs, start=1):
                        db.add(TaskStepModel(task_id=task.id, step_number=idx, description=d, status="pending"))
                    task.plan_summary = "\n".join(f"{i}. {d}" for i, d in enumerate(descs, 1))
                    db.commit()
                    await emit("plan_created", {"steps": [{"step_number": i, "description": d} for i, d in enumerate(descs, 1)]})

                def re_save(state: Dict[str, Any]):
                    session.re_state = state
                    db.commit()

                re_ctrl = AdvancedController(
                    session=session, task=task, workspace=workspace_path, llm=re_llm,
                    budget_chars=lambda: context_budget_chars(router.provider_name, router.model),
                    supervised=(session.approval_mode != "Autonomous"), save_state=re_save, post_message=re_post,
                    emit=emit, progress=lambda phase, text: self._progress(session.id, phase, text),
                    wait_decision=self._wait_plan_decision, set_status=re_status, record_steps=re_record_steps,
                    documents=session_documents, ghidra_enabled=ghidra_cfg.enabled,
                )
                tool_executor.local_tools["update_plan_step"] = re_ctrl.update_step
            tool_executor.local_tools["record_finding"] = tool_record_finding

            if re_ctrl is not None:
                try:
                    proceed = await re_ctrl.prepare()
                except AllProvidersExhausted as exhausted:
                    await self._fail(db, task, session.id, "Could not read the documentation / build the plan: " + str(exhausted))
                    return
                if not proceed or self._cancel_requested:
                    task.status = "Cancelled"
                    db.commit()
                    await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Cancelled"})
                    return

            steps_state = {"unlimited": None}

            while True:
                # The user can flip the step limit at any time (also while a task runs): re-read the session every step.
                db.refresh(session)
                unlimited = bool(session.unlimited_steps)
                limited = not unlimited
                # A custom step limit (session value, else the default from Settings) is exact and applies to this running task too;
                # without one the built-in 60 steps apply and are auto-extended while the agent makes progress.
                custom_limit = effective_step_limit(db, session) if limited else None
                if custom_limit and task.max_iterations != custom_limit:
                    task.max_iterations = custom_limit
                    db.commit()
                if notes.get("wrapup") and limited and task.iteration < task.max_iterations - 3:
                    notes["wrapup"] = None          # the limit was raised after the "few steps left" warning
                    refresh_system()
                if steps_state["unlimited"] is not unlimited:
                    steps_state["unlimited"] = unlimited
                    base_system_prompt = build_base()
                    notes["wrapup"] = None
                    notes["steps"] = (
                        "[Step budget] There is NO step limit for this task. Keep working until the task is completely finished and verified; "
                        "do not stop early or wrap up just to save steps." if unlimited else None
                    )
                    refresh_system()
                if re_ctrl is not None:        # plan statuses change while we work
                    notes["re"] = re_ctrl.system_block() or None
                    refresh_system()

                if limited and task.iteration >= task.max_iterations:
                    made_progress = counters["last_progress"] and task.iteration - counters["last_progress"] <= PROGRESS_WINDOW
                    if made_progress and not custom_limit and counters["extensions"] < MAX_AUTO_EXTENSIONS:
                        counters["extensions"] += 1
                        task.max_iterations += AUTO_EXTEND_STEPS
                        notes["wrapup"] = None
                        messages[0] = ChatMessage(role="system", content=compose_system())
                        db.commit()
                        await self._progress(session.id, "thinking", f"Making progress - extended step budget to {task.max_iterations}")
                    else:
                        break
                if self._pause_requested:
                    await self._checkpoint(db, task, session.id)
                if self._cancel_requested:
                    await self._finish_cancelled(db, task, session.id)
                    return

                task.iteration += 1
                db.commit()

                # Running low on steps: tell the model to stop exploring and deliver
                if limited and task.iteration >= task.max_iterations - 3 and not notes.get("wrapup"):
                    notes["wrapup"] = (
                        f"[Step budget] Only {task.max_iterations - task.iteration + 1} steps remain. Stop exploring now: "
                        "apply the change you have identified, or if you cannot, reply with a clear summary of what you found "
                        "(files, root cause, proposed edit) so the work can be continued."
                    )
                    messages[0] = ChatMessage(role="system", content=compose_system())

                # Compact context if necessary
                compacted_messages = ContextManager.compact_context(messages)

                # Ask the model. The router picks the API key, retries, hands off to the next key/provider on
                # quota / rate-limit / outage, and tells us when that happened.
                tools_now = get_tool_definitions(ghidra_enabled=ghidra_cfg.enabled, re_mode=re_mode, rea_enabled=rea_cfg.enabled,
                                                 documents=re_mode or bool(session_documents()), cad3d_engine=cad3d_engine)
                if counters["lockout"] > 0:
                    tools_now = [t for t in tools_now if t.name not in EXPLORE_TOOLS]
                    counters["lockout"] -= 1
                    if counters["lockout"] == 0:
                        notes["stuck"] = None
                        messages[0] = ChatMessage(role="system", content=compose_system())
                if guard is not None and guard.tools_disabled:
                    tools_now = []      # force a plain-text answer: say what is done and what blocks you
                await self._progress(session.id, "thinking", "Thinking...")
                live["stream_id"] = uuid.uuid4().hex[:8]       # a new model reply: its live edit cards replace the previous ones
                live["pending"].clear()
                live["last"].clear()
                try:
                    route = await self._interruptible(router.complete(db, compacted_messages, tools_now))
                except AllProvidersExhausted as exhausted:
                    msg = str(exhausted)
                    if exhausted.not_usable:
                        msg = msg  # already explains which provider is not usable
                    await self._fail(db, task, session.id, msg)
                    return
                if route is _INTERRUPTED:
                    db.rollback()
                    task.iteration -= 1          # this step never happened; it is redone after a resume
                    db.commit()
                    continue
                if self._cancel_requested:
                    await self._finish_cancelled(db, task, session.id)
                    return
                response = route.response
                truncated_reply = (response.finish_reason or "") in ("length", "max_tokens") and bool(response.tool_calls)
                await record_route(route)

                # Weaker models call "edit" for "edit_file" or pass "path" for "filepath": map the obvious variants
                for tc in response.tool_calls:
                    tc.name = resolve_tool_name(tc.name)
                    tc.arguments = normalize_tool_arguments(tc.name, tc.arguments)

                # Final, complete picture of every edit the model asked for, sent BEFORE any tool runs. Streaming providers have
                # already shown it growing; the others (Gemini, Ollama, ...) deliver the whole reply at once, so this is
                # the first moment they can show it - still ahead of the file being written.
                for t_idx, tc in enumerate(response.tool_calls):
                    if tc.name in LIVE_EDIT_TOOLS:
                        str_args = {k: v for k, v in (tc.arguments or {}).items() if isinstance(v, str)}
                        await emit_tool_stream(t_idx, tc.id, tc.name, str_args, set(str_args), True)

                forced_exit = guard is not None and guard.tools_disabled
                if forced_exit and response.tool_calls:
                    # Told to stop calling tools and it did anyway: more steps would only repeat the same thing.
                    if not counters["mutated"]:
                        await self._fail(db, task, session.id, guard.stop_message())
                        return
                    # ... but real work was already done, so do not report a failure that throws that away: finish with an honest summary.
                    changed = [
                        te.parameters.get("filepath") for te in db.query(ToolExecutionModel).filter(
                            ToolExecutionModel.task_id == task.id, ToolExecutionModel.status == "completed",
                            ToolExecutionModel.tool_name.in_(["write_file", "edit_file", "delete_file"])).all()
                        if isinstance(te.parameters, dict) and te.parameters.get("filepath")
                    ]
                    summary = (
                        "Stopped early: the agent kept repeating the same steps without finding anything new, so it was ended here.\n"
                        f"Changes already applied: {', '.join(dict.fromkeys(changed)) or 'see the edit cards above'}.\n"
                        "The rest of the request is NOT done. Send a narrower follow-up (name the file or function to change) "
                        "or switch to a stronger model and say \"continue\".")
                    task.status = "Completed"
                    task.result_summary = summary
                    db.commit()
                    await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Completed", "summary": summary})
                    return

                # A text-only reply normally ends the task. If the model is refusing ("as an AI I cannot edit files"), pasting code
                # for the user to apply, announcing work it never does, or answering empty, push it back into using its tools.
                if not response.tool_calls and not forced_exit and current_provider_name != "mock" and counters["nudges"] < MAX_NUDGES:
                    reason = passive_reason(response.content, task.prompt, mutated=counters["mutated"] > 0)
                    if reason:
                        counters["nudges"] += 1
                        if response.content:
                            messages.append(ChatMessage(role="assistant", content=response.content))
                        messages.append(ChatMessage(role="user", content=nudge_message(reason, counters["nudges"], counters["mutated"] > 0)))
                        await self._progress(session.id, "thinking", {
                            "empty": "The model sent an empty reply - asking it to continue...",
                            "refusal": "The model said it cannot edit files - reminding it that it has tools...",
                            "code_dump": "The model pasted code instead of editing - asking it to apply the change...",
                            "announced": "The model described a step without doing it - asking it to act...",
                        }.get(reason, "Asking the model to act..."))
                        continue

                # Check if plan steps were articulated
                if re_mode:
                    pass   # Advanced mode already has its own reviewed plan
                elif task.iteration == 1 and not task.plan_summary and response.content:
                    extracted_steps = ContextManager.parse_plan_steps(response.content)
                    if extracted_steps:
                        task.plan_summary = response.content
                        for idx, step_desc in enumerate(extracted_steps, start=1):
                            s_model = TaskStepModel(task_id=task.id, step_number=idx, description=step_desc, status="pending")
                            db.add(s_model)
                        db.commit()
                        await sse_manager.broadcast_event(session.id, "plan_created", {
                            "task_id": task.id,
                            "steps": [{"step_number": idx + 1, "description": d} for idx, d in enumerate(extracted_steps)],
                        })

                # Append assistant message to DB & in-memory context
                db_msg = MessageModel(
                    session_id=session.id,
                    role="assistant",
                    content=response.content,
                    tool_calls=[tc.model_dump() for tc in response.tool_calls] if response.tool_calls else None,
                )
                db.add(db_msg)
                db.commit()

                messages.append(ChatMessage(
                    role="assistant",
                    content=response.content,
                    tool_calls=response.tool_calls,
                ))

                await sse_manager.broadcast_event(session.id, "message", {
                    "role": "assistant",
                    "content": response.content,
                    "tool_calls": [tc.model_dump() for tc in response.tool_calls] if response.tool_calls else [],
                })

                # If no tool calls, task is finished!
                if not response.tool_calls:
                    if (not re_mode and not forced_exit and current_provider_name != "mock" and not counters["mutated"]
                            and expects_change(task.prompt) and not claims_no_change_needed(response.content)
                            and not (counters["terminal_runs"] and terminal_counts_as_work(task.prompt))):
                        # "Done" without a single change to a task that asks for one: do not accept it.
                        if counters["verify"] < 2:
                            counters["verify"] += 1
                            messages.append(ChatMessage(role="user", content=unchanged_message(counters["verify"])))
                            await self._progress(session.id, "thinking", "The agent said it was done but changed no files - asking it to apply the change...")
                            continue
                        await self._fail(db, task, session.id, (
                            "The agent reported the task as done, but it did not change any file. Nothing was modified. "
                            "Try again with a more specific instruction (which file and what to change), or switch to a stronger model."))
                        return
                    if forced_exit and not counters["mutated"]:
                        # The loop guard cut the task short and nothing was changed: do not report that as a success.
                        await self._fail(db, task, session.id, guard.stop_message())
                        return
                    task.status = "Completed"
                    task.result_summary = response.content
                    db.commit()
                    await sse_manager.broadcast_event(session.id, "task_status", {
                        "task_id": task.id,
                        "status": "Completed",
                        "summary": response.content,
                    })
                    return

                round_calls: List[CallOutcome] = []

                # Execute requested tools
                for tc_idx, tc in enumerate(response.tool_calls):
                    if self._pause_requested:
                        await self._checkpoint(db, task, session.id)
                    if self._cancel_requested:
                        # Every tool call needs an answer in the history, or the next request to the provider is rejected.
                        for skipped in response.tool_calls[tc_idx:]:
                            db.add(MessageModel(session_id=session.id, role="tool", tool_call_id=skipped.id,
                                                content="Cancelled by the user before this tool ran."))
                        db.commit()
                        await self._finish_cancelled(db, task, session.id)
                        return

                    requires_approval = tool_executor.check_requires_approval(tc.name, tc.arguments, session.approval_mode)
                    
                    tool_exec = ToolExecutionModel(
                        task_id=task.id,
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        parameters=tc.arguments,
                        requires_approval=requires_approval,
                        status="pending_approval" if requires_approval else "executing",
                    )
                    db.add(tool_exec)
                    db.commit()

                    if requires_approval:
                        task.status = "Awaiting approval"
                        db.commit()
                        await sse_manager.broadcast_event(session.id, "approval_required", {
                            "execution_id": tool_exec.id,
                            "task_id": task.id,
                            "tool_name": tc.name,
                            "parameters": tc.arguments,
                            "mode": session.approval_mode,
                        })

                        # Wait for user approval
                        await self._progress(session.id, "idle")
                        self._pending_approval_event.clear()
                        await self._pending_approval_event.wait()

                        if self._cancel_requested or self._approval_decision == "cancelled":
                            task.status = "Cancelled"
                            tool_exec.status = "rejected"
                            db.commit()
                            return
                        elif self._approval_decision == "rejected":
                            tool_exec.status = "rejected"
                            tool_exec.error = "Rejected by user approval policy"
                            db.commit()
                            
                            tool_msg = MessageModel(
                                session_id=session.id,
                                role="tool",
                                content="Tool execution was rejected by user.",
                                tool_call_id=tc.id,
                            )
                            db.add(tool_msg)
                            db.commit()
                            messages.append(ChatMessage(role="tool", content="Tool execution was rejected by user.", tool_call_id=tc.id))
                            continue

                        # Approved! Proceed
                        tool_exec.status = "executing"
                        task.status = "Running"
                        db.commit()

                    # Execute tool (one short progress line instead of a chat bubble per call)
                    await self._progress(session.id, "tool", describe_tool_call(tc.name, tc.arguments))
                    start_t = time.time()
                    try:
                        lookup_key = (tc.name, json.dumps(tc.arguments, sort_keys=True, default=str))
                        is_dupe = False
                        file_change = None
                        if tc.name == "edit_file" and str(tc.arguments.get("filepath", "")) in edit_locked:
                            raise ValueError(edit_locked[str(tc.arguments.get("filepath", ""))])
                        if tc.name == "edit_file" and lookup_key in seen_failed_edits:
                            raise ValueError(
                                "This exact edit_file request already failed. Re-read the current file section and "
                                "send a revised search_block with fresh surrounding context; do not repeat the same patch."
                            )

                        # Re-running an identical shell command is a common agent runaway pattern.
                        # Block repeats within this task and return the prior command result to the model
                        # as an explicit instruction to change strategy instead of executing it again.
                        if tc.name == "run_terminal":
                            command_key = str(tc.arguments.get("command", "")).strip()
                            terminal_command_counts[command_key] = terminal_command_counts.get(command_key, 0) + 1
                            if terminal_command_counts[command_key] > 1:
                                is_dupe = True
                                tool_result = repeat_payload(
                                    lookup_key,
                                    "This exact terminal command has already been executed in this task and was blocked "
                                    "from running again. Do not repeat it or reformat it to bypass this guard. "
                                    "Inspect or change the relevant code, or choose a genuinely different diagnostic command.",
                                    blocked=True,
                                )
                            else:
                                tool_result, file_change = await tool_executor.execute_tool_tracked(tc.name, tc.arguments)
                                remember_result(lookup_key, tool_result)
                                counters["last_progress"] = task.iteration
                        elif tc.name in WRITE_TOOLS and tc.name != "run_terminal":
                            seen_lookups.clear()  # the workspace changed, earlier lookups may now differ
                            explored_reads.pop(str(tc.arguments.get("filepath", "")), None)   # that file is different now
                            if guard is not None:
                                guard.forget_reads()
                            if tc.name in {"write_file", "edit_file", "delete_file"}:
                                terminal_command_counts.clear()  # allow diagnostics again after source changes
                            tool_result, file_change = await tool_executor.execute_tool_tracked(tc.name, tc.arguments)
                            counters["last_progress"] = task.iteration
                        elif lookup_key in seen_lookups and tc.name in ("search_files", "find_files", "list_dir", "read_file"):
                            is_dupe = True
                            tool_result = repeat_payload(
                                lookup_key,
                                "You already ran this exact call earlier and nothing has changed since. "
                                "Do not repeat it. Read a promising file with read_file, or use a different query.",
                            )
                        else:
                            tool_result = await tool_executor.execute_tool(tc.name, tc.arguments)
                            seen_lookups.add(lookup_key)
                            if tc.name in ("search_files", "find_files", "list_dir", "read_file"):
                                remember_result(lookup_key, tool_result)
                                note_explored(tc.name, tc.arguments, tool_result)

                        # Stuck detection: repeated identical lookups / many empty searches -> withhold search tools
                        counters["dupes"] = counters["dupes"] + 1 if is_dupe else 0
                        empty_search = tc.name == "search_files" and isinstance(tool_result, dict) and not tool_result.get("results")
                        counters["empty"] = counters["empty"] + 1 if empty_search else 0
                        if (counters["dupes"] >= 2 or counters["empty"] >= 4) and counters["lockout"] == 0:
                            counters["lockout"], counters["dupes"], counters["empty"] = 3, 0, 0
                            notes["stuck"] = (
                                "[Stuck] You are repeating the same searches without new information. Searching is disabled for the next "
                                "few steps. Use read_file on the most promising file from the results so far, then make the change, or "
                                "reply with what you have found and what is blocking you."
                            )
                            messages[0] = ChatMessage(role="system", content=compose_system())
                            await self._progress(session.id, "thinking", "Repeating searches - asking the agent to read files instead")
                        # Edit-loop guard: edits that change nothing are as useless as failing ones
                        edit_path = str(tc.arguments.get("filepath", ""))
                        noop_edit = tc.name == "edit_file" and isinstance(tool_result, dict) and tool_result.get("status") == "unchanged"
                        if noop_edit:
                            streak = edit_streaks.setdefault(edit_path, [0, "noop"])
                            streak[0], streak[1] = streak[0] + 1, "noop"
                            tool_result = {**tool_result, "warning": (
                                "This edit changed nothing: search_block and replace_block produce identical text. Make the actual change, "
                                "or if the file is already correct, say so and move on.")}
                        elif tc.name in ("edit_file", "write_file", "delete_file") and not is_dupe:
                            edit_streaks.pop(edit_path, None)
                            edit_locked.pop(edit_path, None)
                        if tc.name in MUTATING_TOOLS and not is_dupe and not noop_edit:
                            counters["mutated"] += 1
                        if tc.name == "run_terminal" and not is_dupe:
                            counters["terminal_runs"] += 1
                            fresh_env_note = venv_note(workspace_path)   # a command may have just created the venv
                            if fresh_env_note != notes["env"]:
                                notes["env"] = fresh_env_note
                                refresh_system()
                        round_calls.append(CallOutcome(
                            name=tc.name, signature=call_signature(tc.name, tc.arguments), ok=True,
                            mutating=tc.name in MUTATING_TOOLS or tc.name in WRITE_TOOLS,
                            duplicate=is_dupe, noop=noop_edit,
                        ))

                        dur = time.time() - start_t
                        tool_exec.status = "completed"
                        tool_exec.output = json.dumps(tool_result) if isinstance(tool_result, dict) else str(tool_result)
                        tool_exec.execution_time_seconds = dur
                        db.commit()

                        # The full output stays in ToolExecution; the model only ever sees a bounded version
                        model_output = ContextManager.truncate_tool_output(tool_exec.output)
                        tool_msg = MessageModel(
                            session_id=session.id,
                            role="tool",
                            content=model_output,
                            tool_call_id=tc.id,
                        )
                        db.add(tool_msg)
                        db.commit()

                        messages.append(ChatMessage(role="tool", content=model_output, tool_call_id=tc.id))

                        if file_change:
                            # The UI opens this file in the centre workspace as a diff tab
                            await sse_manager.broadcast_event(session.id, "file_changed", {"task_id": task.id, "tool_name": tc.name, **file_change})

                        await sse_manager.broadcast_event(session.id, "tool_completed", {
                            "tool_call_id": tc.id,
                            "tool_name": tc.name,
                            "result": tool_result,
                        })
                    except Exception as err:
                        err_text = str(err)
                        round_calls.append(CallOutcome(
                            name=tc.name, signature=call_signature(tc.name, tc.arguments), ok=False,
                            mutating=tc.name in MUTATING_TOOLS or tc.name in WRITE_TOOLS,
                        ))
                        if tc.name == "edit_file":
                            seen_failed_edits.add((tc.name, json.dumps(tc.arguments, sort_keys=True, default=str)))
                            edit_path = str(tc.arguments.get("filepath", ""))
                            streak = edit_streaks.setdefault(edit_path, [0, "failed"])
                            streak[0], streak[1] = streak[0] + 1, "failed"
                            if streak[0] >= 2 and edit_path not in edit_locked:
                                err_text += (f" [{streak[0]} edits to {edit_path} failed in a row - stop patching blindly: re-read the file with "
                                             "read_file and copy the exact lines, or rewrite the file with write_file.]")
                            if streak[0] >= EDIT_LOCK_AT and edit_path not in edit_locked:
                                edit_locked[edit_path] = (
                                    f"edit_file is switched off for {edit_path} after {streak[0]} failed edits. Do this now: read_file {edit_path}, "
                                    "then call write_file with the COMPLETE new content of the file (all unchanged parts included). "
                                    "Do not call edit_file on this file again.")
                                err_text += " [" + edit_locked[edit_path] + "]"
                                await self._progress(session.id, "thinking", f"Edits to {edit_path} keep failing - asking the agent to rewrite the file instead")
                        if truncated_reply:
                            err_text += (" [Your reply hit the output length limit and was cut off. Make smaller changes: one short edit_file "
                                         "block at a time, or split a big new file into several steps.]")
                        dur = time.time() - start_t
                        tool_exec.status = "failed"
                        tool_exec.error = err_text
                        tool_exec.execution_time_seconds = dur
                        db.commit()

                        tool_msg = MessageModel(
                            session_id=session.id,
                            role="tool",
                            content=f"Tool error: {err_text}",
                            tool_call_id=tc.id,
                        )
                        db.add(tool_msg)
                        db.commit()

                        messages.append(ChatMessage(role="tool", content=f"Tool error: {err_text}", tool_call_id=tc.id))
                        await sse_manager.broadcast_event(session.id, "tool_failed", {
                            "tool_call_id": tc.id,
                            "tool_name": tc.name,
                            "error": err_text,
                        })

                # 3D previews rendered by this round's tools: show the newest one to the model (vision-capable providers only get the picture;
                # the numbers in the tool result are what a text-only model verifies against). Kept in memory, never written to the chat history.
                if cad3d_runner is not None and cad3d_cfg.vision_feedback:
                    previews = cad3d_runner.pop_previews()
                    if previews:
                        messages.append(preview_attachments(workspace_path, previews, messages))
                elif cad3d_runner is not None:
                    cad3d_runner.pop_previews()

                # A file we keep failing to edit (or editing to no effect) would burn steps forever - essential with no step limit
                stuck_edit = next(((p, s) for p, s in edit_streaks.items() if s[0] >= MAX_EDIT_STREAK), None)
                if stuck_edit:
                    reason = "changed nothing" if stuck_edit[1][1] == "noop" else "failed"
                    await self._fail(db, task, session.id, (
                        f"Agent stopped after {stuck_edit[1][0]} edits to {stuck_edit[0]} that {reason} in a row, even after being told to "
                        "rewrite the file with write_file. Send a narrower instruction, or switch to a stronger model."))
                    return

                # Did this round get anywhere? Repeated rounds with nothing new first get a warning, then lose their tools.
                if guard is not None and round_calls:
                    verdict = guard.end_round(round_calls)
                    if verdict.action in ("warn", "disable"):
                        notes["loop"] = verdict.message
                        refresh_system()
                        await self._progress(session.id, "thinking", (
                            "Repeating the same steps - asking the agent to change approach..." if verdict.action == "warn"
                            else "Still repeating - asking the agent to explain what blocks it..."))
                    elif notes["loop"]:
                        notes["loop"] = None
                        refresh_system()

                # Collect modified files and compile progress notes
                modified_files = self._files_touched(db, task.id)

                pending_steps = db.query(TaskStepModel).filter(TaskStepModel.task_id == task.id, TaskStepModel.status == "pending").all()
                completed_steps = db.query(TaskStepModel).filter(TaskStepModel.task_id == task.id, TaskStepModel.status == "completed").all()

                content_text = response.content or ""
                agent_thoughts = content_text[:400] if content_text else "Analyzing workspace and executing actions..."
                hypothesis = f"Executing iteration {task.iteration} to progress towards task goal."
                challenges = "None encountered so far" if not task.error_message else task.error_message

                progress_notes = {
                    "main_goal": task.prompt,
                    "agent_thoughts": agent_thoughts,
                    "hypothesis": hypothesis,
                    "challenges_encountered": challenges,
                    "current_subtask": f"Iteration {task.iteration}: {content_text[:150] if content_text else 'Executing tool calls'}...",
                    "remaining_work": f"{len(pending_steps)} steps pending" if pending_steps else "Finalizing results",
                    "files_touched": modified_files,
                    "completed_steps": [s.description for s in completed_steps],
                    "pending_steps": [s.description for s in pending_steps],
                }

                # Save checkpoint snapshot
                chk = CheckpointModel(
                    task_id=task.id,
                    step_number=task.iteration,
                    state_snapshot={
                        "iteration": task.iteration,
                        "provider": current_provider_name,
                        "progress_notes": progress_notes,
                    },
                    description=f"Completed iteration {task.iteration}: touched {len(modified_files)} files",
                )
                db.add(chk)
                db.commit()

                # Broadcast checkpoint update
                await sse_manager.broadcast_event(session.id, "checkpoint_created", {
                    "task_id": task.id,
                    "step_number": task.iteration,
                    "notes": progress_notes,
                    "description": chk.description,
                })

            # Step limit reached without a final answer: say so instead of reporting success
            touched = self._files_touched(db, task.id)
            limit_text = (
                f"I used all {task.max_iterations} steps without finishing, so this task is NOT complete. "
                + (f"Files looked at or changed so far: {', '.join(touched[:12])}. " if touched else "I had not opened any file yet. ")
                + "Reply \"continue\" (or give a narrower hint such as the file or function to change) and I will pick up from here."
            )
            db.add(MessageModel(session_id=session.id, role="assistant", content=limit_text))
            task.status = "Failed"
            task.error_message = limit_text
            db.commit()
            await sse_manager.broadcast_event(session.id, "message", {"role": "assistant", "content": limit_text, "tool_calls": []})
            await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Failed", "error": limit_text})

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Never leave a task stuck on "Running": record and broadcast the failure.
            logger.exception("Agent loop crashed for task %s", self.task_id)
            err = f"Agent error: {type(exc).__name__}: {exc}"[:2000]
            try:
                db.rollback()
                crashed = db.query(TaskModel).filter(TaskModel.id == self.task_id).first()
                if crashed:
                    crashed.status = "Failed"
                    crashed.error_message = err
                    db.commit()
                    await sse_manager.broadcast_event(crashed.session_id, "task_error", {"task_id": crashed.id, "error": err})
                    await sse_manager.broadcast_event(crashed.session_id, "task_status", {"task_id": crashed.id, "status": "Failed", "error": err})
            except Exception:
                logger.exception("Could not record failure for task %s", self.task_id)
        finally:
            if session_id:
                try:
                    await self._progress(session_id, "idle")  # always clear the live status line
                except Exception:
                    pass
            db.close()
