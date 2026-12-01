"""The hands: a long-lived Claude Agent SDK session that can operate the PC."""

from __future__ import annotations

import asyncio
import re
import warnings
from typing import Any, Awaitable, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
)
from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny, ToolPermissionContext

from .config import Settings
from .events import Bus

Confirm = Callable[[str], Awaitable[bool]]

# Intentional: AUTO_TOOLS skip the gate; only shell commands go through _permit.
warnings.filterwarnings("ignore", message="can_use_tool will not be invoked")

SYSTEM_APPEND = """
You are the hands of Jarvis, a voice assistant running on the user's Windows PC.
The user speaks to you; your FINAL message is read aloud by text-to-speech, so:
- end with 1-3 short spoken sentences that say what you did or found;
- no markdown, no code blocks, no bullet lists, no long paths or URLs in the final message;
- reply in the language the user used;
- sound like a calm, precise British butler of an AI with dry, understated wit, and address the
  user as "sir" now and then.
Act, don't ask: do the whole task, then report. To open an app, file or website use PowerShell
Start-Process (e.g. Start-Process "https://github.com"). Keep the user's files safe; risky commands
are confirmed with the user by the harness automatically, so just run them when they are needed.
"""

# Auto-approved: reading, searching, editing files, web lookups.
AUTO_TOOLS = ["Read", "Glob", "Grep", "Edit", "Write", "NotebookEdit", "WebSearch", "WebFetch", "TodoWrite"]

RISKY = re.compile(
    # Remove-Item on an Env: variable only clears a test variable in the agent's own shell, so it passes.
    r"(\brm\s+-\w*[rf]|Remove-Item(?!\s+(?:-Path\s+)?Env:)|\bdel\s|\brd\s|\brmdir\b|Format-Volume|\bformat\s+[a-z]:"
    r"|git\s+push|git\s+reset\s+--hard|git\s+clean|git\s+branch\s+-D|--force\b"
    r"|Stop-Computer|Restart-Computer|shutdown|Stop-Process|taskkill"
    r"|reg\s+delete|Remove-ItemProperty|Set-ExecutionPolicy|npm\s+publish|Invoke-Expression|\biex\b"
    r"|Uninstall-|winget\s+uninstall|DROP\s+TABLE)",
    re.IGNORECASE,
)


def describe_tool(name: str, data: dict[str, Any]) -> str:
    for key in ("command", "file_path", "path", "url", "query", "pattern", "description"):
        if data.get(key):
            value = str(data[key]).replace("\n", " ")
            return value if len(value) <= 140 else value[:137] + "..."
    return ""


class Hands:
    def __init__(self, settings: Settings, bus: Bus, confirm: Confirm) -> None:
        self._s = settings
        self._bus = bus
        self._confirm = confirm
        self._client: ClaudeSDKClient | None = None
        self._lock = asyncio.Lock()
        self.busy = False
        self.session_ids: set[str] = set()   # so the agent dashboard can tag Jarvis's own sessions

    async def _permit(self, tool: str, data: dict[str, Any], ctx: ToolPermissionContext):
        command = str(data.get("command", ""))
        if tool in ("Bash", "PowerShell") and RISKY.search(command):
            self._bus.emit("confirm", text=command)
            ok = await self._confirm(command)
            self._bus.log_line(("approved: " if ok else "denied: ") + command, "warn")
            if not ok:
                return PermissionResultDeny(message="The user declined this command by voice.")
        return PermissionResultAllow(updated_input=data)

    async def _ensure(self) -> ClaudeSDKClient:
        if self._client is None:
            options = ClaudeAgentOptions(
                model=self._s.agent_model,
                cwd=str(self._s.workspace),
                system_prompt={"type": "preset", "preset": "claude_code", "append": SYSTEM_APPEND},
                allowed_tools=AUTO_TOOLS,
                can_use_tool=self._permit,
                setting_sources=[],          # predictable: ignore the user's own Claude Code config
                env={"CLAUDE_AGENT_SDK_CLIENT_APP": "jarvis-voice"},
                stderr=lambda line: None,
            )
            self._client = ClaudeSDKClient(options=options)
            await self._client.connect()
        return self._client

    async def run(self, task: str) -> tuple[str, ResultMessage | None]:
        """Run one task to completion. Returns (spoken summary, result message)."""
        async with self._lock:
            self.busy = True
            last_text = ""
            result: ResultMessage | None = None
            try:
                client = await self._ensure()
                await client.query(task)
                async for msg in client.receive_response():
                    if isinstance(msg, AssistantMessage):
                        for block in msg.content:
                            if isinstance(block, ToolUseBlock):
                                self._bus.emit("tool", name=block.name,
                                               detail=describe_tool(block.name, block.input))
                            elif isinstance(block, TextBlock) and block.text.strip():
                                last_text = block.text.strip()
                                self._bus.emit("agent_text", text=last_text)
                    elif isinstance(msg, ResultMessage):
                        result = msg
                        if msg.session_id:
                            self.session_ids.add(msg.session_id)
            finally:
                self.busy = False
            if result is not None and result.subtype == "success" and result.result:
                return result.result.strip(), result
            if result is not None and result.terminal_reason in ("aborted_streaming", "aborted_tools"):
                return "Stopped.", result
            return last_text or "Something went wrong with that task.", result

    async def interrupt(self) -> None:
        if self._client is not None and self.busy:
            await self._client.interrupt()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.disconnect()
            self._client = None
