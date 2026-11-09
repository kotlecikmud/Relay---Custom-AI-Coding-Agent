import asyncio
import json
from typing import Dict, Any, AsyncIterator
from collections import defaultdict

class SSEManager:
    def __init__(self):
        # session_id -> set of asyncio.Queue
        self._subscribers: Dict[str, set[asyncio.Queue]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def subscribe(self, session_id: str) -> AsyncIterator[str]:
        queue: asyncio.Queue = asyncio.Queue()
        async with self._lock:
            self._subscribers[session_id].add(queue)

        try:
            # Yield connection established event
            yield f"event: ping\ndata: {json.dumps({'status': 'connected'})}\n\n"
            while True:
                data = await queue.get()
                yield data
        except asyncio.CancelledError:
            pass
        finally:
            async with self._lock:
                self._subscribers[session_id].discard(queue)
                if not self._subscribers[session_id]:
                    del self._subscribers[session_id]

    async def broadcast_event(self, session_id: str, event_type: str, payload: Dict[str, Any]):
        async with self._lock:
            queues = list(self._subscribers.get(session_id, []))

        message = f"event: {event_type}\ndata: {json.dumps(payload)}\n\n"
        for q in queues:
            await q.put(message)

sse_manager = SSEManager()
