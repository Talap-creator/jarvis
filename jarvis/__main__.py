"""Entry point: `python -m jarvis` (HUD + voice) or `python -m jarvis --selftest`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import webbrowser
from pathlib import Path

from aiohttp import WSMsgType, web

from . import __version__, config
from .app import Jarvis
from .events import Bus

HUD_DIR = Path(__file__).resolve().parent.parent / "hud"


def build_web(jarvis: Jarvis, bus: Bus, settings: config.Settings) -> web.Application:
    app = web.Application()

    async def index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(HUD_DIR / "index.html")

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        queue = bus.subscribe()
        await ws.send_json({
            "type": "hello", **bus.snapshot, "log": list(bus.log),
            "config": {"hotkey": settings.hotkey, "language": settings.language,
                       "agent_model": settings.agent_model, "fast_model": settings.fast_model,
                       "workspace": str(settings.workspace), "voice_ready": settings.has_speko},
        })

        async def forward() -> None:
            while True:
                await ws.send_json(await queue.get())

        sender = asyncio.create_task(forward())
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                data = json.loads(msg.data)
                if data.get("type") == "ptt":
                    jarvis.ptt_down() if data.get("down") else jarvis.ptt_up()
                elif data.get("type") == "text" and data.get("text", "").strip():
                    jarvis.barge_in()
                    jarvis.end_conversation()
                    jarvis.mark_turn_end()
                    asyncio.create_task(jarvis.handle(data["text"].strip()))
                elif data.get("type") == "stop":
                    jarvis.barge_in()
                    await jarvis.hands.interrupt()
        finally:
            sender.cancel()
            bus.unsubscribe(queue)
        return ws

    async def agents_wall(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(HUD_DIR / "agents.html")

    app.router.add_get("/", index)
    app.router.add_get("/agents", agents_wall)
    app.router.add_get("/ws", ws_handler)
    app.router.add_static("/static/", HUD_DIR, show_index=False)
    return app


def install_hotkey(jarvis: Jarvis, key: str) -> None:
    try:
        import keyboard
    except ImportError:
        return
    loop = jarvis.loop
    held = {"down": False}

    def on_press(_event) -> None:
        if not held["down"]:            # ignore key auto-repeat
            held["down"] = True
            loop.call_soon_threadsafe(jarvis.ptt_down)

    def on_release(_event) -> None:
        held["down"] = False
        loop.call_soon_threadsafe(jarvis.ptt_up)

    try:
        keyboard.on_press_key(key, on_press)
        keyboard.on_release_key(key, on_release)
    except Exception as exc:
        jarvis.bus.log_line(f"global hotkey '{key}' unavailable ({exc}); use SPACE in the HUD", "warn")


async def serve(open_browser: bool) -> None:
    settings = config.load()
    bus = Bus()
    jarvis = Jarvis(settings, bus)
    runner = web.AppRunner(build_web(jarvis, bus, settings))
    await runner.setup()
    await web.TCPSite(runner, settings.host, settings.port).start()
    url = f"http://{settings.host}:{settings.port}"
    print(f"Jarvis HUD on {url}  (Ctrl+C to quit)")
    await jarvis.start()
    install_hotkey(jarvis, settings.hotkey)
    if open_browser:
        webbrowser.open(url)
    try:
        await asyncio.Event().wait()
    finally:
        await jarvis.stop()
        await runner.cleanup()


async def selftest() -> int:
    """Round-trip Speko: synthesize a sentence at 16 kHz, then transcribe it back."""
    from .speko import FastBrain, synthesize_stream, transcribe

    settings = config.load()
    if not settings.has_speko:
        print("SPEKO_API_KEY is missing or malformed (expected sk_...). Add it to .env.")
        return 1
    events: list[tuple[str, dict]] = []
    log = lambda t, **d: events.append((t, d))  # noqa: E731
    phrase = "Jarvis self test. Open GitHub and check my pull requests."
    pcm = bytearray()
    await synthesize_stream(settings, phrase, pcm.extend, log, sample_rate=16_000)
    print(f"TTS  -> {len(pcm)} bytes ({len(pcm) / 32000:.1f}s of audio)")

    async def chunks():
        for i in range(0, len(pcm), 3200):
            yield bytes(pcm[i:i + 3200])
            await asyncio.sleep(0.1)    # real-time pacing, like a microphone

    heard = await transcribe(settings, chunks(), log)
    print(f"STT  -> {heard!r}")
    parts = [p async for p in FastBrain(settings, log).triage_stream("What's the capital of Kazakhstan?", False)]
    print(f"LLM  -> {parts}")
    for kind, data in events:
        if kind == "route":
            print(f"route {data['kind']}: {data.get('provider')}/{data.get('model')} "
                  f"({data.get('region')}, {data.get('ms')} ms)")
    return 0 if heard else 2


def main() -> None:
    parser = argparse.ArgumentParser(prog="jarvis")
    parser.add_argument("--selftest", action="store_true", help="check Speko STT/TTS/LLM and exit")
    parser.add_argument("--no-browser", action="store_true", help="don't open the HUD automatically")
    parser.add_argument("--mics", action="store_true", help="list microphones for JARVIS_MIC and exit")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    if args.mics:
        from .audio import list_inputs
        print("\n".join(list_inputs()))
        return
    try:
        if args.selftest:
            sys.exit(asyncio.run(selftest()))
        asyncio.run(serve(open_browser=not args.no_browser))
    except config.ConfigError as e:
        print(f"jarvis: config error: {e}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
