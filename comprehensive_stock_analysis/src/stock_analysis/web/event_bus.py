"""Thread-safe in-process SSE event bus bridging worker threads to FastAPI."""

from __future__ import annotations

import asyncio
import json
import threading
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Deque, Dict, Optional, Set, Tuple

GLOBAL_CHANNEL = "__global__"
TERMINAL_EVENT = "job_done"
_MAX_HISTORY = 50
_MAX_QUEUE = 256


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def format_sse(item: Dict[str, Any]) -> str:
    """Format an internal event dict as a valid SSE wire frame."""
    payload = json.dumps(item.get("data", {}), default=str)
    return f"id: {item['id']}\nevent: {item['event']}\ndata: {payload}\n\n"


def _enqueue_drop_oldest(
    queue: asyncio.Queue,
    item: Optional[Dict[str, Any]],
) -> None:
    if item is None:
        while queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        queue.put_nowait(None)
        return
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass


class JobEventBus:
    """Thread-safe pub/sub bus with bounded per-channel replay buffers."""

    def __init__(self, max_history: int = _MAX_HISTORY) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._max_history = max_history
        self._history: Dict[str, Deque[Dict[str, Any]]] = defaultdict(
            lambda: deque(maxlen=self._max_history)
        )
        self._subscribers: Dict[
            str, Set[Tuple[asyncio.AbstractEventLoop, asyncio.Queue]]
        ] = defaultdict(set)

    def _deliver(
        self,
        channel: str,
        event_type: str,
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        with self._lock:
            self._seq += 1
            item: Dict[str, Any] = {
                "id": self._seq,
                "ts": _now_iso(),
                "event": event_type,
                "data": data,
            }
            self._history[channel].append(item)
            subs = list(self._subscribers.get(channel, ()))

        for loop, queue in subs:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(_enqueue_drop_oldest, queue, item)
            except RuntimeError:
                pass
        return item

    def publish(
        self,
        job_id: str,
        event_type: str,
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Publish an event to ``job_id`` and mirror summaries to ``__global__``."""
        item = self._deliver(job_id, event_type, data)
        if event_type in ("job_state", TERMINAL_EVENT, "stage_change"):
            summary = {
                "job_id": data.get("id") or data.get("job_id") or job_id,
                "symbol": data.get("symbol"),
                "state": data.get("state"),
                "stage": data.get("stage"),
                "progress": data.get("progress"),
            }
            self._deliver(GLOBAL_CHANNEL, event_type, summary)
        return item

    def history(self, channel: str, last_event_id: int = 0) -> list[Dict[str, Any]]:
        with self._lock:
            items = list(self._history.get(channel, ()))
        if last_event_id > 0:
            items = [it for it in items if int(it["id"]) > last_event_id]
        return items

    async def subscribe(
        self,
        channel: str,
        *,
        last_event_id: int = 0,
        keepalive_sec: float = 15.0,
        stop_on_terminal: bool = False,
    ) -> AsyncIterator[str]:
        """Yield SSE frames for ``channel`` with replay & keepalive pings."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=_MAX_QUEUE)
        sub = (loop, queue)

        with self._lock:
            replay = [
                it
                for it in self._history.get(channel, ())
                if int(it["id"]) > last_event_id
            ]
            self._subscribers[channel].add(sub)

        try:
            seen_max = last_event_id
            for item in replay:
                seen_max = max(seen_max, int(item["id"]))
                yield format_sse(item)
                if stop_on_terminal and item["event"] == TERMINAL_EVENT:
                    return

            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=keepalive_sec)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    return
                if int(item["id"]) <= seen_max:
                    continue
                seen_max = int(item["id"])
                yield format_sse(item)
                if stop_on_terminal and item["event"] == TERMINAL_EVENT:
                    return
        finally:
            with self._lock:
                subs = self._subscribers.get(channel)
                if subs is not None:
                    subs.discard(sub)
                    if not subs:
                        self._subscribers.pop(channel, None)

    def close_all(self) -> None:
        """Signal all active SSE subscribers to exit (used on shutdown)."""
        with self._lock:
            subs = [
                pair
                for channel_subs in self._subscribers.values()
                for pair in channel_subs
            ]
        for loop, queue in subs:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(_enqueue_drop_oldest, queue, None)
            except RuntimeError:
                pass

    def clear(self) -> None:
        """Reset buffered history and subscribers (for tests)."""
        self.close_all()
        with self._lock:
            self._history.clear()
            self._subscribers.clear()
            self._seq = 0


EVENT_BUS = JobEventBus()
