"""Watch the Claude Code sessions on this machine: what each agent is doing right now."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

from claude_agent_sdk import list_sessions

from .agent import describe_tool
from .events import Bus

PROJECTS = Path.home() / ".claude" / "projects"
WORKING_S = 30          # touched within this many seconds: the agent is working
WINDOW_S = int(os.environ.get("JARVIS_AGENTS_WINDOW_MIN", "360")) * 60   # how far back to list
# Optional allowlist for screen recordings: only sessions whose folder path contains one of these.
ONLY = [p.strip().lower() for p in os.environ.get("JARVIS_AGENTS_ONLY", "").split(",") if p.strip()]


def ago(age_s: float) -> str:
    """Speakable age: "just now", "1 minute ago", "5 minutes ago", "2 hours ago", "3 days ago"."""
    age_s = max(0, int(age_s))
    if age_s < 60:
        return "just now"
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if age_s >= size:
            n = age_s // size
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    return "just now"


def _tail_entries(path: Path, max_bytes: int = 80_000) -> list[dict[str, Any]]:
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - max_bytes))
        lines = fh.read().decode("utf-8", "ignore").splitlines()
    if size > max_bytes:
        lines = lines[1:]   # first line is probably cut in half
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


FEED_LEN = 16


def _clip(text: str, n: int = 220) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _activity(path: Path) -> dict[str, Any]:
    """Last tool call, last prompt, phase, and a short live feed of what the agent did."""
    tool = detail = prompt = None
    phase = "idle"
    feed: list[dict[str, str]] = []
    tools = 0
    for e in _tail_entries(path):
        kind = e.get("type")
        ts = e.get("timestamp", "")
        content = (e.get("message") or {}).get("content")
        if kind == "user":
            if isinstance(content, str) and content.strip() and not content.lstrip().startswith("<"):
                prompt, phase = content.strip(), "thinking"
                feed.append({"k": "you", "t": _clip(prompt), "ts": ts})
            elif isinstance(content, list):
                for c in content:
                    if not isinstance(c, dict):
                        continue
                    if c.get("type") == "tool_result":
                        phase = "thinking"
                        if c.get("is_error"):
                            body = c.get("content")
                            body = body if isinstance(body, str) else " ".join(
                                x.get("text", "") for x in body or [] if isinstance(x, dict))
                            feed.append({"k": "err", "t": _clip(body or "tool error", 140), "ts": ts})
                    elif c.get("type") == "text" and c.get("text", "").strip() and not c["text"].lstrip().startswith("<"):
                        prompt, phase = c["text"].strip(), "thinking"
                        feed.append({"k": "you", "t": _clip(prompt), "ts": ts})
        elif kind == "assistant" and isinstance(content, list):
            for c in content:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "tool_use":
                    tools += 1
                    tool, detail, phase = c.get("name"), describe_tool(c.get("name", ""), c.get("input") or {}), "tool"
                    feed.append({"k": "tool", "n": tool or "", "t": detail or "", "ts": ts})
                elif c.get("type") == "text" and c.get("text", "").strip():
                    phase = "replied"
                    feed.append({"k": "say", "t": _clip(c["text"]), "ts": ts})
    return {"tool": tool, "detail": detail, "prompt": (prompt or "")[:160], "phase": phase,
            "feed": feed[-FEED_LEN:], "tools_seen": tools}


class AgentWatcher:
    def __init__(self, bus: Bus, jarvis_sessions: set[str]) -> None:
        self.bus = bus
        self.jarvis_sessions = jarvis_sessions
        self.snapshot: list[dict[str, Any]] = []
        self._paths: dict[str, Path] = {}
        self._cache: dict[str, tuple[int, dict[str, Any]]] = {}

    def _path(self, session_id: str) -> Path | None:
        if session_id not in self._paths:
            found = next(PROJECTS.glob(f"*/{session_id}.jsonl"), None)
            if found is None:
                return None
            self._paths[session_id] = found
        return self._paths[session_id]

    def scan(self) -> list[dict[str, Any]]:
        now_ms = time.time() * 1000
        rows = []
        for s in list_sessions(limit=40):
            age = (now_ms - s.last_modified) / 1000
            if age > WINDOW_S:
                break
            if ONLY and not any(p in (s.cwd or "").lower() for p in ONLY):
                continue
            cached = self._cache.get(s.session_id)
            if cached and cached[0] == s.last_modified:
                act = cached[1]
            else:
                path = self._path(s.session_id)
                act = _activity(path) if path else {"tool": None, "detail": None, "prompt": "", "phase": "idle",
                                                    "feed": [], "tools_seen": 0}
                self._cache[s.session_id] = (s.last_modified, act)
            if age < WORKING_S and act["phase"] != "replied":
                status = "working"
            elif act["phase"] == "replied" and age < 3600:
                status = "waiting"
            else:
                status = "idle"
            cwd = s.cwd or ""
            path = self._paths.get(s.session_id)
            project = Path(cwd).name if cwd else (path.parent.name.split("-")[-1] if path else "")
            rows.append({
                "id": s.session_id,
                "title": (s.custom_title or s.summary or "untitled")[:90],
                "project": project,
                "branch": s.git_branch or "",
                "age_s": round(age),
                "status": status,
                "tool": act["tool"],
                "detail": act["detail"],
                "prompt": act["prompt"],
                "jarvis": s.session_id in self.jarvis_sessions,
                # the agent wall shows a live feed for the freshest sessions only
                "feed": act.get("feed", []) if len(rows) < 8 else [],
                "tools_seen": act.get("tools_seen", 0),
            })
        return rows

    def summary(self) -> str:
        """Plain-text digest for the fast brain."""
        if not self.snapshot:
            return "No Claude Code sessions were active in the last few hours."
        lines = []
        for r in self.snapshot[:10]:
            when = ago(r["age_s"])
            doing = f"; last action {r['tool']} {r['detail'] or ''}".rstrip() if r["tool"] else ""
            who = " (Jarvis's own hands)" if r["jarvis"] else ""
            lines.append(f"- [{r['status']}] {r['title']}{who} in {r['project'] or 'unknown folder'}, {when}{doing}")
        return "\n".join(lines)

    async def run(self) -> None:
        while True:
            try:
                rows = await asyncio.to_thread(self.scan)
                self.snapshot = rows
                self.bus.emit(
                    "agents", sessions=rows,
                    working=sum(r["status"] == "working" for r in rows),
                    waiting=sum(r["status"] == "waiting" for r in rows),
                )
            except Exception as exc:
                self.bus.log_line(f"agent watcher: {exc}", "warn")
            await asyncio.sleep(3)
