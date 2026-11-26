"""Speko Router clients: streaming STT, streaming TTS, and a fast routed LLM.

Docs: https://docs.speko.ai/relay
  STT  wss://router.speko.dev/v1/stt/stream   (session.configure -> binary PCM -> input.commit)
  TTS  wss://router.speko.dev/v1/tts/stream   (session.configure -> input.append -> input.commit)
  LLM  https://router.speko.dev/v1/chat/completions (OpenAI-compatible)
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, AsyncIterator, Callable

import websockets
from openai import AsyncOpenAI

from .audio import MIC_RATE, SPK_RATE
from .config import Settings

OnEvent = Callable[..., None]


class SpekoError(RuntimeError):
    pass


def _headers(settings: Settings) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.speko_key}", "Idempotency-Key": str(uuid.uuid4())}


def _error_text(frame: dict[str, Any]) -> str:
    err = frame.get("error") or frame
    return f"{err.get('code', 'error')}: {err.get('message', frame)}"


async def transcribe(
    settings: Settings,
    chunks: AsyncIterator[bytes],
    on_event: OnEvent,
    sample_rate: int = MIC_RATE,
) -> str:
    """Stream PCM chunks to Speko STT until the iterator ends; return the final transcript."""
    finals: list[str] = []
    t0 = time.perf_counter()
    async with websockets.connect(
        f"{settings.router_ws}/stt/stream",
        additional_headers=_headers(settings),
        max_size=2**20,
    ) as ws:
        await ws.send(json.dumps({
            "type": "session.configure",
            "routing": {"mode": "auto", "objective": "latency"},
            "audio": {"encoding": "pcm_s16le", "sample_rate_hz": sample_rate, "channels": 1},
            "language": settings.language,
        }))

        async def pump() -> None:
            async for chunk in chunks:
                await ws.send(chunk)
            await ws.send(json.dumps({"type": "input.commit", "commit_id": "end"}))
            await ws.send(json.dumps({"type": "session.close"}))

        sender = asyncio.create_task(pump())
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    continue
                frame = json.loads(raw)
                kind = frame.get("type")
                if kind == "session.ready":
                    route = frame.get("route", {})
                    on_event("route", kind="stt", provider=route.get("provider"),
                             model=route.get("model"), region=route.get("region"),
                             ms=round((time.perf_counter() - t0) * 1000))
                elif kind == "transcript.delta":
                    on_event("partial", text=" ".join([*finals, frame.get("text", "")]).strip())
                elif kind == "transcript.final":
                    if frame.get("text"):
                        finals.append(frame["text"].strip())
                        on_event("partial", text=" ".join(finals))
                elif kind == "error":
                    raise SpekoError(_error_text(frame))
                elif kind == "session.closed":
                    break
        finally:
            sender.cancel()
    return " ".join(finals).strip()


_MD = re.compile(r"(\*\*|__|`{1,3}|^#+\s*|^\s*[-*]\s+)", re.MULTILINE)


def speakable(text: str) -> str:
    """Strip markdown and URLs so the voice doesn't read punctuation aloud."""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "the link", text)
    text = _MD.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def tts_configure(settings: Settings, sample_rate: int, pinned: bool = True) -> dict[str, Any]:
    """session.configure for TTS: Jarvis's pinned voice, or auto routing with the route's default voice."""
    config: dict[str, Any] = {
        "type": "session.configure",
        "routing": {"mode": "auto", "objective": "latency"},
        "audio": {"encoding": "pcm_s16le", "sample_rate_hz": sample_rate, "channels": 1},
        "language": settings.language,
    }
    pin = settings.tts_pin if pinned else None
    if pin:
        provider, model, voice = pin
        config["routing"] = {"mode": "explicit", "provider": provider, "model": model}
        config["voice"] = voice
    return config


async def synthesize_stream(
    settings: Settings,
    text: str,
    on_audio: Callable[[bytes], None],
    on_event: OnEvent,
    sample_rate: int = SPK_RATE,
) -> None:
    """Speak one utterance through Speko streaming TTS, delivering PCM as it arrives."""
    text = speakable(text)
    if not text:
        return
    t0 = time.perf_counter()
    first_audio = True
    config = tts_configure(settings, sample_rate)
    async with websockets.connect(
        f"{settings.router_ws}/tts/stream",
        additional_headers=_headers(settings),
        max_size=2**20,
    ) as ws:
        await ws.send(json.dumps(config))
        await ws.send(json.dumps({"type": "input.append", "text": text}))
        await ws.send(json.dumps({"type": "input.commit"}))
        async for raw in ws:
            if isinstance(raw, bytes):
                if first_audio:
                    first_audio = False
                    on_event("tts_first_audio", ms=round((time.perf_counter() - t0) * 1000))
                on_audio(raw)
                continue
            frame = json.loads(raw)
            kind = frame.get("type")
            if kind == "session.ready":
                route = frame.get("route", {})
                on_event("route", kind="tts", provider=route.get("provider"),
                         model=route.get("model"), region=route.get("region"),
                         ms=round((time.perf_counter() - t0) * 1000))
            elif kind == "utterance.done":
                await ws.send(json.dumps({"type": "session.close"}))
            elif kind == "error":
                raise SpekoError(_error_text(frame))
            elif kind == "session.closed":
                break


BENCHMARKS_URL = "https://api.speko.dev/v1/benchmarks"   # public, no key needed


async def fetch_leaderboard(language: str, limit: int = 6) -> dict[str, list[dict[str, Any]]]:
    """Speko's published rankings (the data routing decides on), latency-first, per stage."""
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
        async with http.post(BENCHMARKS_URL, json={"language": language, "objective": "latency", "limit": limit}) as r:
            r.raise_for_status()
            data = await r.json()
    boards: dict[str, list[dict[str, Any]]] = {}
    for stage in ("stt", "llm", "tts"):
        rows = []
        for m in (data.get(stage) or {}).get("models", []):
            met = m.get("metrics", {})
            if stage == "stt":
                quality = f"{met['wer_stream']:.1f}% WER" if met.get("wer_stream") is not None else ""
                price = f"${met['per_min_usd']}/min" if met.get("per_min_usd") is not None else ""
            elif stage == "llm":
                quality = f"score {met['score']}" if met.get("score") is not None else ""
                price = f"${met['per_1m_output_tokens_usd']}/1M" if met.get("per_1m_output_tokens_usd") is not None else ""
            else:
                q = met.get("natural")
                quality = f"elo {q}" if q is not None else ""
                p = met.get("per_1m_chars_usd")
                price = f"${p}/1M ch" if p is not None else ""
            rows.append({"provider": m.get("provider"), "model": m.get("model"),
                         "latency_ms": met.get("latency_ms") or met.get("ttfb_ms"), "quality": quality, "price": price})
        boards[stage] = rows
    return boards


class WarmTTS:
    """One long-lived TTS stream reused across utterances: skips ~600 ms of connect+route per reply."""

    def __init__(self, settings: Settings, on_event: OnEvent, sample_rate: int = SPK_RATE) -> None:
        self._s = settings
        self._on_event = on_event
        self._rate = sample_rate
        self._ws: Any = None
        self._opening: asyncio.Task | None = None
        self._pinned = settings.tts_pin is not None

    async def _open(self) -> Any:
        try:
            return await self._open_once(self._pinned)
        except SpekoError as exc:
            if not self._pinned:
                raise
            # The pinned voice's provider is down: keep talking in another voice rather than go silent.
            self._on_event("log", text=f"pinned voice unavailable ({exc}); using auto routing", level="warn")
            self._pinned = False
            return await self._open_once(False)

    async def _open_once(self, pinned: bool) -> Any:
        t0 = time.perf_counter()
        ws = await websockets.connect(
            f"{self._s.router_ws}/tts/stream", additional_headers=_headers(self._s), max_size=2**20)
        await ws.send(json.dumps(tts_configure(self._s, self._rate, pinned)))
        while True:
            frame = json.loads(await ws.recv())
            if frame.get("type") == "session.ready":
                route = frame.get("route", {})
                self._on_event("route", kind="tts", provider=route.get("provider"), model=route.get("model"),
                               region=route.get("region"), ms=round((time.perf_counter() - t0) * 1000))
                return ws
            if frame.get("type") == "error":
                await ws.close()
                raise SpekoError(_error_text(frame))

    def prewarm(self) -> None:
        if self._ws is None and self._opening is None:
            self._opening = asyncio.create_task(self._open())

    async def _socket(self) -> Any:
        if self._ws is not None:
            return self._ws
        self.prewarm()                    # no-op when a warm socket is already opening or opened
        assert self._opening is not None
        try:
            self._ws = await self._opening
        finally:
            self._opening = None
        return self._ws

    async def drop(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def speak(self, text: str, on_audio: Callable[[bytes], None]) -> None:
        segments: asyncio.Queue[str | None] = asyncio.Queue()
        segments.put_nowait(text)
        segments.put_nowait(None)
        await self.speak_stream(segments, on_audio)

    async def speak_stream(self, segments: "asyncio.Queue[str | None]", on_audio: Callable[[bytes], None]) -> None:
        """Speak sentences as they arrive on `segments` (None ends the turn).

        The first sentence is committed the moment it exists, so it plays while the LLM is still writing.
        Later sentences wait for the utterance in flight to finish (providers reject overlapping commits)
        and go out together as one utterance.
        """
        taken: list[str] = []            # segments already pulled from the queue, replayed after a reconnect
        ended = False
        for attempt in (1, 2):           # an idle socket may have been closed by the Router
            ws = await self._socket()
            sent = done = 0
            finished = False
            first = True
            t_sent = time.perf_counter()
            backlog = " ".join(taken)
            idle = asyncio.Event()
            idle.set()

            async def send(text: str) -> None:
                nonlocal sent, t_sent
                await idle.wait()
                idle.clear()
                if sent == 0:
                    t_sent = time.perf_counter()
                await ws.send(json.dumps({"type": "input.append", "text": text}))
                await ws.send(json.dumps({"type": "input.commit"}))
                sent += 1

            async def pump() -> None:
                nonlocal finished, ended
                if backlog:
                    await send(backlog)
                while not ended:
                    batch = [await segments.get()]
                    if batch[0] is not None:
                        await idle.wait()          # gather everything written while the last one played
                        while not segments.empty():
                            batch.append(segments.get_nowait())
                    if None in batch:
                        ended = True
                        batch = batch[: batch.index(None)]
                    text = " ".join(t for t in (speakable(b) for b in batch) if t)
                    if text:
                        taken.append(text)
                        await send(text)
                finished = True

            sender = asyncio.create_task(pump())
            try:
                while not (finished and done >= sent):
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.05)
                    except asyncio.TimeoutError:
                        if sender.done() and sender.exception():
                            raise sender.exception()
                        continue
                    if isinstance(raw, bytes):
                        if first:
                            first = False
                            self._on_event("tts_first_audio", ms=round((time.perf_counter() - t_sent) * 1000))
                        on_audio(raw)
                        continue
                    frame = json.loads(raw)
                    kind = frame.get("type")
                    if kind == "utterance.done":
                        done += 1
                        if done >= sent:
                            idle.set()
                    elif kind == "error":
                        raise SpekoError(_error_text(frame))
                    elif kind == "session.closed":
                        raise websockets.ConnectionClosed(None, None)
                return
            except asyncio.CancelledError:
                sender.cancel()
                await self.drop()        # mid-utterance barge-in: the stream state is unknown, start fresh
                raise
            except (websockets.ConnectionClosed, OSError, SpekoError):
                sender.cancel()
                await self.drop()        # an errored stream is finished either way: never reuse it
                if attempt == 2 or not first:
                    raise                # audio already played: don't repeat half a sentence
            finally:
                if self._ws is None:
                    self.prewarm()

    async def close(self) -> None:
        if self._opening:
            self._opening.cancel()
        await self.drop()


TRIAGE_PROMPT = """You are the voice of Jarvis, a desktop assistant. A separate agent ("the hands") \
can operate this Windows PC: run shell commands, read and edit files and code, browse the web, open apps.

Reply in exactly this line format and nothing else (your reply is streamed to speech as you write it):
MODE: answer | task | stop
SAY: <the words to speak>
TASK: <only for MODE task: the request restated clearly and completely for the agent>

- answer: you can answer right now from general knowledge or small talk (greetings, definitions, quick \
facts that don't change). SAY is under 40 words, spoken style.
- task: anything that needs the computer, files, code, the internet, the current date/time, or current \
information. SAY is a short acknowledgement, at most 8 words.
- stop: the user asks to stop, cancel or abort what is running. SAY: Stopping.

Example:
MODE: task
SAY: Right away, sir.
TASK: Open https://github.com/pulls in the default browser and summarise the open pull requests.

Personality: a calm, precise British butler of an AI, with dry, understated wit. Address the user as \
"sir" now and then (not every line). Acknowledgements sound like "Right away, sir." or "On it." \
Speak in the same language the user used. No markdown."""


class FastBrain:
    """Instant replies through the Speko Router's OpenAI-compatible endpoint."""

    def __init__(self, settings: Settings, on_event: OnEvent) -> None:
        self._s = settings
        self._on_event = on_event
        self._client = AsyncOpenAI(base_url=settings.router_http, api_key=settings.speko_key or "missing")
        self._history: list[dict[str, str]] = []

    def remember(self, role: str, text: str) -> None:
        self._history.append({"role": role, "content": text})
        del self._history[:-12]

    def _messages(self, text: str, agent_busy: bool, context: str) -> list[dict[str, str]]:
        note = " (The agent is currently busy with an earlier task.)" if agent_busy else ""
        if context:
            note += ("\n\nLive Claude Code sessions on this PC (other coding agents the user runs). Answer "
                     "questions about them directly in answer mode, summarising briefly:\n" + context)
        return [{"role": "system", "content": TRIAGE_PROMPT + note}, *self._history, {"role": "user", "content": text}]

    async def triage_stream(self, text: str, agent_busy: bool, context: str = "") -> AsyncIterator[tuple[str, str]]:
        """Stream the triage reply. Yields ("mode", m), then ("say", chunk)..., then ("task", t) last.

        Speech starts on the first SAY words instead of after the whole reply (~400 ms sooner).
        """
        t0 = time.perf_counter()
        buf = ""
        mode: str | None = None
        said = 0                      # chars of SAY already yielded
        async with self._client.chat.completions.with_streaming_response.create(
            model=self._s.fast_model,
            messages=self._messages(text, agent_busy, context),
            max_tokens=300,
            reasoning_effort="none",
            stream=True,
            extra_headers={"Idempotency-Key": str(uuid.uuid4())},
        ) as resp:
            headers = resp.headers
            first = True
            async for chunk in await resp.parse():
                delta = chunk.choices[0].delta.content if chunk.choices else None
                if not delta:
                    continue
                if first:
                    first = False
                    self._on_event("route", kind="llm", provider=headers.get("speko-provider"),
                                   model=headers.get("speko-model") or chunk.model,
                                   region=headers.get("speko-region"), ms=round((time.perf_counter() - t0) * 1000))
                buf += delta
                if mode is None:
                    m = re.search(r"MODE:\s*(answer|task|stop)\b", buf, re.I)
                    if m:
                        mode = m.group(1).lower()
                        yield "mode", mode
                if mode is not None:
                    say = _say_part(buf, final=False)
                    if say is not None and len(say) > said:
                        yield "say", say[said:]
                        said = len(say)
        # end of stream: flush the rest
        if mode is None:
            mode, buf = _fallback_parse(buf)
            yield "mode", mode
        say = _say_part(buf, final=True) or ""
        if len(say) > said:
            yield "say", say[said:]
        task = re.search(r"TASK:\s*(.+)", buf, re.S)
        yield "task", (task.group(1).strip() if task else text) if mode == "task" else ""


def _say_part(buf: str, final: bool) -> str | None:
    """The SAY text written so far, holding back a few chars that might be the start of 'TASK:'."""
    start = re.search(r"SAY:\s*", buf)
    if not start:
        return None
    rest = buf[start.end():]
    end = re.search(r"\n\s*TASK:", rest)
    if end:
        return rest[:end.start()].strip()
    if final:
        return rest.strip()
    nl = rest.rfind("\n")
    if nl >= 0 and "TASK:".startswith(rest[nl + 1:].strip()[:5]):
        rest = rest[:nl]          # the last line may be the beginning of "TASK:"; wait for more
    return rest.rstrip()


def _fallback_parse(buf: str) -> tuple[str, str]:
    """The model ignored the line format (e.g. sent JSON). Recover what we can."""
    match = re.search(r"\{.*\}", buf, re.S)
    try:
        data = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        data = {}
    mode = data.get("mode") if data.get("mode") in ("answer", "task", "stop") else "task"
    say = data.get("say") or ("On it." if mode == "task" else buf.strip())
    task = data.get("task") or ""
    return mode, f"SAY: {say}\nTASK: {task}"
