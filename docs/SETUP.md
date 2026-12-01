# Setting up Jarvis

A step-by-step guide for Windows 10/11. Plan on 10 minutes.

## 1. What you need

| | |
|---|---|
| Windows 10 or 11 | macOS/Linux are on the roadmap; the core is portable, the hotkey and paths are tested on Windows only |
| Python 3.12 | [python.org/downloads](https://www.python.org/downloads/) — tick **Add python.exe to PATH** |
| Git | [git-scm.com](https://git-scm.com/download/win) |
| A microphone | a headset is best: no echo from the speakers into the mic |
| Speko API key | [platform.speko.ai](https://platform.speko.ai) → **API keys** (Gateway keys). New accounts can top up credits under Billing |
| Anthropic API key | [console.anthropic.com](https://console.anthropic.com) → **API keys**. The agent runs Claude Opus 5.5, roughly $0.02–0.10 per task |

You do **not** need Claude Code installed separately: the Claude Agent SDK brings its own copy.

## 2. Install

```powershell
git clone https://github.com/Talap-creator/jarvis.git
cd jarvis
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

The script creates `.venv`, installs the dependencies, downloads the "hey jarvis" wake-word model (about 5 MB), creates `.env` from `.env.example`, and lists your microphones.

## 3. Add your keys

Open `.env` in any editor and fill in:

```ini
SPEKO_API_KEY=sk_...
ANTHROPIC_API_KEY=sk-ant-...
```

Never commit `.env` — it is in `.gitignore`.

Optional but useful:

```ini
JARVIS_WORKSPACE=D:\Projects        # the folder the agent starts in
JARVIS_LANGUAGE=en                  # or ru, de, ...
JARVIS_MIC=3                        # a microphone index from the setup output
```

## 4. Check the voice stack

```powershell
.\.venv\Scripts\python -m jarvis --selftest
```

It synthesizes a sentence with Speko TTS, transcribes it back with Speko STT, asks the Speko-routed LLM a question, and prints which provider served each step:

```
TTS  -> 144000 bytes (4.5s of audio)
STT  -> 'Jarvis self test open GitHub and check my pull requests'
LLM  -> [('mode', 'answer'), ('say', 'Astana, sir. ...'), ('task', '')]
route tts: cartesia/sonic-3.6 (eu-central-1, 640 ms)
route stt: meta/muse-voice-transcribe-1.0 (eu-central-1, 1077 ms)
route llm: baseten/deepseek-ai/DeepSeek-V4.1-Flash (eu-central-1, 728 ms)
```

## 5. Run

```powershell
.\.venv\Scripts\python -m jarvis
```

The HUD opens at **http://127.0.0.1:8765**. After the boot sequence the log says `wake word armed: say "hey jarvis"`.

- **Hands-free:** say "Hey Jarvis", wait for the chime (or just keep talking), say the request, then pause.
- **Conversation:** after each reply Jarvis keeps listening for ~8 seconds, so follow-ups need no wake word. Silence ends the conversation.
- **Push-to-talk:** hold **F9** (works in any window) or **SPACE** in the HUD, speak, release.
- **Type:** the command bar at the bottom of the HUD.
- **Stop:** start talking over it, press **Esc**, click **STOP**, or say "stop".

Open **http://127.0.0.1:8765/agents** on a second monitor for the Agent Ops wall.

No keys yet? **http://127.0.0.1:8765/?demo** and **/agents?demo** play a scripted run.

## 6. Recording a demo video

The Agent Ops wall and the HUD's agent panel show your real Claude Code prompts. Before you record:

```ini
JARVIS_AGENTS_ONLY=jarvis,demo-shop     # only sessions from folders with these names
JARVIS_AGENTS_WINDOW_MIN=30             # only sessions active in the last 30 minutes
```

Restart Jarvis after changing `.env`. Start two or three Claude Code sessions in a demo project so the wall has something to show.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Log says **heard nothing**, the AUDIO waveform is flat | The mic is muted or the wrong device. Check the mute button on the headset and *Settings → System → Sound → Input*. Run `python -m jarvis --mics` and set `JARVIS_MIC` |
| "Hey Jarvis" doesn't trigger | Check the waveform moves when you talk. The HUD log prints `"hey jarvis" heard (0.xx)` on every trigger; with a strong accent lower `JARVIS_WAKE_THRESHOLD` to `0.3`. While Jarvis is talking, only a confident "Hey Jarvis" interrupts him (echo guard) |
| It triggers by itself | Raise `JARVIS_WAKE_THRESHOLD` to `0.7`, or use a headset |
| Red banner **Voice is off** | `SPEKO_API_KEY` is missing or malformed in `.env`; restart after fixing |
| Agent says **Failed to authenticate** | `ANTHROPIC_API_KEY` is missing or invalid |
| `pinned voice unavailable` in the log | The pinned TTS provider is down; Jarvis falls back to auto routing. Set `JARVIS_TTS=auto` to always use auto |
| F9 does nothing | Another app grabbed the key, or the focused window runs as administrator. Change `JARVIS_HOTKEY` or use SPACE in the HUD |
| `address already in use` | Another Jarvis is running, or change `JARVIS_PORT` |
| Replies feel slow | The HUD shows the STT / LLM / TTS split per turn. A slow LLM route is usually the cause; try `JARVIS_FAST_MODEL=auto` |

## Uninstall

Delete the `jarvis` folder. The wake-word models live inside `.venv`; Speko and Anthropic keys only in your `.env`.
