<p align="center">
  <img src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12"/>
  <img src="https://img.shields.io/badge/voice-Speko%20Router-22d3ee" alt="Speko Router"/>
  <img src="https://img.shields.io/badge/hands-Claude%20Agent%20SDK-d97757" alt="Claude Agent SDK"/>
  <img src="https://img.shields.io/badge/wake%20word-openWakeWord-34d399" alt="openWakeWord"/>
  <img src="https://img.shields.io/badge/platform-Windows-0078D6?logo=windows&logoColor=white" alt="Windows"/>
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"/>
</p>

# Jarvis — a voice-first desktop agent that actually does things

**Say "Hey Jarvis", ask for anything, and it gets done on your PC: shell commands, code, files, the web, apps. A calm British voice answers in about a second while a Claude agent does the work, and a sci-fi HUD shows every step — which speech providers Speko routed you to, what the agent is touching, and what all your other Claude Code agents are doing right now.**

| | |
|---|---|
| Ears & voice | [Speko Router](https://speko.ai) — streaming STT and TTS, routed per request to the fastest healthy provider, with failover |
| Reflex | Speko-routed LLM — answers small talk instantly and acknowledges tasks within a second |
| Hands | [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk) on Claude Opus 5.5 — shell, files, code, web, apps |
| Wake word | "Hey Jarvis", detected locally with [openWakeWord](https://github.com/dscripka/openWakeWord); nothing leaves the PC until it fires |
| Latency | **~1.0–1.5 s** from end of speech to the first word of the reply (measured, see below) |
| Extras | HUD at `localhost:8765`, an **Agent Ops** wall of live Claude Code sessions, voice-confirmed risky commands |

> **Status: alpha, Windows-first.** Built in a week as a growth-engineering challenge for Speko. It runs real commands on your machine — read the [safety](#safety) section before you point it at anything you care about.

<p align="center">
  <img src="docs/screenshots/hud.jpg" width="860" alt="Jarvis HUD: Speko routing, live waveform, Claude agents, action log"/>
</p>

---

## Problem

Voice assistants talk; coding agents work. You can't do both at once. Siri-style assistants can set a timer but can't fix a failing test. Claude Code can fix the test, but you have to sit at a keyboard, type, and watch a terminal. And once you run three or four agents in parallel, nobody tells you which one is stuck waiting for you.

## Solution

Jarvis puts a fast voice in front of a real agent:

```
"Hey Jarvis, open my pull requests and tell me what needs review"
   │
   ├─ wake word (local) → chime → record until you pause
   ├─ Speko STT (stream) ──► transcript
   ├─ Speko LLM (stream) ──► "Right away, sir."            ← spoken ~1 s after you stop
   │                     └─► task for the agent
   ├─ Claude Agent SDK ───► PowerShell · gh · WebFetch …   ← every step on the HUD
   └─ Speko TTS (stream) ──► "Two pull requests need your review…"
```

The voice layer never blocks on the agent: it answers right away, the agent works in the background, and the summary is spoken when it's done. Meanwhile the HUD and the Agent Ops wall show every Claude Code session on the machine, so you can ask *"Jarvis, what are my agents working on?"* and get an answer in a second.

---

## Screens

<p align="center">
  <img src="docs/screenshots/agent-ops.jpg" width="860" alt="Agent Ops: one live screen per Claude Code session"/>
</p>

| Screen | What it shows |
|---|---|
| **HUD** `/` | Reactive orb, pipeline (MIC → EARS → REFLEX → HANDS → VOICE), **Speko routing** (benchmark top-3 per stage, the route Speko actually picked, latency split STT/LLM/TTS), system vitals, waveform, captions, current objective, action log, agent radar |
| **Agent Ops** `/agents` | One live "screen" per Claude Code session: prompt, every tool call as it happens, replies, errors, working / waiting-for-you status. Made for a second monitor |
| **Demo mode** `?demo` | Scripted data on both screens (tagged DEMO DATA) — no keys, no credits |

---

## Measured latency

End of speech → first audio of the reply, through the real pipeline (synthetic speech in, real Speko calls, Windows 10, Kazakhstan → Speko `eu-central-1`):

| Path | Before tuning | Now |
|---|---|---|
| Push-to-talk, release right away | 2.0–2.8 s | **1.4–1.6 s** |
| Push-to-talk, short pause before release | — | **~1.0 s** |
| Typed command in the HUD | 1.9 s | **1.1 s** |
| "Hey Jarvis", hands-free (includes 0.7 s end-of-turn wait) | — | **1.6–1.9 s** |

What got it there:

1. **Streaming reply.** The fast model writes `MODE / SAY / TASK` lines instead of JSON; the first finished sentence goes to TTS while the model is still writing.
2. **Speculative start.** On key release the LLM starts on the live transcript and only speaks once the final transcript matches (otherwise it reruns).
3. **Warm voice.** One TTS stream stays open between replies — first audio in ~150 ms.

The rest is honest variance: the routed LLM sometimes takes 1.5–2 s, and the STT tail is ~0.5 s.

---

## Architecture

```
┌────────────────────┐   PCM 16 kHz   ┌──────────────────────────────┐
│  Microphone        │───────────────▶│  wake word process           │
│  push-to-talk / F9 │                │  openWakeWord (ONNX, local)  │
└─────────┬──────────┘                └──────────────┬───────────────┘
          │ after wake / while key held              │ "hey jarvis"
          ▼                                          ▼
┌──────────────────────────────────────────────────────────────────────┐
│  Jarvis core (asyncio)                                               │
│  app.py    turn-taking · speculation · barge-in · voice confirmations│
│  speko.py  STT stream · TTS stream (warm) · routed LLM (OpenAI API)  │
│  agent.py  Claude Agent SDK session + permission gate                │
│  agents.py Claude Code session watcher (~/.claude/projects)          │
└───────┬──────────────────────────┬─────────────────────────┬─────────┘
        │ wss / https              │ subprocess              │ WebSocket events
        ▼                          ▼                         ▼
┌────────────────┐       ┌───────────────────┐      ┌──────────────────┐
│  Speko Router  │       │  Claude Code CLI  │      │  HUD / Agent Ops │
│  STT · LLM ·   │       │  (Agent SDK)      │      │  localhost:8765  │
│  TTS providers │       │  tools on your PC │      │                  │
└────────────────┘       └───────────────────┘      └──────────────────┘
```

---

## Quick start

Full step-by-step guide: **[docs/SETUP.md](docs/SETUP.md)** · по-русски: **[docs/SETUP.ru.md](docs/SETUP.ru.md)**

### 3 commands (Windows, Python 3.12)

```powershell
git clone https://github.com/Talap-creator/jarvis.git; cd jarvis
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1   # venv, dependencies, .env
.\.venv\Scripts\python -m jarvis                             # HUD opens at http://127.0.0.1:8765
```

Put two keys in `.env` first:

| Key | Where |
|---|---|
| `SPEKO_API_KEY` | [platform.speko.ai](https://platform.speko.ai) → API keys |
| `ANTHROPIC_API_KEY` | [console.anthropic.com](https://console.anthropic.com) → API keys |

Then check the voice stack end to end (synthesizes a sentence, transcribes it back, asks the LLM, prints the routes):

```powershell
.\.venv\Scripts\python -m jarvis --selftest
```

### Use it

| Action | How |
|---|---|
| Talk, hands-free | Say **"Hey Jarvis"**, then the request; a chime confirms, a pause ends the turn |
| Keep talking | After each reply Jarvis listens for ~8 s more — just continue, no wake word; silence ends the conversation |
| Talk, push-to-talk | Hold **F9** anywhere, or **SPACE** / click the orb in the HUD |
| Type | Command bar at the bottom of the HUD |
| Interrupt | Start talking, press **Esc**, click **STOP**, or say "stop" |
| Watch your agents | `http://127.0.0.1:8765/agents`, or ask "what are my agents working on?" |

Things to try: *"open GitHub"*, *"what's eating my disk space?"*, *"find the TODOs in my jarvis repo and fix the easy ones"*, *"what are my Claude agents doing?"*

### Configuration

Everything lives in `.env` (see [.env.example](.env.example)):

| Variable | Default | |
|---|---|---|
| `JARVIS_LANGUAGE` | `en` | speech language hint (`en`, `ru`, …) |
| `JARVIS_WAKE` / `JARVIS_WAKE_THRESHOLD` | `hey_jarvis` / `0.35` | wake word model, or `off` |
| `JARVIS_FOLLOWUP_S` | `8` | conversation mode: listen this long after each reply (`0` = off) |
| `JARVIS_MIC_AGC` | `on` | automatic gain for quiet microphones |
| `JARVIS_HOTKEY` | `f9` | global push-to-talk key |
| `JARVIS_MIC` | system default | microphone index or name part (`python -m jarvis --mics`) |
| `JARVIS_TTS` | Cartesia Sonic 3.6, British male | `provider/model/voice`, or `auto` |
| `JARVIS_WORKSPACE` | home folder | where the agent starts |
| `JARVIS_AGENT_MODEL` | `claude-opus-5-5` | Claude model for the hands |
| `JARVIS_FAST_MODEL` | `auto:latency` | Speko Router model for instant replies |
| `JARVIS_AGENTS_ONLY` / `JARVIS_AGENTS_WINDOW_MIN` | all / `360` | limit the agent dashboard (useful before screen recording) |

---

## Safety

The agent runs commands on your machine with your permissions.

- **Auto-approved:** reading, searching, editing files, web lookups.
- **Voice-confirmed:** shell commands that match destructive patterns — deleting files, `git push`, `git reset --hard`, killing processes, shutdown, registry edits, `npm publish`, `Invoke-Expression` (see `RISKY` in [`jarvis/agent.py`](jarvis/agent.py)). Jarvis asks, you say "yes" or "no"; no answer in 60 s means no.
- **Privacy:** the wake word runs locally; audio goes to Speko only after it fires or while you hold the key. The Agent Ops wall shows your real Claude Code prompts — narrow it with `JARVIS_AGENTS_ONLY` before recording.
- Point `JARVIS_WORKSPACE` at the folder you actually want it to work in.

---

## Project layout

```
jarvis/
  app.py       orchestrator: wake/push-to-talk, speculative start, streaming speech, barge-in, confirmations
  speko.py     Speko Router: STT stream, warm TTS stream, streaming LLM triage, benchmarks
  agent.py     Claude Agent SDK session with the voice-safe permission gate
  agents.py    watcher for Claude Code sessions (status, current tool, live feed)
  wake.py      openWakeWord in its own process
  audio.py     mic (pre-roll, endpointing) and speaker (chime, streaming playback)
  events.py    event bus feeding the HUD
  __main__.py  web server, global hotkey, --selftest, --mics
hud/
  index.html   HUD (single file, no build step)
  agents.html  Agent Ops wall
scripts/       setup.ps1
docs/          SETUP.md, SETUP.ru.md, screenshots
```

## Tech stack

| Component | Technology |
|---|---|
| Voice | Speko Router — streaming STT/TTS over WebSocket, OpenAI-compatible chat completions |
| Agent | Claude Agent SDK (Python) → Claude Code CLI, Claude Opus 5.5 |
| Wake word | openWakeWord 0.6 (`hey_jarvis`), ONNX Runtime, separate process |
| Core | Python 3.12, asyncio, aiohttp, websockets, sounddevice, psutil |
| UI | Vanilla HTML/CSS/Canvas, WebSocket events, no build step |

## Roadmap

| Phase | Milestone |
|---|---|
| **v0.1 (now)** | Wake word, push-to-talk, Speko voice, Claude hands, HUD, Agent Ops, voice confirmations |
| **v0.2** | Talk to a specific agent: "Jarvis, tell the checkout agent to run the tests" |
| **v0.3** | Screen awareness: computer use for apps without a CLI |
| **v0.4** | Phone line: call your PC through a Speko number while you're away |
| **v0.5** | macOS and Linux |

---

## Team

| Name | Role |
|------|------|
| [**Kenzhebayev Talap**](https://www.linkedin.com/in/talap-kenzhebaev-product-manager) | Founder & Lead Developer |

Built with [Speko](https://speko.ai) and [Claude](https://claude.com/claude-code).

---

## License

MIT
