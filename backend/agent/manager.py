import asyncio
from typing import Dict
from backend.agent.loop import AgentLoop

class AgentManager:
    def __init__(self):
        self._active_loops: Dict[str, AgentLoop] = {}
        self._active_tasks: Dict[str, asyncio.Task] = {}

    def start_task(self, task_id: str) -> AgentLoop:
        if task_id in self._active_loops:
            return self._active_loops[task_id]

        loop = AgentLoop(task_id)
        self._active_loops[task_id] = loop
        async_task = asyncio.create_task(loop.run())
        self._active_tasks[task_id] = async_task

        def cleanup(_):
            self._active_loops.pop(task_id, None)
            self._active_tasks.pop(task_id, None)

        async_task.add_done_callback(cleanup)
        return loop

    def get_loop(self, task_id: str) -> AgentLoop | None:
        return self._active_loops.get(task_id)

    def cancel(self, task_id: str, grace: float = 4.0) -> bool:
        """Stop a task right now. The loop is told first (it kills the running command and drops an in-flight model call); if it
        is stuck in something that cannot be interrupted, the asyncio task is cancelled after `grace` seconds."""
        loop = self._active_loops.get(task_id)
        async_task = self._active_tasks.get(task_id)
        if loop is None or async_task is None or async_task.done():
            return False
        loop.cancel()
        asyncio.get_running_loop().call_later(grace, lambda: None if async_task.done() else async_task.cancel())
        return True

agent_manager = AgentManager()
