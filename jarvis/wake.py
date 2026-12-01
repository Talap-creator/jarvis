"""Always-on wake word ("Hey Jarvis") with openWakeWord, running locally on the CPU.

Audio never leaves the machine until the wake word fires; only then does Jarvis stream to Speko STT.
The model runs in its own process: onnxruntime next to the PortAudio threads in one process crashed
on Windows (access violation), and a separate process also keeps a model fault from taking Jarvis down.
"""

from __future__ import annotations

import multiprocessing as mp
import queue
import threading
from typing import Callable

FRAME = 1280   # 80 ms at 16 kHz, the chunk size openWakeWord is trained on


def _detector(model_name: str, threshold: float, frames: "mp.Queue[bytes]", events: "mp.Queue[tuple]") -> None:
    """Child process: read PCM, report ("ready",), ("wake", score) or ("error", message)."""
    import time

    import numpy as np

    try:
        from openwakeword.model import Model
        from openwakeword.utils import download_models

        download_models(model_names=[model_name])          # no-op once the files are cached
        model = Model(wakeword_models=[model_name], inference_framework="onnx")
    except Exception as exc:  # noqa: BLE001 - report anything to the parent
        events.put(("error", f"{type(exc).__name__}: {exc}"))
        return
    events.put(("ready",))
    buf = np.empty(0, dtype=np.int16)
    quiet_until = 0.0
    peak, peak_t = 0.0, time.monotonic()
    while True:
        pcm = frames.get()
        if pcm is None:
            return
        buf = np.concatenate([buf, np.frombuffer(pcm, dtype=np.int16)])
        while len(buf) >= FRAME:
            frame, buf = buf[:FRAME], buf[FRAME:]
            score = max(model.predict(frame).values())
            now = time.monotonic()
            peak = max(peak, score)
            if now - peak_t >= 1.0:                         # near-miss telemetry for tuning the threshold
                if peak >= 0.02:
                    events.put(("peak", float(peak)))
                peak, peak_t = 0.0, now
            if score >= threshold and now >= quiet_until:
                quiet_until = now + 2.0                     # one trigger per phrase
                model.reset()
                events.put(("wake", float(score)))


class WakeWord:
    def __init__(self, model_name: str, threshold: float, on_wake: Callable[[float], None],
                 suppressed: Callable[[float], bool], on_ready: Callable[[], None],
                 on_error: Callable[[str], None]) -> None:
        ctx = mp.get_context("spawn")
        self._frames: mp.Queue = ctx.Queue(maxsize=100)
        self._events: mp.Queue = ctx.Queue()
        # Audio frames are disposable: never let unflushed ones block interpreter exit.
        self._frames.cancel_join_thread()
        self._events.cancel_join_thread()
        self._proc = ctx.Process(target=_detector, name="jarvis-wake", daemon=True,
                                 args=(model_name, threshold, self._frames, self._events))
        self._proc.start()
        self._on_wake, self._suppressed = on_wake, suppressed
        self._on_ready, self._on_error = on_ready, on_error
        self.on_peak: Callable[[float], None] | None = None
        threading.Thread(target=self._listen, name="wake-events", daemon=True).start()

    def feed(self, pcm: bytes) -> None:
        """Called from the audio thread with 16 kHz int16 mono PCM. Never blocks."""
        try:
            self._frames.put_nowait(pcm)
        except queue.Full:
            pass

    def _listen(self) -> None:
        while True:
            try:
                event = self._events.get(timeout=2)
            except queue.Empty:
                if not self._proc.is_alive():
                    self._on_error(f"wake-word process exited (code {self._proc.exitcode})")
                    return
                continue
            try:
                if event[0] == "ready":
                    self._on_ready()
                elif event[0] == "error":
                    self._on_error(event[1])
                    return
                elif event[0] == "wake" and not self._suppressed(event[1]):
                    self._on_wake(event[1])
                elif event[0] == "peak" and self.on_peak:
                    self.on_peak(event[1])
            except Exception as exc:  # noqa: BLE001 - a bad callback must never stop wake detection
                print(f"wake-events: {type(exc).__name__}: {exc}", flush=True)

    def close(self) -> None:
        self._proc.terminate()          # the detector holds no state worth a graceful shutdown
        self._proc.join(timeout=2)
