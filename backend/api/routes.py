from pathlib import Path
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.orm import Session as DBSession

from backend.database.models import (
    get_db,
    SessionLocal,
    Project,
    Session,
    Message,
    Task,
    UsageRecord,
    TaskStep,
    ToolExecution,
    Checkpoint,
    ProjectMemory,
    get_utc_now,
)
from backend.api.schemas import (
    ProjectCreateRequest,
    ProjectImportRequest,
    SessionCreateRequest,
    SessionUpdateRequest,
    MessageSendRequest,
    TaskApprovalRequest,
    PlanDecisionRequest,
    GhidraConfigRequest,
    ReaConfigRequest,
    FileSaveRequest,
    GitCommitRequest,
    GitBranchRequest,
    GitPushRequest,
    WorkspaceDirUpdateRequest,
    AgentPromptUpdateRequest,
    AgentPromptResetRequest,
    ProviderAccountCreateRequest,
    ProviderAccountUpdateRequest,
    FallbackQueueReorderRequest,
    GeminiDiscoverRequest,
    GroqDiscoverRequest,
)
from backend.context.project_detector import ProjectDetector
from backend.context.manager import AgentPromptSettings, PROMPT_SECTION_DEFAULTS
from backend.vcs.manager import GitManager
from backend.security.manager import security_manager
from backend.tools.filesystem import FilesystemTools
from backend.tools.terminal import TerminalRunner
from backend.agent.manager import agent_manager
from backend.agent.images import ImageError, normalize_images
from backend.api.sse import sse_manager
from backend.config.settings import settings
from backend.config.workspace_manager import workspace_manager
from backend.providers.fallback_queue import fallback_queue_manager
from backend.providers.gemini_models import (
    KNOWN_GEMINI_MODELS,
    VERIFIED_ON as GEMINI_MODELS_VERIFIED_ON,
    discover_text_models,
    annotate as annotate_gemini_models,
)
from backend.providers import groq_models
from backend.database.models import ProviderAccount
from backend.providers import model_catalog
from datetime import datetime, timedelta, timezone
from sqlalchemy import and_, or_
import shutil
import uuid
import asyncio

router = APIRouter(prefix="/api")

# --- Projects ---
@router.get("/projects")
def list_projects(db: DBSession = Depends(get_db)):
    projects = db.query(Project).order_by(Project.created_at.desc()).all()
    return projects

def _index_project_in_background(project_id: str, path: str) -> None:
    """Build the persistent repo index right after a project is created/imported so its first session is instant."""
    from backend.context.repo_index import RepoIndexStore
    bg_db = SessionLocal()
    try:
        RepoIndexStore.refresh_sync(bg_db, project_id, Path(path))
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Background indexing failed for project %s", project_id)
    finally:
        bg_db.close()


@router.post("/projects")
def create_project(req: ProjectCreateRequest, background: BackgroundTasks, db: DBSession = Depends(get_db)):
    workspaces_base = workspace_manager.get_workspaces_dir(db)
    creation_type = req.creation_type or ("clone" if req.remote_url else "import" if req.path else "empty")

    if creation_type == "clone" or req.remote_url:
        if not req.remote_url:
            raise HTTPException(status_code=400, detail="Repository URL is required for cloning.")
        proj_id = str(uuid.uuid4())
        dest_dir = workspaces_base / proj_id
        clone_info = GitManager.clone(req.remote_url, dest_dir, branch=req.branch, token=req.auth_token)
        inspection = ProjectDetector.inspect_directory(dest_dir)
        proj = Project(
            id=proj_id,
            name=req.name or Path(req.remote_url).stem,
            project_type="remote",
            path=str(dest_dir),
            remote_url=req.remote_url,
            default_branch=clone_info.get("branch", "main"),
            detected_frameworks=inspection.get("frameworks", []),
            detected_languages=inspection.get("languages", []),
        )
    elif creation_type == "empty":
        proj_id = str(uuid.uuid4())
        clean_name = "".join(c for c in (req.name or "new-project") if c.isalnum() or c in ("-", "_")).strip()
        if not clean_name:
            clean_name = "project"
        dest_dir = workspaces_base / f"{clean_name}_{proj_id[:8]}"
        dest_dir.mkdir(parents=True, exist_ok=True)
        # Create a default README.md in new empty project
        readme_file = dest_dir / "README.md"
        if not readme_file.exists():
            readme_file.write_text(f"# {req.name or 'New Project'}\n\nCreated with AI Coding Workstation.\n", encoding="utf-8")

        inspection = ProjectDetector.inspect_directory(dest_dir)
        proj = Project(
            id=proj_id,
            name=req.name or "New Project",
            project_type="local",
            path=str(dest_dir),
            default_branch=inspection.get("branch", "main"),
            detected_frameworks=inspection.get("frameworks", []),
            detected_languages=inspection.get("languages", []),
        )
    else: # import existing directory
        if not req.path:
            raise HTTPException(status_code=400, detail="Path is required for local project.")
        local_path = Path(req.path).resolve()
        if not local_path.exists() or not local_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Directory not found: {req.path}")
        
        inspection = ProjectDetector.inspect_directory(local_path)
        proj = Project(
            name=req.name or local_path.name,
            project_type="local",
            path=str(local_path),
            default_branch=inspection.get("branch", "main"),
            detected_frameworks=inspection.get("frameworks", []),
            detected_languages=inspection.get("languages", []),
        )

    db.add(proj)
    db.commit()
    db.refresh(proj)
    background.add_task(_index_project_in_background, proj.id, proj.path)
    return proj

@router.get("/projects/{project_id}/index")
def get_repo_index(project_id: str, db: DBSession = Depends(get_db)):
    """Status of the stored repository index (what the agent already knows about this project)."""
    from backend.context.repo_index import RepoIndexStore
    if not db.query(Project).filter(Project.id == project_id).first():
        raise HTTPException(status_code=404, detail="Project not found")
    return RepoIndexStore.summary(db, project_id)

@router.post("/projects/{project_id}/index/rebuild")
def rebuild_repo_index(project_id: str, db: DBSession = Depends(get_db)):
    """Throw the stored index away and rescan from scratch (normally never needed: it refreshes itself)."""
    from backend.context.repo_index import RepoIndexStore
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    path = Path(proj.path)
    if not path.is_dir():
        raise HTTPException(status_code=400, detail=f"Project directory not found: {proj.path}")
    _, info = RepoIndexStore.refresh_sync(db, project_id, path, force=True)
    return {**RepoIndexStore.summary(db, project_id), "message": info["message"]}

@router.delete("/projects/{project_id}")
def delete_project(project_id: str, delete_files: bool = Query(False), db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")

    target_path = Path(proj.path).resolve()
    # Remove from database (cascades to sessions, messages, tasks, memories)
    db.delete(proj)
    db.commit()

    files_deleted = False
    if delete_files:
        if target_path.exists() and target_path.is_dir():
            # Safety check: do not allow deleting root or base directory
            if target_path != settings.base_dir.resolve() and target_path != Path("/").resolve():
                shutil.rmtree(target_path, ignore_errors=True)
                files_deleted = True

    return {"status": "ok", "deleted_id": project_id, "files_deleted": files_deleted}

@router.get("/projects/{project_id}")
def get_project(project_id: str, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    inspection = ProjectDetector.inspect_directory(Path(proj.path))
    return {
        "project": proj,
        "inspection": inspection,
    }


@router.get("/projects/{project_id}/export")
def export_project(project_id: str, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")

    project_data = {
        "name": proj.name,
        "description": proj.description,
        "project_type": proj.project_type,
        "remote_url": proj.remote_url,
        "default_branch": proj.default_branch,
        "detected_frameworks": proj.detected_frameworks,
        "detected_languages": proj.detected_languages,
    }

    sessions_db = db.query(Session).filter(Session.project_id == project_id).all()
    sessions_data = []
    for s in sessions_db:
        messages_db = db.query(Message).filter(Message.session_id == s.id).order_by(Message.created_at.asc()).all()
        messages_data = [
            {
                "role": m.role,
                "content": m.content,
                "tool_call_id": m.tool_call_id,
                "tool_calls": m.tool_calls,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in messages_db
        ]

        tasks_db = db.query(Task).filter(Task.session_id == s.id).order_by(Task.created_at.asc()).all()
        tasks_data = []
        for t in tasks_db:
            steps_data = [
                {
                    "step_number": st.step_number,
                    "description": st.description,
                    "status": st.status,
                    "result": st.result,
                }
                for st in (t.steps or [])
            ]
            tools_data = [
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
            ]
            checkpoints_data = [
                {
                    "step_number": cp.step_number,
                    "state_snapshot": cp.state_snapshot,
                    "description": cp.description,
                }
                for cp in (t.checkpoints or [])
            ]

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
                "created_at": t.created_at.isoformat() if t.created_at else None,
                "steps": steps_data,
                "tool_executions": tools_data,
                "checkpoints": checkpoints_data,
            })

        usage_db = db.query(UsageRecord).filter(UsageRecord.session_id == s.id).all()
        usage_data = [
            {
                "provider": u.provider,
                "model": u.model,
                "prompt_tokens": u.prompt_tokens,
                "completion_tokens": u.completion_tokens,
                "cost_usd": u.cost_usd,
            }
            for u in usage_db
        ]

        sessions_data.append({
            "title": s.title,
            "provider": s.provider,
            "model": s.model,
            "approval_mode": s.approval_mode,
            "mode": s.mode,
            "unlimited_steps": s.unlimited_steps,
            "re_state": s.re_state,
            "custom_approval_rules": s.custom_approval_rules,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "messages": messages_data,
            "tasks": tasks_data,
            "usage_records": usage_data,
        })

    memories_db = db.query(ProjectMemory).filter(ProjectMemory.project_id == project_id).all()
    memories_data = [
        {
            "key": mem.key,
            "value": mem.value,
            "category": mem.category,
        }
        for mem in memories_db
    ]

    return {
        "version": "1.0",
        "exported_at": get_utc_now().isoformat(),
        "project": project_data,
        "sessions": sessions_data,
        "memories": memories_data,
    }


@router.post("/projects/import")
def import_project(req: ProjectImportRequest, background: BackgroundTasks, db: DBSession = Depends(get_db)):
    data = req.export_data or {}
    pdata = data.get("project")
    if not pdata:
        raise HTTPException(status_code=400, detail="Invalid export data: missing project metadata")

    local_path = Path(req.path).resolve()
    if not local_path.exists() or not local_path.is_dir():
        raise HTTPException(status_code=400, detail=f"Working directory path not found or not a directory: {req.path}")

    inspection = ProjectDetector.inspect_directory(local_path)
    proj_name = req.name or pdata.get("name") or local_path.name

    new_proj = Project(
        name=proj_name,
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
            mode=sdata.get("mode", "standard"),
            unlimited_steps=bool(sdata.get("unlimited_steps", False)),
            re_state=sdata.get("re_state"),
            custom_approval_rules=sdata.get("custom_approval_rules", {}),
        )
        db.add(new_session)
        db.flush()

        for mdata in sdata.get("messages", []):
            msg = Message(
                session_id=new_session.id,
                role=mdata.get("role", "user"),
                content=mdata.get("content", ""),
                tool_call_id=mdata.get("tool_call_id"),
                tool_calls=mdata.get("tool_calls"),
            )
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
            db.add(task)
            db.flush()

            for stdata in tdata.get("steps", []):
                step = TaskStep(
                    task_id=task.id,
                    step_number=stdata.get("step_number", 1),
                    description=stdata.get("description", ""),
                    status=stdata.get("status", "pending"),
                    result=stdata.get("result"),
                )
                db.add(step)

            for tedata in tdata.get("tool_executions", []):
                texec = ToolExecution(
                    task_id=task.id,
                    tool_call_id=tedata.get("tool_call_id", ""),
                    tool_name=tedata.get("tool_name", ""),
                    parameters=tedata.get("parameters", {}),
                    status=tedata.get("status", "pending"),
                    requires_approval=tedata.get("requires_approval", False),
                    approval_prompt=tedata.get("approval_prompt"),
                    output=tedata.get("output"),
                    error=tedata.get("error"),
                    execution_time_seconds=tedata.get("execution_time_seconds"),
                )
                db.add(texec)

            for cpdata in tdata.get("checkpoints", []):
                cp = Checkpoint(
                    task_id=task.id,
                    step_number=cpdata.get("step_number", 1),
                    state_snapshot=cpdata.get("state_snapshot", {}),
                    description=cpdata.get("description", ""),
                )
                db.add(cp)

        for udata in sdata.get("usage_records", []):
            urec = UsageRecord(
                session_id=new_session.id,
                provider=udata.get("provider", "mock"),
                model=udata.get("model", "mock-model"),
                prompt_tokens=udata.get("prompt_tokens", 0),
                completion_tokens=udata.get("completion_tokens", 0),
                cost_usd=udata.get("cost_usd", 0.0),
            )
            db.add(urec)

    for memdata in data.get("memories", []):
        mem = ProjectMemory(
            project_id=new_proj.id,
            key=memdata.get("key", ""),
            value=memdata.get("value", ""),
            category=memdata.get("category", "general"),
        )
        db.add(mem)

    db.commit()
    db.refresh(new_proj)

    background.add_task(_index_project_in_background, new_proj.id, new_proj.path)

    return {
        "project": new_proj,
        "inspection": inspection,
    }

# --- Sessions ---
VALID_MODES = ("standard", "reverse_engineering")


def _session_mode_fields(req) -> dict:
    """mode + unlimited_steps for a new session. Reverse engineering is a long-running job, so it defaults to no step limit."""
    mode = (req.mode or "standard").lower()
    if mode not in VALID_MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {', '.join(VALID_MODES)}")
    unlimited = req.unlimited_steps if req.unlimited_steps is not None else (mode == "reverse_engineering")
    return {"mode": mode, "unlimited_steps": bool(unlimited)}


@router.get("/projects/{project_id}/sessions")
def list_sessions(project_id: str, db: DBSession = Depends(get_db)):
    sessions = db.query(Session).filter(Session.project_id == project_id).order_by(Session.created_at.desc()).all()
    return sessions

@router.post("/projects/{project_id}/sessions")
def create_project_session(project_id: str, req: SessionCreateRequest, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    session = Session(
        project_id=project_id,
        title=req.title or "Main Session",
        provider=req.provider or "mock",
        model=req.model or "mock-model",
        approval_mode=req.approval_mode or "Supervised",
        **_session_mode_fields(req),
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session

@router.post("/sessions")
def create_session(req: SessionCreateRequest, db: DBSession = Depends(get_db)):
    proj_id = req.project_id
    if not proj_id:
        raise HTTPException(status_code=400, detail="project_id is required")
    proj = db.query(Project).filter(Project.id == proj_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    session = Session(
        project_id=proj_id,
        title=req.title or "Main Session",
        provider=req.provider or "mock",
        model=req.model or "mock-model",
        approval_mode=req.approval_mode or "Supervised",
        **_session_mode_fields(req),
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session

@router.delete("/sessions/{session_id}")
def delete_session(session_id: str, db: DBSession = Depends(get_db)):
    session = db.query(Session).filter(Session.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    db.delete(session)
    db.commit()
    return {"status": "ok", "deleted_id": session_id}

@router.delete("/projects/{project_id}/sessions/{session_id}")
def delete_project_session(project_id: str, session_id: str, db: DBSession = Depends(get_db)):
    session = db.query(Session).filter(Session.id == session_id, Session.project_id == project_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    db.delete(session)
    db.commit()
    return {"status": "ok", "deleted_id": session_id}

@router.get("/sessions/{session_id}")
def get_session(session_id: str, db: DBSession = Depends(get_db)):
    session = db.query(Session).filter(Session.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    messages = db.query(Message).filter(Message.session_id == session_id).order_by(Message.created_at.asc()).all()
    tasks = db.query(Task).filter(Task.session_id == session_id).order_by(Task.created_at.desc()).all()
    usage = db.query(UsageRecord).filter(UsageRecord.session_id == session_id).all()

    return {
        "session": session,
        "messages": messages,
        "tasks": tasks,
        "usage": usage,
    }

@router.patch("/sessions/{session_id}")
def update_session(session_id: str, req: SessionUpdateRequest, db: DBSession = Depends(get_db)):
    session = db.query(Session).filter(Session.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if req.title is not None:
        session.title = req.title
    if req.provider is not None:
        session.provider = req.provider
    if req.model is not None:
        session.model = req.model
    if req.approval_mode is not None:
        session.approval_mode = req.approval_mode
    if req.mode is not None:
        if req.mode.lower() not in VALID_MODES:
            raise HTTPException(status_code=400, detail=f"mode must be one of {', '.join(VALID_MODES)}")
        session.mode = req.mode.lower()
    if req.unlimited_steps is not None:
        session.unlimited_steps = bool(req.unlimited_steps)
        # A task that is already running notices the change at its next step (the loop re-reads the session each step).
    db.commit()
    db.refresh(session)
    return session

# --- Checkpoints & Task Notes ---
@router.get("/tasks/{task_id}/checkpoints")
def get_task_checkpoints(task_id: str, db: DBSession = Depends(get_db)):
    from backend.database.models import Checkpoint
    checkpoints = db.query(Checkpoint).filter(Checkpoint.task_id == task_id).order_by(Checkpoint.step_number.desc()).all()
    return checkpoints

# --- Messages & Tasks ---
@router.post("/sessions/{session_id}/messages")
async def post_message(session_id: str, req: MessageSendRequest, db: DBSession = Depends(get_db)):
    session = db.query(Session).filter(Session.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        images = normalize_images(req.images)
    except ImageError as err:
        raise HTTPException(status_code=400, detail=str(err))
    content = (req.content or "").strip()
    if not content and not images:
        raise HTTPException(status_code=400, detail="Write a message or attach an image.")
    if not content:
        content = "Please look at the attached image(s) and use them as a reference."

    user_msg = Message(session_id=session.id, role="user", content=content, images=images or None)
    db.add(user_msg)
    db.commit()

    # Create task & start agent loop
    task = Task(session_id=session.id, prompt=content, status="Created")
    db.add(task)
    db.commit()
    db.refresh(task)

    agent_manager.start_task(task.id)

    return {"message": user_msg, "task": task}

@router.post("/tasks/{task_id}/approval")
def handle_approval(task_id: str, req: TaskApprovalRequest):
    loop = agent_manager.get_loop(task_id)
    if not loop:
        raise HTTPException(status_code=404, detail="Active agent loop for task not found")
    loop.submit_approval(req.decision)
    return {"status": "ok", "decision": req.decision}

@router.post("/tasks/{task_id}/plan")
def handle_plan_decision(task_id: str, req: PlanDecisionRequest):
    """Reverse-engineering mode: approve (optionally with edited steps), request a revision with comments, or cancel."""
    if req.decision not in ("approved", "revise", "cancelled"):
        raise HTTPException(status_code=400, detail="decision must be approved, revise or cancelled")
    loop = agent_manager.get_loop(task_id)
    if not loop:
        raise HTTPException(status_code=404, detail="No active agent loop for this task")
    if not loop.submit_plan_decision(req.decision, req.comments or "", req.steps):
        raise HTTPException(status_code=409, detail="The task is not waiting for a plan decision")
    return {"status": "ok", "decision": req.decision}


_FINISHED_STATUSES = ("Completed", "Failed", "Cancelled")


async def _set_task_status(db: DBSession, task_id: str, status: str, only_from=None) -> Optional[Task]:
    """Write the new status and tell every open browser tab at once, without waiting for the agent loop to notice."""
    task = db.query(Task).filter(Task.id == task_id).first()
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status in _FINISHED_STATUSES or (only_from is not None and task.status not in only_from):
        return task
    task.status = status
    db.commit()
    await sse_manager.broadcast_event(task.session_id, "task_status", {"task_id": task.id, "status": status})
    if status in ("Cancelled", "Paused"):
        await sse_manager.broadcast_event(task.session_id, "progress", {"task_id": task.id, "phase": "idle", "text": ""})
    return task


@router.post("/tasks/{task_id}/pause")
async def pause_task(task_id: str, db: DBSession = Depends(get_db)):
    loop = agent_manager.get_loop(task_id)
    if loop:
        loop.pause()
    await _set_task_status(db, task_id, "Paused", only_from=("Running", "Created", "Planning", "Switching provider", "Paused"))
    return {"status": "paused"}

@router.post("/tasks/{task_id}/resume")
async def resume_task(task_id: str, db: DBSession = Depends(get_db)):
    loop = agent_manager.get_loop(task_id)
    if loop:
        loop.resume()
        await _set_task_status(db, task_id, "Running", only_from=("Paused",))
        return {"status": "resumed"}
    raise HTTPException(status_code=409, detail="This task is no longer running, so it cannot be resumed. Send the instruction again.")

@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, db: DBSession = Depends(get_db)):
    agent_manager.cancel(task_id)
    await _set_task_status(db, task_id, "Cancelled")
    return {"status": "cancelled"}

# --- Filesystem & Editor ---
@router.get("/projects/{project_id}/files")
def list_project_files(project_id: str, subpath: str = ".", db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    fs = FilesystemTools(Path(proj.path))
    return fs.list_dir(subpath=subpath)

@router.get("/projects/{project_id}/file")
def read_project_file(project_id: str, filepath: str, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    fs = FilesystemTools(Path(proj.path))
    return fs.read_file(filepath=filepath, max_lines=10_000_000)

@router.post("/projects/{project_id}/file")
def save_project_file(project_id: str, req: FileSaveRequest, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    fs = FilesystemTools(Path(proj.path))
    return fs.write_file(filepath=req.filepath, content=req.content)

# --- Git Operations ---
@router.get("/projects/{project_id}/git/status")
def get_git_status(project_id: str, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return GitManager.get_status(Path(proj.path))

@router.get("/projects/{project_id}/git/diff")
def get_git_diff(project_id: str, cached: bool = False, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"diff": GitManager.get_diff(Path(proj.path), cached=cached)}

@router.get("/projects/{project_id}/git/file")
def get_git_file(project_id: str, filepath: str, db: DBSession = Depends(get_db)):
    """A file as committed (HEAD) next to the file on disk - what the Git tab opens in the diff view."""
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    try:
        return GitManager.get_file_versions(Path(proj.path), filepath)
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

@router.get("/projects/{project_id}/git/log")
def get_git_log(project_id: str, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return GitManager.get_log(Path(proj.path))

@router.post("/projects/{project_id}/git/commit")
def commit_git(project_id: str, req: GitCommitRequest, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return GitManager.commit(Path(proj.path), message=req.message)

@router.post("/projects/{project_id}/git/branch")
def switch_branch(project_id: str, req: GitBranchRequest, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return GitManager.checkout_branch(Path(proj.path), req.branch, create_new=req.create_new)

@router.post("/projects/{project_id}/git/push")
def push_git(project_id: str, req: GitPushRequest, db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return GitManager.push(Path(proj.path), branch=req.branch)

# --- Terminal Command Execution ---
@router.post("/projects/{project_id}/terminal")
async def run_terminal(project_id: str, command: str = Query(...), db: DBSession = Depends(get_db)):
    proj = db.query(Project).filter(Project.id == project_id).first()
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    runner = TerminalRunner(Path(proj.path))
    return await runner.run_command(command)

# --- Workspaces Directory Settings & Migration ---
@router.get("/settings/workspaces-dir")
def get_workspaces_dir_setting(db: DBSession = Depends(get_db)):
    current_dir = workspace_manager.get_workspaces_dir(db)
    migration_status = workspace_manager.get_migration_status()
    return {
        "current_path": str(current_dir),
        "migration": migration_status,
    }

@router.post("/settings/workspaces-dir")
async def update_workspaces_dir(req: WorkspaceDirUpdateRequest, db: DBSession = Depends(get_db)):
    old_dir = workspace_manager.get_workspaces_dir(db)
    new_dir = Path(req.new_path).resolve()

    # Update setting in DB
    workspace_manager.set_workspaces_dir(db, new_dir)

    if req.migrate_files and old_dir != new_dir:
        # Start background migration task
        asyncio.create_task(workspace_manager.migrate_workspaces(SessionLocal, old_dir, new_dir))

    return {
        "status": "ok",
        "new_path": str(new_dir),
        "migrating": req.migrate_files and old_dir != new_dir,
    }

# --- Agent system prompt & rules ---
def _agent_prompt_payload(db: DBSession) -> dict:
    overrides = AgentPromptSettings.get_overrides(db)
    effective = AgentPromptSettings.get_effective(db)
    return {
        "sections": effective,
        "defaults": dict(PROMPT_SECTION_DEFAULTS),
        "customized": {sec: sec in overrides for sec in PROMPT_SECTION_DEFAULTS},
    }

@router.get("/settings/agent-prompt")
def get_agent_prompt(db: DBSession = Depends(get_db)):
    return _agent_prompt_payload(db)

@router.put("/settings/agent-prompt")
def update_agent_prompt(req: AgentPromptUpdateRequest, db: DBSession = Depends(get_db)):
    try:
        AgentPromptSettings.save(db, req.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _agent_prompt_payload(db)

@router.post("/settings/agent-prompt/reset")
def reset_agent_prompt(req: AgentPromptResetRequest, db: DBSession = Depends(get_db)):
    if req.sections:
        unknown = [s for s in req.sections if s not in PROMPT_SECTION_DEFAULTS]
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown sections: {', '.join(unknown)}")
    AgentPromptSettings.reset(db, req.sections)
    return _agent_prompt_payload(db)

@router.get("/settings/workspaces-dir/migration")
def get_migration_status():
    return workspace_manager.get_migration_status()

@router.post("/settings/workspaces-dir/cancel-migration")
def cancel_migration():
    workspace_manager.cancel_migration()
    return {"status": "cancel_requested"}

# --- Global Fallback Queue & Provider Accounts ---
def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _usage_filter(acc: ProviderAccount, accounts: list):
    """Usage rows that belong to one API key. Rows from before per-key tracking have no account_id; they are only
    attributed to a key when it is the single key of its provider (otherwise we cannot know whose they were)."""
    mine = UsageRecord.account_id == acc.id
    sole = sum(1 for a in accounts if a.provider_name == acc.provider_name) == 1
    if sole:
        return or_(mine, and_(UsageRecord.account_id.is_(None), UsageRecord.provider == acc.provider_name))
    return mine


def _limit_percent(acc: ProviderAccount):
    """
    How much of this key's real limit is used, or (None, None) when the provider told us nothing usable.
    Never invented: it comes from the provider's own x-ratelimit-* headers (Groq, OpenAI) or from a limit that was hit.
    """
    now = datetime.now(timezone.utc)
    if acc.status == "rate_limited" and acc.reset_at:
        return 100, "limit reached - waiting for reset"
    info = acc.limits_info or {}
    try:
        captured = _aware(datetime.fromisoformat(info["captured_at"]))
    except Exception:
        return None, None
    age = (now - captured).total_seconds()
    windows = info.get("windows") or {}
    best, basis = None, None
    for kind, noun in (("requests", "requests"), ("tokens", "tokens")):
        w = info.get(kind) or {}
        limit, remaining = w.get("limit"), w.get("remaining")
        if not limit or remaining is None:
            continue
        window = windows.get(kind) or ("minute" if kind == "tokens" else None)
        if window == "minute" and age > 70:      # a per-minute window refills: an old snapshot says nothing about now
            continue
        if window == "day" and age > 86400:
            continue
        pct = max(0, min(100, round(100 * (1 - remaining / limit))))
        if best is None or pct > best:
            best = pct
            used = int(limit - remaining)
            per = f" per {window}" if window else ""
            basis = f"{noun}{per}: {used:,} of {int(limit):,} used"
    return best, basis


def _account_stats(db: DBSession, acc: ProviderAccount, accounts: list) -> dict:
    rows = db.query(
        UsageRecord.model, UsageRecord.prompt_tokens, UsageRecord.completion_tokens,
        UsageRecord.total_tokens, UsageRecord.created_at,
    ).filter(_usage_filter(acc, accounts)).all()
    day_ago = datetime.now(timezone.utc) - timedelta(hours=24)
    prompt = completion = total = last_24h = 0
    last_used = None
    per_model: dict = {}
    for model, p_tok, c_tok, t_tok, created in rows:
        tokens = max((p_tok or 0) + (c_tok or 0), t_tok or 0)
        prompt += p_tok or 0
        completion += c_tok or 0
        total += tokens
        created = _aware(created)
        if created and created >= day_ago:
            last_24h += tokens
        if created and (last_used is None or created > last_used):
            last_used = created
        m = per_model.setdefault(model, {"model": model, "tokens": 0, "requests": 0})
        m["tokens"] += tokens
        m["requests"] += 1
    percent, basis = _limit_percent(acc)
    return {
        "tokens_used": total,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "requests": len(rows),
        "tokens_24h": last_24h,
        "last_used_at": last_used.isoformat() if last_used else None,
        "models_used": sorted(per_model.values(), key=lambda m: -m["tokens"]),
        "limits": acc.limits_info or None,
        "request_token_limit": fallback_queue_manager.get_request_limit(acc.id, acc.default_model),
        "quota_used_percent": percent,     # None = unknown (no limit info from the provider yet)
        "quota_basis": basis,
    }


@router.get("/settings/fallback-queue")
def get_fallback_queue(db: DBSession = Depends(get_db)):
    accounts = fallback_queue_manager.get_accounts(db)
    result = []
    for acc in accounts:
        result.append({
            "id": acc.id,
            "provider_name": acc.provider_name,
            "label": acc.label,
            "has_key": bool(acc.encrypted_api_key),
            "base_url": acc.base_url,
            "default_model": acc.default_model,
            "priority_order": acc.priority_order,
            "enabled": acc.enabled,
            "status": acc.status,
            "rate_limit_reason": acc.rate_limit_reason,
            "reset_at": acc.reset_at.isoformat() if acc.reset_at else None,
            "rate_limit_delay_seconds": acc.rate_limit_delay_seconds or 2.0,
            "rate_limit_delay_manual": bool(acc.rate_limit_delay_manual),
            **_account_stats(db, acc, accounts),
        })
    return result

@router.get("/settings/fallback-queue/accounts/{account_id}/models")
async def get_account_models(account_id: str, refresh: bool = Query(False), db: DBSession = Depends(get_db)):
    """Every model ID this one API key can use (live from the provider), plus how many tokens this key spent on each."""
    acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    api_key = None
    if acc.encrypted_api_key:
        try:
            api_key = security_manager.decrypt_secret(acc.encrypted_api_key)
        except Exception:
            raise HTTPException(status_code=400, detail="Could not decrypt the saved key; re-enter it.")
    try:
        listing = await model_catalog.list_models(acc.id, acc.provider_name, api_key, acc.base_url, refresh=refresh)
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    accounts = fallback_queue_manager.get_accounts(db, refresh_availability=False)
    usage = {m["model"]: m for m in _account_stats(db, acc, accounts)["models_used"]}
    models = [{**m, "tokens_used": usage.get(m["id"], {}).get("tokens", 0), "requests": usage.get(m["id"], {}).get("requests", 0)} for m in listing["models"]]
    return {
        "account_id": acc.id,
        "provider_name": acc.provider_name,
        "current_model": acc.default_model,
        "cached": listing["cached"],
        "fetched_at": datetime.fromtimestamp(listing["fetched_at"], timezone.utc).isoformat(),
        "models": models,
    }

def _verification_payload(result: dict) -> dict:
    return {
        "verified": bool(result.get("ok")),
        "verified_model": result.get("model"),
        "verification_reply": result.get("reply"),
        "verification_error": result.get("error"),
        "verification_note": result.get("note"),
    }

@router.post("/settings/fallback-queue/accounts")
async def create_fallback_account(req: ProviderAccountCreateRequest, db: DBSession = Depends(get_db)):
    encrypted_key = security_manager.encrypt_secret(req.api_key.strip()) if req.api_key else None
    count = db.query(ProviderAccount).count()

    # Default model fallback if not provided. Gemini is left empty on purpose: verification
    # then finds a model that really works for this key and stores it.
    default_model = (req.default_model or "").strip() or None
    if not default_model:
        provider_lower = req.provider_name.lower()
        if provider_lower == "openai":
            default_model = "gpt-4o"
        elif provider_lower == "anthropic":
            default_model = "claude-3-5-sonnet-20241022"
        # groq: left empty on purpose, like Gemini - verification picks a model this key can really use
        elif provider_lower in ("ollama", "local_qwen"):
            default_model = "qwen2.5-coder:latest"
        elif provider_lower == "vllm":
            default_model = "Qwen/Qwen2.5-Coder-7B-Instruct"
        elif provider_lower == "lmstudio":
            default_model = "qwen2.5-coder-7b-instruct"
        elif provider_lower == "mock":
            default_model = "mock-model"

    acc = ProviderAccount(
        provider_name=req.provider_name,
        label=req.label,
        encrypted_api_key=encrypted_key,
        base_url=req.base_url or None,
        default_model=default_model,
        priority_order=req.priority_order if req.priority_order is not None else count,
        enabled=req.enabled,
        status="available",
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)

    response = {"status": "ok", "account_id": acc.id, "verified": None}
    if req.enabled:
        result = await fallback_queue_manager.verify_and_apply(db, acc)
        response.update(_verification_payload(result))
    return response

@router.patch("/settings/fallback-queue/accounts/{account_id}")
async def update_fallback_account(account_id: str, req: ProviderAccountUpdateRequest, db: DBSession = Depends(get_db)):
    acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")

    if req.label is not None:
        acc.label = req.label
    if req.api_key is not None and req.api_key.strip():
        acc.encrypted_api_key = security_manager.encrypt_secret(req.api_key.strip())
    if req.base_url is not None:
        acc.base_url = req.base_url or None
    if req.default_model is not None:
        acc.default_model = req.default_model.strip() or None
    if req.priority_order is not None:
        acc.priority_order = req.priority_order
    if req.enabled is not None:
        acc.enabled = req.enabled
    if req.rate_limit_delay_seconds is not None:
        acc.rate_limit_delay_seconds = float(req.rate_limit_delay_seconds)
        acc.rate_limit_delay_manual = True
        acc.rate_limit_delay_updated_at = get_utc_now()
    db.commit()
    response = {"status": "ok", "account_id": acc.id, "verified": None}
    # Every saved edit (and every manual re-enable) must prove the connection works again.
    if req.enabled is not False:
        result = await fallback_queue_manager.verify_and_apply(db, acc)
        response.update(_verification_payload(result))
    return response

@router.post("/settings/fallback-queue/accounts/{account_id}/test")
async def test_fallback_account(account_id: str, db: DBSession = Depends(get_db)):
    acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    result = await fallback_queue_manager.verify_and_apply(db, acc)
    return {"status": "ok", "account_id": acc.id, **_verification_payload(result)}

@router.delete("/settings/fallback-queue/accounts/{account_id}")
def delete_fallback_account(account_id: str, db: DBSession = Depends(get_db)):
    acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    db.delete(acc)
    db.commit()
    return {"status": "ok", "deleted_id": account_id}

@router.post("/settings/fallback-queue/reorder")
def reorder_fallback_queue(req: FallbackQueueReorderRequest, db: DBSession = Depends(get_db)):
    for order, acc_id in enumerate(req.account_ids):
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == acc_id).first()
        if acc:
            acc.priority_order = order
    db.commit()
    return {"status": "ok"}



# --- Ghidra integration ---
@router.get("/ghidra/config")
def get_ghidra_config(db: DBSession = Depends(get_db)):
    from backend.ghidra_bridge.manager import load_config, diagnose, find_install_dir
    cfg = load_config(db)
    out = cfg.to_public()
    detected = find_install_dir("")
    out["detected_install_dir"] = str(detected) if detected else None
    return out


@router.put("/ghidra/config")
async def update_ghidra_config(req: GhidraConfigRequest, db: DBSession = Depends(get_db)):
    from backend.ghidra_bridge.manager import save_config
    cfg = save_config(db, req.model_dump(exclude_unset=True))
    return cfg.to_public()


@router.get("/ghidra/diagnostics")
async def ghidra_diagnostics(db: DBSession = Depends(get_db)):
    """Cheap environment checks (install folder, full JDK, PyGhidra); does not start Ghidra."""
    from backend.ghidra_bridge.manager import load_config, diagnose
    cfg = load_config(db)
    return await asyncio.to_thread(diagnose, cfg)


@router.post("/ghidra/test")
async def ghidra_test(db: DBSession = Depends(get_db)):
    """Starts the Ghidra worker (about 20-30 s the first time) and asks it for its status."""
    from backend.ghidra_bridge.manager import load_config, diagnose, ghidra_manager, GhidraError
    cfg = load_config(db)
    diag = await asyncio.to_thread(diagnose, cfg)
    if not diag["ready"]:
        return {"ok": False, "diagnostics": diag, "error": "; ".join(c["detail"] for c in diag["checks"] if not c["ok"])}
    try:
        bridge = ghidra_manager.bridge("__settings_test__", cfg)
        status = await bridge.call("status", {}, timeout=300)
        await bridge.stop()
        return {"ok": True, "diagnostics": diag, "worker": status}
    except GhidraError as exc:
        return {"ok": False, "diagnostics": diag, "error": str(exc)}


# --- REA (Reverse Engineer Anything) integration: an MCP server driven by Relay ---
@router.get("/rea/config")
def get_rea_config(db: DBSession = Depends(get_db)):
    from backend.rea_bridge.manager import load_config
    return load_config(db).to_public()


@router.put("/rea/config")
async def update_rea_config(req: ReaConfigRequest, db: DBSession = Depends(get_db)):
    from backend.rea_bridge.manager import save_config
    return save_config(db, req.model_dump(exclude_unset=True)).to_public()


@router.get("/rea/diagnostics")
async def rea_diagnostics(db: DBSession = Depends(get_db)):
    """Cheap environment checks (launcher on PATH, Node.js version); does not start REA."""
    from backend.rea_bridge.manager import load_config, diagnose
    return await asyncio.to_thread(diagnose, load_config(db))


@router.post("/rea/test")
async def rea_test(db: DBSession = Depends(get_db)):
    """Starts the REA MCP server (the first run downloads the npm package) and lists its tools."""
    import tempfile
    from pathlib import Path as _Path
    from backend.rea_bridge.manager import load_config, diagnose, rea_manager, ReaError
    cfg = load_config(db)
    diag = await asyncio.to_thread(diagnose, cfg)
    if not diag["ready"]:
        return {"ok": False, "diagnostics": diag, "error": "; ".join(c["detail"] for c in diag["checks"] if not c["ok"])}
    bridge = rea_manager.bridge("__settings_test__", _Path(tempfile.gettempdir()), cfg)
    try:
        tools = await bridge.tools(refresh=True)
        info = bridge.server_info()
        return {"ok": True, "diagnostics": diag, "server": info, "tool_count": len(tools), "tools": sorted(tools)[:200]}
    except ReaError as exc:
        return {"ok": False, "diagnostics": diag, "error": str(exc)}
    finally:
        await bridge.stop()


# --- Local AI runtime setup / diagnostics ---
@router.get("/local-ai/diagnostics")
async def local_ai_diagnostics(provider: str = Query("ollama"), base_url: str | None = Query(None)):
    """Inspect local runtime CLI, HTTP service, and model inventory without changing machine state."""
    import httpx
    import platform

    provider = provider.lower()
    if provider not in ("ollama", "lmstudio"):
        raise HTTPException(status_code=400, detail="provider must be 'ollama' or 'lmstudio'")
    default_url = settings.ollama_base_url if provider == "ollama" else settings.lmstudio_base_url
    url = (base_url or default_url).rstrip("/")
    if provider == "ollama" and url.endswith("/v1"):
        url = url[:-3]
    if provider == "lmstudio" and not url.endswith("/v1"):
        api_url = url + "/v1"
    else:
        api_url = url if provider == "ollama" else url

    executable = "ollama" if provider == "ollama" else "lms"
    executable_path = shutil.which(executable)
    cli_version = None
    if executable_path:
        try:
            import subprocess
            result = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=4)
            cli_version = (result.stdout or result.stderr).strip()[:200] or None
        except Exception:
            cli_version = "Installed; version command unavailable"

    checks = [
        {"id": "cli", "label": f"{executable} command", "ok": bool(executable_path),
         "detail": executable_path or f"{executable} was not found on the backend host PATH."}
    ]
    models = []
    service_ok = False
    service_detail = ""
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            if provider == "ollama":
                response = await client.get(f"{url}/api/tags")
            else:
                response = await client.get(f"{api_url}/models")
            response.raise_for_status()
            data = response.json()
            service_ok = True
            if provider == "ollama":
                models = [{"id": item.get("name"), "size": item.get("size"), "modified_at": item.get("modified_at")}
                          for item in data.get("models", []) if item.get("name")]
            else:
                models = [{"id": item.get("id")} for item in data.get("data", []) if item.get("id")]
            service_detail = f"Connected to {url}; found {len(models)} model(s)."
    except Exception as exc:
        service_detail = f"Could not reach the local API at {url}: {str(exc)[:300]}"
    checks.append({"id": "service", "label": "Local API responds", "ok": service_ok, "detail": service_detail})
    checks.append({"id": "models", "label": "At least one model is available", "ok": bool(models),
                   "detail": f"{len(models)} model(s) available." if models else "No models found. Download/load a model, then scan again."})
    return {
        "provider": provider,
        "base_url": url,
        "api_url": api_url,
        "platform": platform.system(),
        "cli": executable,
        "cli_version": cli_version,
        "checks": checks,
        "models": models,
        "ready": all(item["ok"] for item in checks),
        "note": "CLI detection runs on the machine hosting the Relay backend. If Relay is remote/containerized, localhost refers to that host/container, not your desktop.",
    }


async def _ollama_agent_readiness(base_url: str, model: str) -> dict:
    """Can this model act as an agent? Ask it to make one tool call through the same native API the agent uses."""
    import httpx
    from backend.providers.text_tool_calls import extract_text_tool_calls
    from backend.agent.tool_executor import TOOL_DEFINITIONS, resolve_tool_name
    from backend.providers.ollama_provider import OllamaProvider
    prov = OllamaProvider(base_url=base_url, default_model=model)
    tools = [t for t in TOOL_DEFINITIONS if t.name in ("write_file", "read_file", "edit_file")]
    payload = {
        "model": model, "stream": False,
        "messages": [{"role": "system", "content": "You are a coding agent with tools. You can create and edit files by calling tools."},
                     {"role": "user", "content": "Create a file named hello.txt containing the text hi. Use your tool."}],
        "tools": prov._tools_payload(tools),
        "options": {"temperature": 0, "num_ctx": prov.num_ctx, "num_predict": 200},
    }
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(f"{prov.base_url}/api/chat", json=payload)
        if resp.status_code == 400 and "does not support tools" in resp.text.lower():
            return {"tool_calling": "none", "agent_ready": False, "num_ctx": prov.num_ctx,
                    "advice": f"'{model}' has no tool support in its Ollama template. Relay can still drive it with a text protocol, but a "
                              "tool-capable model (e.g. qwen2.5-coder, qwen3, qwen3-coder) is far more reliable."}
        resp.raise_for_status()
        msg = resp.json().get("message") or {}
    except Exception as exc:
        return {"tool_calling": "unknown", "agent_ready": False, "num_ctx": prov.num_ctx, "advice": f"Tool-call check failed: {exc}"}
    if msg.get("tool_calls"):
        return {"tool_calling": "native", "agent_ready": True, "num_ctx": prov.num_ctx,
                "advice": f"Tool calling works natively. Relay asks Ollama for a {prov.num_ctx}-token context (change OLLAMA_NUM_CTX if needed)."}
    _, calls = extract_text_tool_calls(msg.get("content") or "", [t.name for t in tools], resolve_tool_name)
    if calls:
        return {"tool_calling": "text", "agent_ready": True, "num_ctx": prov.num_ctx,
                "advice": "The model wrote its tool call as text instead of a structured call. Relay recovers these automatically, so it can work as an agent."}
    return {"tool_calling": "none", "agent_ready": False, "num_ctx": prov.num_ctx,
            "advice": "The model answered in prose instead of calling a tool. Relay will keep prompting it to act, but results will be poor; "
                      "try a larger or tool-trained model (qwen2.5-coder:14b+, qwen3, qwen3-coder)."}


@router.post("/local-ai/test")
async def local_ai_test(payload: dict):
    """Send a tiny non-streaming completion to verify a selected local model can actually infer."""
    import httpx
    provider = str(payload.get("provider", "ollama")).lower()
    if provider not in ("ollama", "lmstudio"):
        raise HTTPException(status_code=400, detail="provider must be 'ollama' or 'lmstudio'")
    model = str(payload.get("model", "")).strip()
    if not model:
        raise HTTPException(status_code=400, detail="Choose an installed model before running the inference test.")
    default_url = settings.ollama_base_url if provider == "ollama" else settings.lmstudio_base_url
    url = str(payload.get("base_url") or default_url).rstrip("/")
    if provider == "ollama" and url.endswith("/v1"):
        url = url[:-3]
    api_url = url if url.endswith("/v1") else url + "/v1"
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            response = await client.post(
                f"{api_url}/chat/completions",
                headers={"Authorization": "Bearer local"},
                json={"model": model, "messages": [{"role": "user", "content": "Reply with exactly: RELAY_LOCAL_OK"}],
                      "temperature": 0, "max_tokens": 32},
            )
            response.raise_for_status()
            body = response.json()
            reply = (body.get("choices") or [{}])[0].get("message", {}).get("content", "")
        result = {"ok": bool(reply), "provider": provider, "model": model, "reply": str(reply)[:500],
                  "note": "Inference request completed successfully." if reply else "The server responded but returned an empty message."}
        if provider == "ollama" and reply:
            result.update(await _ollama_agent_readiness(url, model))
        return result
    except Exception as exc:
        return {"ok": False, "provider": provider, "model": model,
                "error": f"{type(exc).__name__}: {str(exc)[:500]}",
                "note": "Check that the model is loaded, the base URL is correct, and the model supports chat completions."}


# --- Provider Settings / Available AI Providers (Consolidated to Fallback Queue) ---
@router.get("/settings/providers")
def get_provider_settings(db: DBSession = Depends(get_db)):
    accounts = fallback_queue_manager.get_accounts(db)
    result = []
    # All known providers
    all_names = ["mock", "anthropic", "gemini", "groq", "openai", "ollama", "lmstudio", "vllm", "local_qwen"]
    for name in all_names:
        acc = next((a for a in accounts if a.provider_name == name and a.enabled), None)
        result.append({
            "provider_name": name,
            "has_key": bool(acc and acc.encrypted_api_key),
            "base_url": acc.base_url if acc else None,
            "default_model": acc.default_model if acc else None,
            "enabled": acc.enabled if acc else True,
        })
    return result

@router.get("/providers/available")
def get_available_providers(db: DBSession = Depends(get_db)):
    """
    Returns AI providers that have at least one account configured with an API key,
    plus mock engine. Also indicates the first available provider.
    """
    accounts = fallback_queue_manager.get_accounts(db)
    # Providers with configured API keys (or local/mock)
    configured_providers = set()
    first_available = None

    for acc in accounts:
        if not acc.enabled:
            continue
        has_key = bool(acc.encrypted_api_key)
        is_local_or_mock = acc.provider_name in ("mock", "ollama", "lmstudio", "vllm", "local_qwen")
        if has_key or is_local_or_mock:
            configured_providers.add(acc.provider_name)
            if not first_available and acc.status == "available":
                first_available = acc.provider_name

    # Mock engine is always built-in option
    configured_providers.add("mock")
    if not first_available:
        first_available = "mock"

    return {
        "providers": list(configured_providers),
        "first_available": first_available,
    }

# --- Gemini model catalog / discovery ---
@router.get("/providers/gemini/models")
def get_gemini_known_models():
    """Curated list of Gemini models with known free-tier status (from a real key probe)."""
    return {"models": KNOWN_GEMINI_MODELS, "verified_on": GEMINI_MODELS_VERIFIED_ON}

@router.post("/providers/gemini/discover")
async def discover_gemini_models(req: GeminiDiscoverRequest, db: DBSession = Depends(get_db)):
    """
    Ask Google which text models a key can see. Uses the typed api_key, or the saved key of
    account_id. Each model is annotated with its known free-tier status.
    """
    api_key = (req.api_key or "").strip()
    base_url = req.base_url
    if not api_key and req.account_id:
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == req.account_id).first()
        if not acc:
            raise HTTPException(status_code=404, detail="Account not found")
        if acc.encrypted_api_key:
            try:
                api_key = security_manager.decrypt_secret(acc.encrypted_api_key)
            except Exception:
                raise HTTPException(status_code=400, detail="Could not decrypt the saved key; re-enter it.")
        base_url = base_url or acc.base_url
    if not api_key:
        raise HTTPException(status_code=400, detail="Enter an API key first (or pick a saved account).")
    try:
        names = await discover_text_models(api_key, base_url)
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"models": annotate_gemini_models(names), "verified_on": GEMINI_MODELS_VERIFIED_ON}

# --- Groq model catalog / discovery ---
@router.get("/providers/groq/models")
def get_groq_known_models():
    """Curated list of Groq models with known chat status (from a real key probe)."""
    return {"models": groq_models.KNOWN_GROQ_MODELS, "verified_on": groq_models.VERIFIED_ON}

@router.post("/providers/groq/discover")
async def discover_groq_models(req: GroqDiscoverRequest, db: DBSession = Depends(get_db)):
    """
    Ask Groq which chat models a key can see. Uses the typed api_key, or the saved key of
    account_id. Speech / TTS / classifier models are filtered out; the rest are annotated.
    """
    api_key = (req.api_key or "").strip()
    base_url = req.base_url
    if not api_key and req.account_id:
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == req.account_id).first()
        if not acc:
            raise HTTPException(status_code=404, detail="Account not found")
        if acc.encrypted_api_key:
            try:
                api_key = security_manager.decrypt_secret(acc.encrypted_api_key)
            except Exception:
                raise HTTPException(status_code=400, detail="Could not decrypt the saved key; re-enter it.")
        base_url = base_url or acc.base_url
    if not api_key:
        raise HTTPException(status_code=400, detail="Enter an API key first (or pick a saved account).")
    try:
        names = await groq_models.discover_text_models(api_key, base_url)
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"models": groq_models.annotate(names), "verified_on": groq_models.VERIFIED_ON}


@router.get("/agent/active-tasks")
async def get_active_tasks(db: DBSession = Depends(get_db)):
    active_task_ids = list(agent_manager._active_tasks.keys())
    if not active_task_ids:
        return []
    tasks = db.query(Task).filter(Task.id.in_(active_task_ids)).all()
    result = []
    for t in tasks:
        session = t.session
        project = session.project if session else None
        result.append({
            "task_id": t.id,
            "session_id": t.session_id,
            "session_title": session.title if session else "Session",
            "project_id": project.id if project else None,
            "project_name": project.name if project else "Project",
            "status": t.status
        })
    return result

@router.post("/agent/tasks/{task_id}/stop")
async def stop_agent_task(task_id: str, db: DBSession = Depends(get_db)):
    agent_manager.cancel(task_id)
    await _set_task_status(db, task_id, "Cancelled")
    return {"status": "stopped"}