import pytest
import tempfile
import asyncio
from pathlib import Path
from backend.database.models import init_db, SessionLocal, Project, Session, Task, Message
from backend.agent.loop import AgentLoop

@pytest.mark.asyncio
async def test_agent_loop_execution():
    init_db()
    db = SessionLocal()
    with tempfile.TemporaryDirectory() as tmpdir:
        workspace = Path(tmpdir)
        (workspace / "sample.py").write_text("print('hello world')\n")

        project = Project(name="TestProj", path=str(workspace), project_type="local")
        db.add(project)
        db.commit()

        session = Session(project_id=project.id, provider="mock", approval_mode="Autonomous")
        db.add(session)
        db.commit()

        user_msg = Message(session_id=session.id, role="user", content="Inspect directory and report")
        db.add(user_msg)
        db.commit()

        task = Task(session_id=session.id, prompt=user_msg.content, status="Created")
        db.add(task)
        db.commit()

        task_id = task.id
        session_id = session.id
        db.close()

        # Run loop
        loop = AgentLoop(task_id)
        await loop.run()

        # Check DB
        db2 = SessionLocal()
        t = db2.query(Task).filter(Task.id == task_id).first()
        assert t.status == "Completed"
        assert t.iteration >= 1

        messages = db2.query(Message).filter(Message.session_id == session_id).all()
        assert len(messages) >= 3 # user + assistant + tool + assistant final
        db2.close()
