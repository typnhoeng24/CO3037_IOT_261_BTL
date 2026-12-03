import asyncio
import logging
from typing import Any

log = logging.getLogger("bus")


class Bus:
    def __init__(self) -> None:
        self._subs: dict[str, list[asyncio.Queue[Any]]] = {}

    def subscribe(self, topic: str, maxsize: int = 1000) -> asyncio.Queue[Any]:
        q: asyncio.Queue[Any] = asyncio.Queue(maxsize)
        self._subs.setdefault(topic, []).append(q)
        return q

    def unsubscribe(self, topic: str, q: asyncio.Queue[Any]) -> None:
        subs = self._subs.get(topic)
        if subs and q in subs:
            subs.remove(q)

    def publish(self, topic: str, event: Any) -> None:
        for q in self._subs.get(topic, []):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                log.warning("bus %s day, bo su kien", topic)
