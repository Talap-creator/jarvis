"""A tiny in-process event bus. The HUD subscribes over WebSocket; the core publishes."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any


class Bus:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()
        self.log: deque[dict[str, Any]] = deque(maxlen=60)   # replayed to new HUD clients
        self.snapshot: dict[str, Any] = {
            "state": "booting",
            "routes": {},
            "stats": {"tasks": 0, "cost_usd": 0.0, "last_latency_ms": None},
            "started_at": time.time(),
        }

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subs.discard(q)

    def emit(self, type_: str, **data: Any) -> None:
        event = {"type": type_, "ts": time.time(), **data}
        if type_ == "state":
            self.snapshot["state"] = data["state"]
        elif type_ == "route":
            self.snapshot["routes"][data["kind"]] = data
        elif type_ in ("vitals", "agents", "leaderboard", "wake_ready"):
            self.snapshot[type_] = data
        elif type_ == "stats":
            self.snapshot["stats"].update({k: v for k, v in data.items() if k != "ts"})
        elif type_ in ("log", "tool", "user", "jarvis", "error"):
            self.log.append(event)
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass  # a stalled HUD tab must never block the voice loop

    def log_line(self, text: str, level: str = "info") -> None:
        self.emit("log", text=text, level=level)
