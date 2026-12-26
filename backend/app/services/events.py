"""Thread-safe async EventBus with monotonic IDs, 100-item ring buffer, Last-Event-ID replay, and 15s keepalive."""
from __future__ import annotations

import asyncio
import itertools
import json
import threading
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

SSE_RESPONSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}

_STOP_SENTINEL = object()


@dataclass(frozen=True)
class _BufferedEvent:
    id: int
    event: str
    data: dict[str, Any]


@dataclass(eq=False)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[Any]


def _coerce_payload(data: dict[str, Any] | BaseModel) -> dict[str, Any]:
    if isinstance(data, BaseModel):
        return data.model_dump()
    return dict(data)


def parse_last_event_id(raw: str | int | None) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    try:
        parsed = int(cleaned)
        return parsed if parsed >= 0 else None
    except ValueError:
        return None


def format_sse(
    event: str,
    data: dict[str, Any] | BaseModel,
    event_id: int | None = None,
) -> str:
    payload = _coerce_payload(data)
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(payload, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


class EventBus:
    def __init__(self, *, history_size: int = 100, queue_size: int = 200) -> None:
        self._history_size = max(1, int(history_size))
        self._queue_size = max(10, int(queue_size))
        self._lock = threading.Lock()
        self._seq = itertools.count(1)
        self._history: dict[str, deque[_BufferedEvent]] = defaultdict(
            lambda: deque(maxlen=self._history_size)
        )
        self._subscribers: dict[str, set[_Subscriber]] = defaultdict(set)
        self._closed = False

    def _enqueue(self, queue: asyncio.Queue[Any], item: Any) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def _dispatch_to_subscriber(self, sub: _Subscriber, item: Any) -> None:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is sub.loop:
            self._enqueue(sub.queue, item)
            return
        try:
            sub.loop.call_soon_threadsafe(self._enqueue, sub.queue, item)
        except RuntimeError:
            # Target event loop already closed.
            pass

    def publish_nowait(
        self,
        topic: str,
        event: str,
        data: dict[str, Any] | BaseModel,
    ) -> int:
        payload = _coerce_payload(data)
        with self._lock:
            seq = next(self._seq)
            item = _BufferedEvent(id=seq, event=event, data=payload)
            self._history[topic].append(item)
            subs = list(self._subscribers.get(topic, ()))

        for sub in subs:
            self._dispatch_to_subscriber(sub, item)
        return seq

    def subscribe_with_replay(
        self,
        topic: str,
        last_event_id: int | None = None,
        *,
        replay_recent: int = 0,
    ) -> tuple[_Subscriber, list[_BufferedEvent]]:
        loop = asyncio.get_running_loop()
        sub = _Subscriber(loop=loop, queue=asyncio.Queue(maxsize=self._queue_size))
        with self._lock:
            history = list(self._history.get(topic, ()))
            if last_event_id is not None:
                replay = [ev for ev in history if ev.id > last_event_id]
            elif replay_recent > 0:
                replay = history[-replay_recent:]
            else:
                replay = []
            if not self._closed:
                self._subscribers[topic].add(sub)
        return sub, replay

    def subscribe(self, topic: str) -> _Subscriber:
        sub, _ = self.subscribe_with_replay(topic, last_event_id=None)
        return sub

    def unsubscribe(self, topic: str, sub: _Subscriber) -> None:
        with self._lock:
            subs = self._subscribers.get(topic)
            if not subs:
                return
            subs.discard(sub)
            if not subs:
                self._subscribers.pop(topic, None)

    def reopen(self) -> None:
        with self._lock:
            self._closed = False

    async def close(self) -> None:
        with self._lock:
            self._closed = True
            all_subs: list[_Subscriber] = []
            for subs in self._subscribers.values():
                all_subs.extend(subs)
            self._subscribers.clear()

        for sub in all_subs:
            self._dispatch_to_subscriber(sub, _STOP_SENTINEL)

    async def stream(
        self,
        topic: str,
        *,
        last_event_id: int | str | None = None,
        heartbeat_seconds: float = 15.0,
        initial_events: list[tuple[str, dict[str, Any] | BaseModel]] | None = None,
        replay_recent: int = 0,
        initial_events_fn: Callable[
            [list[_BufferedEvent]],
            Awaitable[list[tuple[str, dict[str, Any] | BaseModel]] | None],
        ]
        | None = None,
    ) -> AsyncIterator[str]:
        parsed_last_id = parse_last_event_id(last_event_id)
        with self._lock:
            if self._closed:
                self._closed = False

        sub, replay = self.subscribe_with_replay(
            topic,
            last_event_id=parsed_last_id,
            replay_recent=replay_recent,
        )
        max_sent_id = max((ev.id for ev in replay), default=0)
        try:
            yield ": connected\n\n"
            if parsed_last_id is None and initial_events:
                for ev_name, ev_data in initial_events:
                    yield format_sse(ev_name, ev_data)

            for ev in replay:
                if ev.id > max_sent_id:
                    max_sent_id = ev.id
                yield format_sse(ev.event, ev.data, event_id=ev.id)

            if initial_events_fn is not None:
                resolved_initial = await initial_events_fn(replay)
                if resolved_initial:
                    for ev_name, ev_data in resolved_initial:
                        yield format_sse(ev_name, ev_data)

            while True:
                try:
                    item = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat_seconds)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if item is _STOP_SENTINEL:
                    break
                if item.id <= max_sent_id:
                    continue
                max_sent_id = item.id
                yield format_sse(item.event, item.data, event_id=item.id)
        except asyncio.CancelledError:
            return
        finally:
            self.unsubscribe(topic, sub)


event_bus = EventBus()
