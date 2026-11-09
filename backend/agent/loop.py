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
from backend.providers.registry import provider_registry, DEFAULT_PRIORITY
from backend.providers.fallback_queue import fallback_queue_manager
from backend.agent.tool_executor import ToolExecutor, TOOL_DEFINITIONS
from backend.context.manager import ContextManager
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

    async def run(self):
        db: DBSession = SessionLocal()
        try:
            task = db.query(TaskModel).filter(TaskModel.id == self.task_id).first()
            if not task:
                return

            session = db.query(SessionModel).filter(SessionModel.id == task.session_id).first()
            project = db.query(ProjectModel).filter(ProjectModel.id == session.project_id).first()
            
            tool_executor = ToolExecutor(Path(project.path))
            workspace_path = Path(project.path)

            task.status = "Running"
            db.commit()
            await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Running"})

            # Load project memories
            memories = ContextManager.load_project_memory(db, project.id)
            system_prompt = ContextManager.build_system_prompt(project, memories)

            # Reconstruct conversation history
            messages: List[ChatMessage] = [ChatMessage(role="system", content=system_prompt)]
            history = db.query(MessageModel).filter(MessageModel.session_id == session.id).order_by(MessageModel.created_at.asc()).all()
            for msg in history:
                tc_objs = None
                if msg.tool_calls:
                    tc_objs = [ToolCallRequest(**tc) for tc in msg.tool_calls]
                messages.append(ChatMessage(
                    role=msg.role,
                    content=msg.content,
                    tool_call_id=msg.tool_call_id,
                    tool_calls=tc_objs,
                ))

            # Current active provider & model (can be switched mid-task)
            current_provider_name = session.provider or "mock"
            # None lets each real provider use its own default model; only the mock needs a placeholder
            current_model = session.model or ("mock-model" if current_provider_name == "mock" else None)
            if current_provider_name != "mock" and current_model == "mock-model":
                current_model = None

            while task.iteration < task.max_iterations:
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

                # Compact context if necessary
                compacted_messages = ContextManager.compact_context(messages)

                # Get provider instance using Global Fallback Queue if configured, else default chain
                provider = None
                response = None
                errors: List[str] = []

                # Fetch available accounts from global queue
                active_accounts = fallback_queue_manager.get_active_queue(db)

                if active_accounts and current_provider_name != "mock":
                    # Use global priority queue
                    for acc in active_accounts:
                        try:
                            candidate_provider = fallback_queue_manager.create_provider_instance(acc)
                            response = await candidate_provider.chat_complete(
                                messages=compacted_messages,
                                tools=TOOL_DEFINITIONS,
                                model=acc.default_model or current_model,
                            )
                            provider = candidate_provider
                            if acc.provider_name != current_provider_name:
                                await sse_manager.broadcast_event(session.id, "provider_switched", {
                                    "from": current_provider_name,
                                    "to": acc.provider_name,
                                    "account_label": acc.label,
                                    "reason": "Global fallback queue priority execution",
                                })
                                current_provider_name = acc.provider_name
                                session.provider = acc.provider_name
                                db.commit()
                            break
                        except Exception as exc:
                            err_str = str(exc)
                            errors.append(f"{acc.label} ({acc.provider_name}): {err_str}")
                            if isinstance(exc, PermissionError):
                                # Key rejected / not configured: disable until the user edits or re-tests it
                                fallback_queue_manager.mark_error(db, acc.id, err_str)
                                await sse_manager.broadcast_event(session.id, "account_error", {
                                    "account_id": acc.id,
                                    "label": acc.label,
                                    "reason": err_str,
                                })
                                continue
                            # Check if 429 / quota error
                            if "429" in err_str or "quota" in err_str.lower() or "rate limit" in err_str.lower():
                                reset_at = fallback_queue_manager.parse_quota_reset_info(err_str)
                                fallback_queue_manager.mark_rate_limited(db, acc.id, err_str, reset_at)
                                await sse_manager.broadcast_event(session.id, "account_rate_limited", {
                                    "account_id": acc.id,
                                    "label": acc.label,
                                    "reset_at": reset_at.isoformat() if reset_at else None,
                                    "reason": err_str,
                                })
                            continue
                else:
                    # Fallback to standard registry chain
                    if current_provider_name == "mock":
                        fallback_chain = ["mock"]
                    else:
                        fallback_chain = [current_provider_name] + [
                            p for p in DEFAULT_PRIORITY if p not in (current_provider_name, "mock")
                        ]

                    for p_name in fallback_chain:
                        is_primary = p_name == current_provider_name
                        try:
                            provider = provider_registry.get_provider(p_name, db=db)
                            response = await provider.chat_complete(
                                messages=compacted_messages,
                                tools=TOOL_DEFINITIONS,
                                model=current_model if is_primary else None,
                            )
                        except (PermissionError, ValueError) as cfg_err:
                            errors.append(f"{p_name}: {cfg_err}")
                            if is_primary:
                                task.status = "Failed"
                                task.error_message = f"Provider '{p_name}' is not usable: {cfg_err}"[:2000]
                                db.commit()
                                await sse_manager.broadcast_event(session.id, "task_error", {"task_id": task.id, "error": task.error_message})
                                await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Failed", "error": task.error_message})
                                return
                            continue
                        except Exception as exc:
                            errors.append(f"{p_name}: {exc}")
                            continue

                        if not is_primary:
                            await sse_manager.broadcast_event(session.id, "provider_switched", {
                                "from": current_provider_name,
                                "to": p_name,
                                "reason": "Recoverable error fallback",
                            })
                            current_provider_name = p_name
                            current_model = None
                            session.provider = p_name
                            db.commit()
                        break

                if not response:
                    task.status = "Failed"
                    task.error_message = ("All available providers failed: " + " | ".join(errors))[:2000]
                    db.commit()
                    await sse_manager.broadcast_event(session.id, "task_error", {"task_id": task.id, "error": task.error_message})
                    await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Failed", "error": task.error_message})
                    return

                # Record usage
                used_model = current_model or getattr(provider, "default_model", None) or "unknown"
                usage_rec = UsageRecordModel(
                    session_id=session.id,
                    task_id=task.id,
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

                    # Execute tool
                    start_t = time.time()
                    try:
                        tool_result = await tool_executor.execute_tool(tc.name, tc.arguments)
                        dur = time.time() - start_t
                        tool_exec.status = "completed"
                        tool_exec.output = json.dumps(tool_result) if isinstance(tool_result, dict) else str(tool_result)
                        tool_exec.execution_time_seconds = dur
                        db.commit()

                        tool_msg = MessageModel(
                            session_id=session.id,
                            role="tool",
                            content=tool_exec.output,
                            tool_call_id=tc.id,
                        )
                        db.add(tool_msg)
                        db.commit()

                        messages.append(ChatMessage(role="tool", content=tool_exec.output, tool_call_id=tc.id))

                        await sse_manager.broadcast_event(session.id, "tool_completed", {
                            "tool_call_id": tc.id,
                            "tool_name": tc.name,
                            "result": tool_result,
                        })
                    except Exception as err:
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
                modified_files = []
                recent_executions = db.query(ToolExecutionModel).filter(ToolExecutionModel.task_id == task.id).all()
                for te in recent_executions:
                    if te.parameters and isinstance(te.parameters, dict):
                        f = te.parameters.get("filepath")
                        if f and f not in modified_files:
                            modified_files.append(f)

                pending_steps = db.query(TaskStepModel).filter(TaskStepModel.task_id == task.id, TaskStepModel.status == "pending").all()
                completed_steps = db.query(TaskStepModel).filter(TaskStepModel.task_id == task.id, TaskStepModel.status == "completed").all()

                progress_notes = {
                    "main_goal": task.prompt,
                    "current_subtask": f"Iteration {task.iteration}: {response.content[:150] if response.content else 'Executing tool calls'}",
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

            # Max iterations reached
            task.status = "Completed"
            task.result_summary = "Reached maximum iteration limit."
            db.commit()
            await sse_manager.broadcast_event(session.id, "task_status", {"task_id": task.id, "status": "Completed"})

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
            db.close()
