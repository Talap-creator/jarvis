"""Microphone capture (16 kHz PCM) and speaker playback (24 kHz PCM) via sounddevice."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import AsyncIterator, Callable

import numpy as np
import sounddevice as sd

MIC_RATE = 16_000
SPK_RATE = 24_000
MIC_BLOCK = MIC_RATE // 20   # 50 ms


def _rms(pcm: bytes) -> float:
    if not pcm:
        return 0.0
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    return float(min(1.0, np.sqrt(np.mean(a * a)) / 6000.0))


def _pick_input(device: str | None) -> int | None:
    """JARVIS_MIC may be a device index or a case-insensitive part of its name."""
    if not device:
        return None
    if device.isdigit():
        return int(device)
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and device.lower() in d["name"].lower():
            return i
    raise ValueError(f"no input device matches JARVIS_MIC={device!r}")


def list_inputs() -> list[str]:
    return [f"{i}: {d['name']}" for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]


class Mic:
    """Always-open input stream; audio is forwarded only while recording.

    While idle, frames go to `on_frame` (the local wake-word detector). In hands-free mode the
    recording ends by itself after a pause (`on_endpoint`), with no key to release.
    """

    PREROLL_BLOCKS = 4           # 200 ms kept from before the wake word fired
    SILENCE_END_S = 0.7          # hands-free: this much quiet after speech ends the turn
    NO_SPEECH_S = 5.0            # hands-free: give up if nothing is said
    MAX_TURN_S = 25.0
    AGC_TARGET = 0.3             # speech level to aim for (rms / 6000)
    MAX_GAIN = 8.0

    def __init__(self, loop: asyncio.AbstractEventLoop, on_level: Callable[[float], None],
                 device: str | None = None, agc: bool = True) -> None:
        self._loop = loop
        self._on_level = on_level
        self.agc = agc
        self._peak = 0.0
        self._queue: asyncio.Queue[bytes | None] | None = None
        self.on_frame: Callable[[bytes], None] | None = None
        self.on_endpoint: Callable[[], None] | None = None
        self._preroll: deque[bytes] = deque(maxlen=self.PREROLL_BLOCKS)
        self._handsfree = False
        self._no_speech_s = self.NO_SPEECH_S
        self._noise = 0.02
        self._vad_started = self._vad_last_voice = self._vad_t0 = 0.0
        self._stream = sd.RawInputStream(
            samplerate=MIC_RATE, channels=1, dtype="int16", device=_pick_input(device),
            blocksize=MIC_BLOCK, callback=self._callback,
        )
        self.name = sd.query_devices(self._stream.device)["name"]
        self._stream.start()

    def _agc(self, data: bytes) -> bytes:
        """Automatic gain: bring quiet microphones up to a speech level the wake word and STT like.
        Instant attack (a loud frame lowers the gain on that same frame), ~2 s release."""
        raw = _rms(data)
        self._peak = max(self._peak * 0.985, raw)
        gain = min(self.MAX_GAIN, max(1.0, self.AGC_TARGET / max(self._peak, 0.004)))
        if gain <= 1.05:
            return data
        a = np.frombuffer(data, dtype=np.int16).astype(np.float32) * gain
        return np.clip(a, -32768, 32767).astype(np.int16).tobytes()

    def _callback(self, indata, frames, time_info, status) -> None:  # audio thread
        data = bytes(indata)
        if self.agc:
            data = self._agc(data)
        level = _rms(data)
        self._loop.call_soon_threadsafe(self._on_level, level)
        q = self._queue
        if q is None:
            self._noise = 0.98 * self._noise + 0.02 * min(level, 0.2)   # track the room's noise floor
            self._preroll.append(data)
            if self.on_frame:
                self.on_frame(data)
            return
        self._loop.call_soon_threadsafe(q.put_nowait, data)
        if self._handsfree:
            self._endpoint(level)

    def _endpoint(self, level: float) -> None:
        now = time.monotonic()
        if now - self._vad_t0 < 0.3:
            return                    # the "listening" chime is still ringing in the room
        if level > max(0.03, self._noise * 4):
            self._vad_last_voice = now
            if not self._vad_started:
                self._vad_started = now
        done = (
            (self._vad_started and now - self._vad_last_voice > self.SILENCE_END_S)
            or (not self._vad_started and now - self._vad_t0 > self._no_speech_s)
            or now - self._vad_t0 > self.MAX_TURN_S
        )
        if done and self.on_endpoint:
            self._handsfree = False
            self._loop.call_soon_threadsafe(self.on_endpoint)

    def start_recording(self, handsfree: bool = False, no_speech_s: float | None = None,
                        preroll: bool = True) -> None:
        q: asyncio.Queue[bytes | None] = asyncio.Queue()
        if handsfree:
            if preroll:
                for block in self._preroll:  # the words right after "Hey Jarvis" may already be in here
                    q.put_nowait(block)
            self._no_speech_s = no_speech_s or self.NO_SPEECH_S
            self._vad_t0 = time.monotonic()
            self._vad_started = self._vad_last_voice = 0.0
            self._handsfree = True
        self._preroll.clear()
        self._queue = q

    def stop_recording(self) -> None:
        self._handsfree = False
        q, self._queue = self._queue, None
        if q is not None:
            q.put_nowait(None)

    @property
    def recording(self) -> bool:
        return self._queue is not None

    async def chunks(self) -> AsyncIterator[bytes]:
        q = self._queue
        if q is None:
            return
        while (chunk := await q.get()) is not None:
            yield chunk

    def close(self) -> None:
        self._stream.stop()
        self._stream.close()


class Player:
    """Streaming PCM player: feed() bytes as they arrive, clear() to barge in."""

    def __init__(self, on_level: Callable[[float], None], loop: asyncio.AbstractEventLoop) -> None:
        self._buf = bytearray()
        self._lock = threading.Lock()
        self.last_audio = 0.0     # monotonic time the speaker last played sound (wake-word echo guard)
        self._on_level = on_level
        self._loop = loop
        self._stream = sd.RawOutputStream(
            samplerate=SPK_RATE, channels=1, dtype="int16",
            blocksize=SPK_RATE // 50, callback=self._callback,
        )
        self._stream.start()

    def _callback(self, outdata, frames, time_info, status) -> None:  # audio thread
        need = frames * 2
        with self._lock:
            chunk = bytes(self._buf[:need])
            del self._buf[:need]
        level = _rms(chunk)
        if chunk:
            self.last_audio = time.monotonic()
        if len(chunk) < need:
            chunk += b"\x00" * (need - len(chunk))
        outdata[:] = chunk
        self._loop.call_soon_threadsafe(self._on_level, level)

    def feed(self, pcm: bytes) -> None:
        with self._lock:
            self._buf.extend(pcm)

    def chime(self) -> None:
        """A short rising two-tone blip: 'I'm listening'."""
        tones = []
        for freq, dur in ((880, 0.07), (1320, 0.09)):
            t = np.arange(int(SPK_RATE * dur)) / SPK_RATE
            env = np.minimum(1, np.minimum(t, dur - t) * 60)          # 16 ms fades, no clicks
            tones.append(0.22 * env * np.sin(2 * np.pi * freq * t))
        self.feed((np.concatenate(tones) * 32767).astype(np.int16).tobytes())

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._buf)

    async def drained(self) -> None:
        while self.pending:
            await asyncio.sleep(0.03)

    def close(self) -> None:
        self._stream.stop()
        self._stream.close()
