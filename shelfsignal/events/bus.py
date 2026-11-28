"""Lightweight sync + async EventBus decoupling workers from alerts, webhooks, analytics & plugins."""

from __future__ import annotations

import asyncio
import inspect
from collections import defaultdict
from typing import Any, Callable, Dict, List


class EventBus:
    """In-process publish/subscribe bus supporting both sync and async handlers."""

    def __init__(self) -> None:
        self._subscribers: Dict[str, List[Callable[[Any], Any]]] = defaultdict(list)

    def subscribe(self, topic: str, handler: Callable[[Any], Any]) -> None:
        """Subscribe a sync or async callback to a topic (use '*' for wildcard)."""
        self._subscribers[topic].append(handler)

    def publish(self, topic: str, payload: Any) -> int:
        """Synchronously invoke all sync handlers for topic + wildcard."""
        handlers = list(self._subscribers.get(topic, [])) + list(self._subscribers.get("*", []))
        invoked = 0
        for h in handlers:
            if not inspect.iscoroutinefunction(h):
                h(payload)
                invoked += 1
        return invoked

    async def publish_async(self, topic: str, payload: Any) -> int:
        """Asynchronously invoke all sync and async handlers for topic + wildcard."""
        handlers = list(self._subscribers.get(topic, [])) + list(self._subscribers.get("*", []))
        tasks = []
        invoked = 0
        for h in handlers:
            if inspect.iscoroutinefunction(h):
                tasks.append(h(payload))
                invoked += 1
            else:
                h(payload)
                invoked += 1
        if tasks:
            await asyncio.gather(*tasks)
        return invoked
