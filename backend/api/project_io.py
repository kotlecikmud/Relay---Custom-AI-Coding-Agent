"""
Project <-> JSON.  Used by the single-project export / import and by the whole-workstation ZIP bundle.

A project payload holds the project's metadata, its sessions (messages, tasks, tool executions, checkpoints, usage) and its
memories. It never holds file contents and never holds API keys.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session as DBSession

from backend.agent.modes import normalize_mode
from backend.database.models import (
    Checkpoint,
    Message,
    Project,
    ProjectMemory,
    Session,
    Task,
    TaskStep,
    ToolExecution,
    UsageRecord,
    get_utc_now,
)

PAYLOAD_VERSION = "1.2"


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def export_project_payload(db: DBSession, proj: Project, *, chats: bool = True, sessions: bool = True,
                           memories: bool = True) -> Dict[str, Any]:
    """
    `chats`    the messages of every session (with attached images / documents)
    `sessions` everything about a session except its messages: provider / model / mode / approval settings, step limits,
               Advanced-mode plan state, tasks (steps, tool executions, checkpoints) and usage
    `memories` the project's memories
    A session is always exported as a shell (title + date) when either `chats` or `sessions` is on, so messages have a home.
    """
    project_data = {
        "name": proj.name,
        "description": proj.description,
        "project_type": proj.project_type,
        "path": proj.path,                       # informational: where it lived on the exporting machine
        "remote_url": proj.remote_url,
        "default_branch": proj.default_branch,
        "detected_frameworks": proj.detected_frameworks,
        "detected_languages": proj.detected_languages,
    }

    sessions_data = []
    session_rows = db.query(Session).filter(Session.project_id == proj.id).order_by(Session.created_at.asc()).all() if (chats or sessions) else []
    for s in session_rows:
        messages_db = db.query(Message).filter(Message.session_id == s.id).order_by(Message.created_at.asc()).all() if chats else []
        messages_data = [
            {
                "role": m.role,
                "content": m.content,
                "tool_call_id": m.tool_call_id,
                "tool_calls": m.tool_calls,
                "images": m.images,
                "documents": m.documents,
                "created_at": _iso(m.created_at),
            }
            for m in messages_db
        ]

        tasks_data = []
        for t in (db.query(Task).filter(Task.session_id == s.id).order_by(Task.created_at.asc()).all() if sessions else []):
            tasks_data.append({
                "prompt": t.prompt,
                "status": t.status,
                "provider": t.provider,
                "model": t.model,
                "iteration": t.iteration,
                "max_iterations": t.max_iterations,
                "plan_summary": t.plan_summary,
                "result_summary": t.result_summary,
                "error_message": t.error_message,
                "created_at": _iso(t.created_at),
                "steps": [
                    {"step_number": st.step_number, "description": st.description, "status": st.status, "result": st.result}
                    for st in (t.steps or [])
                ],
                "tool_executions": [
                    {
                        "tool_call_id": te.tool_call_id,
                        "tool_name": te.tool_name,
                        "parameters": te.parameters,
                        "status": te.status,
                        "requires_approval": te.requires_approval,
                        "approval_prompt": te.approval_prompt,
                        "output": te.output,
                        "error": te.error,
                        "execution_time_seconds": te.execution_time_seconds,
                    }
                    for te in (t.tool_executions or [])
                ],
                "checkpoints": [
                    {"step_number": cp.step_number, "state_snapshot": cp.state_snapshot, "description": cp.description}
                    for cp in (t.checkpoints or [])
                ],
            })

        usage_data = [
            {
                "provider": u.provider,
                "model": u.model,
                "prompt_tokens": u.prompt_tokens,
                "completion_tokens": u.completion_tokens,
                "total_tokens": u.total_tokens,
                "cost_usd": u.cost_usd,
            }
            for u in (db.query(UsageRecord).filter(UsageRecord.session_id == s.id).all() if sessions else [])
        ]

        entry = {"title": s.title, "created_at": _iso(s.created_at), "messages": messages_data}
        if sessions:
            entry.update({
                "provider": s.provider,
                "model": s.model,
                "approval_mode": s.approval_mode,
                "mode": normalize_mode(s.mode),
                "unlimited_steps": s.unlimited_steps,
                "step_limit": s.step_limit,
                "re_state": s.re_state,
                "custom_approval_rules": s.custom_approval_rules,
                "tasks": tasks_data,
                "usage_records": usage_data,
            })
        sessions_data.append(entry)

    memories_data = [
        # "value" is kept so exports from older versions and newer ones can be read by either
        {"key": m.key, "content": m.content, "value": m.content, "category": m.category}
        for m in (db.query(ProjectMemory).filter(ProjectMemory.project_id == proj.id).all() if memories else [])
    ]

    return {
        "version": PAYLOAD_VERSION,
        "exported_at": get_utc_now().isoformat(),
        "project": project_data,
        "sessions": sessions_data,
        "memories": memories_data,
        "contains": {"chats": chats, "sessions": sessions, "memories": memories},
    }


def import_project_payload(
    db: DBSession,
    data: Dict[str, Any],
    local_path: Path,
    *,
    name: Optional[str] = None,
    inspection: Optional[Dict[str, Any]] = None,
) -> Project:
    """Create a project (+ sessions, tasks, memories) from a payload. The caller commits."""
    pdata = data.get("project")
    if not pdata:
        raise ValueError("Invalid export data: missing project metadata")
    inspection = inspection or {}

    new_proj = Project(
        name=name or pdata.get("name") or local_path.name,
        description=pdata.get("description"),
        project_type=pdata.get("project_type", "local"),
        path=str(local_path),
        remote_url=pdata.get("remote_url"),
        default_branch=inspection.get("branch") or pdata.get("default_branch") or "main",
        detected_frameworks=inspection.get("frameworks", []) or pdata.get("detected_frameworks", []),
        detected_languages=inspection.get("languages", []) or pdata.get("detected_languages", []),
    )
    db.add(new_proj)
    db.flush()

    for sdata in data.get("sessions", []):
        new_session = Session(
            project_id=new_proj.id,
            title=sdata.get("title", "Imported Session"),
            provider=sdata.get("provider", "mock"),
            model=sdata.get("model", "mock-model"),
            approval_mode=sdata.get("approval_mode", "Supervised"),
            mode=normalize_mode(sdata.get("mode")),
            unlimited_steps=bool(sdata.get("unlimited_steps", False)),
            step_limit=sdata.get("step_limit") or None,
            re_state=sdata.get("re_state"),
            custom_approval_rules=sdata.get("custom_approval_rules", {}),
        )
        created = _parse_dt(sdata.get("created_at"))
        if created:
            new_session.created_at = created
        db.add(new_session)
        db.flush()

        for mdata in sdata.get("messages", []):
            msg = Message(
                session_id=new_session.id,
                role=mdata.get("role", "user"),
                content=mdata.get("content", ""),
                tool_call_id=mdata.get("tool_call_id"),
                tool_calls=mdata.get("tool_calls"),
                images=mdata.get("images"),
                documents=mdata.get("documents"),
            )
            created_at = _parse_dt(mdata.get("created_at"))
            if created_at:
                msg.created_at = created_at      # keeps the conversation order
            db.add(msg)

        for tdata in sdata.get("tasks", []):
            task = Task(
                session_id=new_session.id,
                prompt=tdata.get("prompt", ""),
                status=tdata.get("status", "Pending"),
                provider=tdata.get("provider", "mock"),
                model=tdata.get("model", "mock-model"),
                iteration=tdata.get("iteration", 0),
                max_iterations=tdata.get("max_iterations", 60),
                plan_summary=tdata.get("plan_summary"),
                result_summary=tdata.get("result_summary"),
                error_message=tdata.get("error_message"),
            )
            task_created = _parse_dt(tdata.get("created_at"))
            if task_created:
                task.created_at = task_created
            # A task that was running when it was exported is not running here
            if task.status in ("Running", "Created", "Planning", "Awaiting approval", "Awaiting plan approval",
                               "Switching provider", "Paused", "Validating"):
                task.status = "Cancelled"
            db.add(task)
            db.flush()

            for stdata in tdata.get("steps", []):
                db.add(TaskStep(
                    task_id=task.id,
                    step_number=stdata.get("step_number", 1),
                    description=stdata.get("description", ""),
                    status=stdata.get("status", "pending"),
                    result=stdata.get("result"),
                ))
            for tedata in tdata.get("tool_executions", []):
                db.add(ToolExecution(
                    task_id=task.id,
                    tool_call_id=tedata.get("tool_call_id", ""),
                    tool_name=tedata.get("tool_name", ""),
                    parameters=tedata.get("parameters", {}),
                    status=tedata.get("status", "completed"),
                    requires_approval=tedata.get("requires_approval", False),
                    approval_prompt=tedata.get("approval_prompt"),
                    output=tedata.get("output"),
                    error=tedata.get("error"),
                    execution_time_seconds=tedata.get("execution_time_seconds") or 0.0,
                ))
            for cpdata in tdata.get("checkpoints", []):
                db.add(Checkpoint(
                    task_id=task.id,
                    step_number=cpdata.get("step_number", 1),
                    state_snapshot=cpdata.get("state_snapshot", {}),
                    description=cpdata.get("description", ""),
                ))

        for udata in sdata.get("usage_records", []):
            db.add(UsageRecord(
                session_id=new_session.id,
                provider=udata.get("provider", "mock"),
                model=udata.get("model", "mock-model"),
                prompt_tokens=udata.get("prompt_tokens", 0),
                completion_tokens=udata.get("completion_tokens", 0),
                total_tokens=udata.get("total_tokens", 0) or (udata.get("prompt_tokens", 0) + udata.get("completion_tokens", 0)),
                cost_usd=udata.get("cost_usd", 0.0),
            ))

    for memdata in data.get("memories", []):
        content = memdata.get("content")
        if content is None:
            content = memdata.get("value", "")
        db.add(ProjectMemory(
            project_id=new_proj.id,
            key=memdata.get("key", ""),
            content=content,
            category=memdata.get("category", "general"),
        ))
    return new_proj
