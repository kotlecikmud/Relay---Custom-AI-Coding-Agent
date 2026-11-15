import asyncio
import json
import logging
import time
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
from backend.providers.base import ChatMessage, ToolCallRequest
from backend.agent.provider_router import ProviderRouter, AllProvidersExhausted
from backend.agent.tool_executor import ToolExecutor, TOOL_DEFINITIONS, describe_tool_call
from backend.context.manager import ContextManager, AgentPromptSettings
from backend.context.repo_index import RepoIndexStore
from backend.api.sse import sse_manager

logger = logging.getLogger(__name__)

class AgentLoop:
    def __init__(self, task_id: str):
        self.task_id = task_id
        self._cancel_requested = False
        self._pause_requested = False
        self._pending_approval_event = asyncio.Event()
        self._approval_decision: Optional[str] = None # "approved", "rejected", "cancelled"

    def cancel(self):
        self._cancel_requested = True
        self._pending_approval_event.set()

    def pause(self):
        self._pause_requested = True

    def resume(self):
        self._pause_requested = False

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
            tool_executor = ToolExecutor(Path(project.path))
            workspace_path = Path(project.path)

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
            memories = ContextManager.load_project_memory(db, project.id)
            base_system_prompt = ContextManager.build_system_prompt(
                project,
                memories,
                repo_context=repo_context,
                overrides=AgentPromptSettings.get_overrides(db),
            )

            # Reconstruct conversation history (repaired so any provider can replay it after a handoff)
            messages: List[ChatMessage] = [ChatMessage(role="system", content=base_system_prompt)]
            history = db.query(MessageModel).filter(MessageModel.session_id == session.id).order_by(MessageModel.created_at.asc()).all()
            hist_msgs: List[ChatMessage] = []
            for msg in history:
                tc_objs = None
                if msg.tool_calls:
                    tc_objs = [ToolCallRequest(**tc) for tc in msg.tool_calls]
                hist_msgs.append(ChatMessage(
                    role=msg.role,
                    content=msg.content or "",
                    tool_call_id=msg.tool_call_id,
                    tool_calls=tc_objs,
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

            notes: Dict[str, Optional[str]] = {"handoff": None, "wrapup": None, "stuck": None}
            counters = {"dupes": 0, "empty": 0, "lockout": 0, "extensions": 0, "last_progress": 0}
            terminal_command_counts: Dict[str, int] = {}
            EXPLORE_TOOLS = {"search_files", "find_files", "list_dir"}
            MAX_AUTO_EXTENSIONS, AUTO_EXTEND_STEPS, PROGRESS_WINDOW = 2, 30, 15

            def compose_system() -> str:
                return "\n\n".join([base_system_prompt, *[n for n in notes.values() if n]])

            def build_handoff_prompt(from_label, to_label, reason) -> str:
                steps = [s_.description for s_ in db.query(TaskStepModel).filter(TaskStepModel.task_id == task.id).order_by(TaskStepModel.step_number).all()]
                notes["handoff"] = ContextManager.build_handoff_note(from_label, to_label, reason, task.prompt, steps, self._files_touched(db, task.id))
                return compose_system()

            # Identical read-only lookups are answered from "already done" instead of burning a step again
            seen_lookups: set = set()
            seen_failed_edits: set = set()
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

            while True:
                if task.iteration >= task.max_iterations:
                    made_progress = counters["last_progress"] and task.iteration - counters["last_progress"] <= PROGRESS_WINDOW
                    if made_progress and counters["extensions"] < MAX_AUTO_EXTENSIONS:
                        counters["extensions"] += 1
                        task.max_iterations += AUTO_EXTEND_STEPS
                        notes["wrapup"] = None
                        messages[0] = ChatMessage(role="system", content=compose_system())
                        db.commit()
                        await self._progress(session.id, "thinking", f"Making progress - extended step budget to {task.max_iterations}")
                    else:
                        break
                if self._cancel_requested:
                    task.status = "Cancelled"
                    db.commit()
                    await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Cancelled"})
                    return

                if self._pause_requested:
                    task.status = "Paused"
                    db.commit()
                    await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Paused"})
                    return

                task.iteration += 1
                db.commit()

                # Running low on steps: tell the model to stop exploring and deliver
                if task.iteration == task.max_iterations - 3:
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
                tools_now = TOOL_DEFINITIONS
                if counters["lockout"] > 0:
                    tools_now = [t for t in TOOL_DEFINITIONS if t.name not in EXPLORE_TOOLS]
                    counters["lockout"] -= 1
                    if counters["lockout"] == 0:
                        notes["stuck"] = None
                        messages[0] = ChatMessage(role="system", content=compose_system())
                await self._progress(session.id, "thinking", "Thinking...")
                try:
                    route = await router.complete(db, compacted_messages, tools_now)
                except AllProvidersExhausted as exhausted:
                    msg = str(exhausted)
                    if exhausted.not_usable:
                        msg = msg  # already explains which provider is not usable
                    await self._fail(db, task, session.id, msg)
                    return
                response, provider = route.response, route.provider
                current_provider_name = route.provider_name
                used_model = route.model or getattr(provider, "default_model", None) or "unknown"

                if route.switched:
                    session.provider = route.provider_name
                    session.model = route.model
                    db.commit()
                    # Keep the handoff note in the context for the following iterations too
                    messages[0] = ChatMessage(
                        role="system",
                        content=build_handoff_prompt(route.from_label, route.account_label, route.switch_reason),
                    )

                # Record usage
                usage_rec = UsageRecordModel(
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
                )
                db.add(usage_rec)
                db.commit()

                # Broadcast usage update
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

                # Check if plan steps were articulated
                if task.iteration == 1 and not task.plan_summary and response.content:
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
                    task.status = "Completed"
                    task.result_summary = response.content
                    db.commit()
                    await sse_manager.broadcast_event(session.id, "task_status", {
                        "task_id": task.id,
                        "status": "Completed",
                        "summary": response.content,
                    })
                    return

                # Execute requested tools
                for tc in response.tool_calls:
                    if self._cancel_requested:
                        task.status = "Cancelled"
                        db.commit()
                        await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Cancelled"})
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
                                tool_result = {
                                    "duplicate": True,
                                    "blocked": True,
                                    "note": (
                                        "This exact terminal command has already been executed in this task and was blocked "
                                        "from running again. Do not repeat it or reformat it to bypass this guard. "
                                        "Use the previous output, inspect or change the relevant code, or choose a genuinely "
                                        "different diagnostic command."
                                    ),
                                }
                            else:
                                tool_result, file_change = await tool_executor.execute_tool_tracked(tc.name, tc.arguments)
                                counters["last_progress"] = task.iteration
                        elif tc.name in WRITE_TOOLS and tc.name != "run_terminal":
                            seen_lookups.clear()  # the workspace changed, earlier lookups may now differ
                            if tc.name in {"write_file", "edit_file", "delete_file"}:
                                terminal_command_counts.clear()  # allow diagnostics again after source changes
                            tool_result, file_change = await tool_executor.execute_tool_tracked(tc.name, tc.arguments)
                            counters["last_progress"] = task.iteration
                        elif lookup_key in seen_lookups and tc.name in ("search_files", "find_files", "list_dir", "read_file"):
                            is_dupe = True
                            tool_result = {
                                "duplicate": True,
                                "note": "You already ran this exact call earlier and nothing has changed since; its result is above. "
                                        "Do not repeat it. Read a promising file with read_file, or use a different query.",
                            }
                        else:
                            tool_result = await tool_executor.execute_tool(tc.name, tc.arguments)
                            seen_lookups.add(lookup_key)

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
                        if tc.name == "edit_file":
                            seen_failed_edits.add((tc.name, json.dumps(tc.arguments, sort_keys=True, default=str)))
                        dur = time.time() - start_t
                        tool_exec.status = "failed"
                        tool_exec.error = str(err)
                        tool_exec.execution_time_seconds = dur
                        db.commit()

                        tool_msg = MessageModel(
                            session_id=session.id,
                            role="tool",
                            content=f"Tool error: {str(err)}",
                            tool_call_id=tc.id,
                        )
                        db.add(tool_msg)
                        db.commit()

                        messages.append(ChatMessage(role="tool", content=f"Tool error: {str(err)}", tool_call_id=tc.id))
                        await sse_manager.broadcast_event(session.id, "tool_failed", {
                            "tool_call_id": tc.id,
                            "tool_name": tc.name,
                            "error": str(err),
                        })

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
