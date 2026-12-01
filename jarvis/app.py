"""Jarvis orchestrator: push-to-talk -> Speko STT -> fast triage -> Claude hands -> Speko TTS."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from .agent import Hands
from .agents import AgentWatcher
from .audio import Mic, Player
from .config import Settings
from .events import Bus
from .speko import FastBrain, SpekoError, WarmTTS, fetch_leaderboard, transcribe

def _same(a: str, b: str) -> bool:
    """Same words, ignoring case and punctuation (live and final transcripts differ in punctuation)."""
    norm = lambda s: re.sub(r"[^\w\s]", "", s.lower()).split()  # noqa: E731
    return norm(a) == norm(b)


AGENT_Q = re.compile(r"\b(agents?|sessions?|claude|working on|busy|агент|сесси|клод)", re.I)
SENTENCE_END = re.compile(r"[.!?…](?=\s)|(?<=.{90})[,;:—](?=\s)")
YES = re.compile(r"\b(yes|yeah|yep|sure|do it|go ahead|confirm|да|давай|подтверждаю|ага|ок|окей)\b", re.I)


class Jarvis:
    def __init__(self, settings: Settings, bus: Bus) -> None:
        self.s = settings
        self.bus = bus
        self.loop = asyncio.get_running_loop()
        self.mic: Mic | None = None
        self.player: Player | None = None
        self.brain = FastBrain(settings, self._on_speko)
        self.hands = Hands(settings, bus, self._confirm)
        self.tts = WarmTTS(settings, self._on_speko)
        self.watcher = AgentWatcher(bus, self.hands.session_ids)
        self._speech: asyncio.Queue[str] = asyncio.Queue()
        self._speaking: asyncio.Task | None = None
        self._listen_task: asyncio.Task | None = None
        self._pending_confirm: asyncio.Future[bool] | None = None
        self._released_at: float | None = None
        self._turn: dict[str, Any] = {}
        self._partial = ""               # live transcript of the current utterance
        self._spec: tuple[str, asyncio.Future, asyncio.Task] | None = None
        self._tasks: set[asyncio.Task] = set()
        self._state = "booting"
        self.wake_ready = False
        self._conversation = False       # inside a voice conversation: listen again after each reply
        self.wake_detector: Any = None

    # ---- lifecycle -------------------------------------------------------
    async def start(self) -> None:
        try:
            self.mic = Mic(self.loop, lambda lvl: self.bus.emit("level", source="mic", value=round(lvl, 3)),
                           device=self.s.mic, agc=self.s.mic_agc)
            self.player = Player(lambda lvl: self._on_out_level(lvl), self.loop)
            self.bus.log_line(f"mic: {self.mic.name}")
            self.mic.on_endpoint = self.ptt_up    # hands-free turns end on a pause
        except Exception as exc:  # no audio device: HUD text input still works
            self.bus.log_line(f"audio unavailable: {exc}", "error")
        if not self.s.has_speko:
            self.bus.log_line("SPEKO_API_KEY is missing: voice is off until you add it to .env", "error")
        if self.mic and self.s.has_speko and self.s.wake.lower() != "off":
            # Before any worker threads start: loading onnxruntime/scipy while the session watcher's
            # thread was running crashed the process on Windows (access violation).
            self._start_wake()
        self._spawn(self._speech_worker())
        self._spawn(self._vitals())
        self._spawn(self.watcher.run())
        self._spawn(self._leaderboard())
        if self.s.has_speko:
            self.tts.prewarm()
        self.set_state("idle")
        self.bus.log_line(f"online. hold {self.s.hotkey.upper()} or SPACE in the HUD to talk")

    async def stop(self) -> None:
        if self.wake_detector:
            self.wake_detector.close()
        await self.tts.close()
        await self.hands.close()
        for dev in (self.mic, self.player):
            if dev:
                dev.close()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(self._report_crash)
        return task

    def _report_crash(self, task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception():
            self.bus.emit("error", text=f"{type(task.exception()).__name__}: {task.exception()}")

    def _start_wake(self) -> None:
        """Start the local wake-word process; it reports back when its model is loaded."""
        from .wake import WakeWord

        assert self.mic
        phrase = self.s.wake.replace("_", " ")
        call = self.loop.call_soon_threadsafe

        def ready() -> None:
            self.wake_ready = True
            self.bus.emit("wake_ready", phrase=phrase)
            self.bus.log_line(f'wake word armed: say "{phrase}"')

        try:
            self.wake_detector = WakeWord(
                self.s.wake, self.s.wake_threshold,
                on_wake=lambda score: call(self.wake, score),
                suppressed=self._wake_suppressed,
                on_ready=lambda: call(ready),
                on_error=lambda msg: call(self.bus.log_line,
                                          f"wake word unavailable ({msg}); push-to-talk still works", "warn"))
        except Exception as exc:
            self.bus.log_line(f"wake word unavailable ({exc}); push-to-talk still works", "warn")
            return
        self.mic.on_frame = self.wake_detector.feed
        self.mic.on_endpoint = self.ptt_up
        self.wake_detector.on_peak = lambda p: call(lambda: self.bus.emit("wake_peak", score=round(p, 3)))

    def _wake_suppressed(self, score: float) -> bool:
        """While Jarvis is talking, his own voice from the speakers reaches the mic, so only a confident
        "Hey Jarvis" interrupts him then (runs on the wake-events thread)."""
        speaking = bool(self.player and time.monotonic() - self.player.last_audio < 0.6)
        return speaking and score < 0.85

    def wake(self, score: float) -> None:
        """'Hey Jarvis' heard: chime, then record hands-free until the user pauses."""
        if not self.mic or self.mic.recording:
            return
        self.barge_in()
        self.bus.emit("wake", score=round(score, 3))
        self.bus.log_line(f'"hey jarvis" heard ({score:.2f}), listening')
        if self.player:
            self.player.chime()
        self._conversation = True
        self.mic.start_recording(handsfree=True)
        self.set_state("listening")
        self._listen_task = self._spawn(self._listen())

    async def _leaderboard(self) -> None:
        """Speko's published rankings, refreshed every 30 minutes, for the routing panel."""
        while True:
            try:
                boards = await fetch_leaderboard(self.s.language)
                pin = self.s.tts_pin
                self.bus.emit("leaderboard", boards=boards, language=self.s.language,
                              tts_pin={"provider": pin[0], "model": pin[1]} if pin else None)
            except Exception as exc:
                self.bus.log_line(f"speko benchmarks unavailable: {exc}", "warn")
            await asyncio.sleep(1800)

    async def _vitals(self) -> None:
        """Live machine telemetry for the HUD."""
        import psutil

        psutil.cpu_percent(None)
        anchor = self.s.workspace.anchor or "/"
        net0 = psutil.net_io_counters()
        while True:
            await asyncio.sleep(2)
            net = psutil.net_io_counters()
            disk = psutil.disk_usage(anchor)
            self.bus.emit(
                "vitals",
                cpu=round(psutil.cpu_percent(None)),
                ram=round(psutil.virtual_memory().percent),
                disk_free_gb=round(disk.free / 1e9, 1),
                disk_pct=round(disk.percent),
                disk_name=anchor.rstrip("\\/") or "/",
                net_kbps=round((net.bytes_recv + net.bytes_sent - net0.bytes_recv - net0.bytes_sent) / 2048),
                procs=len(psutil.pids()),
            )
            net0 = net

    # ---- state & events -------------------------------------------------
    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.bus.emit("state", state=state)

    def _settle(self) -> None:
        if self._speaking or not self._speech.empty():
            self.set_state("speaking")
        elif self.hands.busy:
            self.set_state("working")
        elif self.mic and self.mic.recording:
            self.set_state("listening")
        else:
            self.set_state("idle")

    def _on_out_level(self, level: float) -> None:
        if level > 0.001:
            self.bus.emit("level", source="out", value=round(level, 3))

    def _on_speko(self, type_: str, **data: Any) -> None:
        if type_ == "partial":
            self._partial = data.get("text", "")
        if type_ == "tts_first_audio" and self._released_at is not None:
            latency = round((time.perf_counter() - self._released_at) * 1000)
            self._released_at = None
            self.bus.emit("stats", last_latency_ms=latency)
            self.bus.emit("timing", total_ms=latency, tts_ms=data.get("ms"), **self._turn)
            self._turn = {}
        self.bus.emit(type_, **data)

    # ---- push to talk ---------------------------------------------------
    def ptt_down(self) -> None:
        if not self.mic or not self.s.has_speko or self.mic.recording:
            return
        self.barge_in()
        self._conversation = True
        self.mic.start_recording()
        self.set_state("listening")
        self._listen_task = self._spawn(self._listen())

    def end_conversation(self) -> None:
        """Typed commands don't open a listening window afterwards."""
        self._conversation = False

    def mark_turn_end(self) -> None:
        """Start the voice-to-voice latency clock (end of the user's turn)."""
        self._released_at = time.perf_counter()

    def ptt_up(self) -> None:
        if self.mic and self.mic.recording:
            self.mark_turn_end()
            self.mic.stop_recording()
            self.set_state("thinking")
            # Speculate: the live transcript is almost always the final one, so start the LLM now
            # (~500 ms before STT finalizes) and only let it speak once the final transcript agrees.
            if self._partial and not (self._pending_confirm and not self._pending_confirm.done()):
                gate: asyncio.Future[bool] = self.loop.create_future()
                self._spec = (self._partial, gate, self._spawn(self.handle(self._partial, gate=gate)))

    def barge_in(self) -> None:
        """Stop talking immediately (the user started speaking)."""
        while not self._speech.empty():
            self._speech.get_nowait()
        if self._speaking:
            self._speaking.cancel()
        if self.player:
            self.player.clear()

    async def _listen(self, followup: bool = False) -> None:
        assert self.mic
        self._partial, self._spec = "", None
        try:
            text = await transcribe(self.s, self.mic.chunks(), self._on_speko)
        except (SpekoError, OSError) as exc:
            self.mic.stop_recording()
            self.bus.emit("error", text=f"speech-to-text failed: {exc}")
            text = ""
        spec, self._spec = self._spec, None
        if self._released_at is not None:
            self._turn = {"stt_ms": round((time.perf_counter() - self._released_at) * 1000)}
        if spec is not None:
            guess, gate, task = spec
            if text and _same(guess, text):
                self._turn["speculative"] = True
                gate.set_result(True)             # the early start stands
                return
            gate.set_result(False)                # heard something else: drop the guess
            self.bus.emit("spec_miss", guess=guess, final=text)
        if not text:
            if followup:
                # Silence ends the conversation ("Hey Jarvis" starts a new one), unless the hands are still
                # working: then the next window opens after the result is spoken.
                if not self.hands.busy:
                    self._conversation = False
                    self.bus.emit("conversation_end")
            else:
                self.bus.log_line("heard nothing")
            self._settle()
            return
        await self.handle(text)

    # ---- the conversation ------------------------------------------------
    async def handle(self, text: str, gate: "asyncio.Future[bool] | None" = None) -> None:
        """One user turn. With `gate`, the LLM starts at once but nothing is said or done until the gate
        resolves True (the final transcript matched this speculative one)."""
        if gate is None:
            self.bus.emit("user", text=text)
            if self._pending_confirm and not self._pending_confirm.done():
                self._pending_confirm.set_result(bool(YES.search(text)))
                return
        self.set_state("thinking")
        t0 = time.perf_counter()
        # Only pay for the agents digest in the prompt when the question is about agents.
        context = self.watcher.summary() if AGENT_Q.search(text) else ""
        events: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
        first_token: list[float] = []

        async def produce() -> None:
            try:
                async for ev in self.brain.triage_stream(text, self.hands.busy, context):
                    if ev[0] == "say" and not first_token:
                        first_token.append(time.perf_counter())
                    events.put_nowait(ev)
            except Exception as exc:
                events.put_nowait(("error", str(exc)))
            finally:
                events.put_nowait(None)

        producer = asyncio.create_task(produce())
        if gate is not None:
            try:
                confirmed = await gate
            except asyncio.CancelledError:
                producer.cancel()
                raise
            if not confirmed:
                producer.cancel()
                return
            self.bus.emit("user", text=text)

        mode, said, task, pending = "task", "", "", ""
        segments: asyncio.Queue[str | None] | None = None
        try:
            while (event := await events.get()) is not None:
                kind, value = event
                if kind == "error":
                    raise RuntimeError(value)
                if kind == "mode":
                    mode = value
                    if mode == "stop":
                        await self.hands.interrupt()
                    segments = self._open_speech()
                elif kind == "say":
                    if not said and first_token:
                        self._turn["llm_ms"] = round((first_token[0] - t0) * 1000)
                    said += value
                    pending += value
                    self.bus.emit("jarvis_partial", text=said.strip())
                    # hand each finished sentence to the voice while the model keeps writing
                    while (m := SENTENCE_END.search(pending)) and segments is not None:
                        segments.put_nowait(pending[:m.end()])
                        pending = pending[m.end():]
                elif kind == "task":
                    task = value
        except Exception as exc:
            self.bus.emit("error", text=f"fast brain failed ({exc}); sending to the hands")
            mode = "task"
        finally:
            if segments is None:
                segments = self._open_speech()
            if pending.strip():
                segments.put_nowait(pending)
            segments.put_nowait(None)
        said = said.strip()
        if said:
            self.bus.emit("jarvis", text=said)
        self.brain.remember("user", text)
        if said:
            self.brain.remember("assistant", said)
        if mode == "task":
            self._spawn(self._run_task(task or text))
        self._settle()

    def _open_speech(self) -> "asyncio.Queue[str | None]":
        """A sentence stream for the speech worker; sentences put on it are spoken as they arrive."""
        q: asyncio.Queue[str | None] = asyncio.Queue()
        if self.player and self.s.has_speko:
            self._speech.put_nowait(q)
            self._settle()
        return q

    async def _run_task(self, task: str) -> None:
        if self.hands.busy:
            self.bus.log_line("queued behind the current task")
        started = time.perf_counter()
        self.set_state("working")
        self.bus.emit("task", status="started", text=task)
        try:
            summary, result = await self.hands.run(task)
        except Exception as exc:
            self.bus.emit("error", text=f"agent failed: {exc}")
            self.say("I hit an error while doing that. Check the log.")
            self._settle()
            return
        stats = self.bus.snapshot["stats"]
        cost = (result.total_cost_usd if result and result.total_cost_usd is not None else stats["cost_usd"])
        if result is not None and result.is_error:
            self.bus.emit("error", text=f"agent: {summary}")
            self.bus.emit("stats", cost_usd=round(cost, 4))
            self.bus.emit("task", status="failed", text=task)
            self.say("That didn't work. The details are in the log.")
            self._settle()
            return
        self.bus.emit("stats", tasks=stats["tasks"] + 1, cost_usd=round(cost, 4))
        self.bus.emit("task", status="done", text=task,
                      seconds=round(time.perf_counter() - started, 1))
        self.brain.remember("assistant", summary)
        self.say(summary)
        self._settle()

    async def _confirm(self, command: str) -> bool:
        self._pending_confirm = self.loop.create_future()
        self._conversation = True                 # the answer can come hands-free, right after the question
        self.say("This one needs your OK, sir. Yes or no?")
        try:
            return await asyncio.wait_for(self._pending_confirm, timeout=60)
        except asyncio.TimeoutError:
            self.say("No answer, so I skipped it.")
            return False
        finally:
            self._pending_confirm = None

    # ---- speech output ---------------------------------------------------
    def say(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self.bus.emit("jarvis", text=text)
        if self.player and self.s.has_speko:      # silent mode: HUD captions only
            self._speech.put_nowait(text)
        self._settle()

    async def _speech_worker(self) -> None:
        while True:
            text = await self._speech.get()
            if not self.player:
                self._settle()
                continue
            if isinstance(text, asyncio.Queue):
                self._speaking = asyncio.create_task(self.tts.speak_stream(text, self.player.feed))
            else:
                self._speaking = asyncio.create_task(self.tts.speak(text, self.player.feed))
            self.set_state("speaking")
            try:
                await self._speaking
                await self.player.drained()
            except asyncio.CancelledError:
                if self.player:
                    self.player.clear()
            except Exception as exc:
                self.bus.emit("error", text=f"text-to-speech failed: {exc}")
            finally:
                self._speaking = None
                self._settle()
            if self._speech.empty():
                self._spawn(self._follow_up())

    async def _follow_up(self) -> None:
        """Conversation mode: after a spoken reply, keep the mic open for a while so the user can
        just keep talking — no "Hey Jarvis", no key. Silence closes the window quietly."""
        if not (self._conversation and self.s.followup_s > 0 and self.mic and self.s.has_speko):
            return
        await asyncio.sleep(0.35)                 # let the last word ring out of the speakers
        if self.mic.recording or self._speaking or not self._speech.empty():
            return
        self.mic.start_recording(handsfree=True, no_speech_s=self.s.followup_s, preroll=False)
        self.bus.emit("followup", seconds=self.s.followup_s)
        self.set_state("listening")
        self._listen_task = self._spawn(self._listen(followup=True))
