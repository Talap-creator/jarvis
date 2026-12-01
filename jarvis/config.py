"""Settings, read from the environment and an optional .env file in the repo root."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


# Calm British male voice ("Archie") on Cartesia Sonic 3.6: the fastest British male route we measured.
DEFAULT_TTS = "cartesia/sonic-3.6/ef191366-f52f-447a-a398-ed8c0f2943a1"


@dataclass(frozen=True)
class Settings:
    speko_key: str
    language: str          # BCP-47-ish hint for STT/TTS, e.g. "en", "ru"
    hotkey: str            # global push-to-talk key, held while speaking
    workspace: Path        # where the agent works by default
    agent_model: str       # Claude model for the hands (Agent SDK)
    fast_model: str        # Speko Router model for instant replies
    tts: str               # "provider/model/voice" to pin Jarvis's voice, or "auto"
    mic: str | None        # input device: index or part of its name (default: system default)
    mic_agc: bool          # automatic gain for quiet microphones
    followup_s: float      # conversation mode: listen this long after each reply (0 = off)
    wake: str              # openWakeWord model name ("hey_jarvis"), or "off"
    wake_threshold: float
    host: str
    port: int
    router_http: str = "https://router.speko.dev/v1"
    router_ws: str = "wss://router.speko.dev/v1"

    @property
    def tts_pin(self) -> tuple[str, str, str] | None:
        parts = self.tts.split("/", 2)
        return (parts[0], parts[1], parts[2]) if len(parts) == 3 and all(parts) else None

    @property
    def has_speko(self) -> bool:
        return self.speko_key.startswith("sk_") and len(self.speko_key) > 20


def _env(name: str, default: str = "") -> str:
    """An empty value in .env means "use the default"."""
    return (os.environ.get(name) or "").strip() or default


class ConfigError(ValueError):
    """A setting in the environment or .env is invalid."""


def _port(raw: str) -> int:
    """Parse JARVIS_PORT; only unprivileged TCP ports (1024-65535) are allowed."""
    try:
        port = int(raw)
    except ValueError:
        raise ConfigError(f"JARVIS_PORT must be a whole number between 1024 and 65535, got {raw!r}") from None
    if not 1024 <= port <= 65535:
        raise ConfigError(f"JARVIS_PORT must be between 1024 and 65535, got {port}")
    return port


def load() -> Settings:
    return Settings(
        speko_key=_env("SPEKO_API_KEY"),
        language=_env("JARVIS_LANGUAGE", "en"),
        hotkey=_env("JARVIS_HOTKEY", "f9"),
        workspace=Path(_env("JARVIS_WORKSPACE", str(Path.home()))).expanduser(),
        agent_model=_env("JARVIS_AGENT_MODEL", "claude-opus-5-5"),
        fast_model=_env("JARVIS_FAST_MODEL", "auto:latency"),
        tts=_env("JARVIS_TTS", DEFAULT_TTS),
        mic=_env("JARVIS_MIC") or None,
        mic_agc=_env("JARVIS_MIC_AGC", "on").lower() not in ("off", "0", "false", "no"),
        followup_s=float(_env("JARVIS_FOLLOWUP_S", "8")),
        wake=_env("JARVIS_WAKE", "hey_jarvis"),
        # 0.35: real accented "Hey Jarvis" scored 0.38-0.59 in testing; ordinary speech stays under 0.3
        wake_threshold=float(_env("JARVIS_WAKE_THRESHOLD", "0.35")),
        host=_env("JARVIS_HOST", "127.0.0.1"),
        port=_port(_env("JARVIS_PORT", "8765")),
    )
