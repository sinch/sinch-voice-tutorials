#!/usr/bin/env python3
"""
Sinch Outbound Stream → Deepgram Voice Agent WebSocket Bridge

Variation of bridge.py. Config comes from .env.deepgram.

Sinch side (per stream-out.asyncapi.yml):
  1. Sinch sends ConnectRequest  (JSON, command="connect")
  2. We reply   ConnectResponse  (JSON, command="answer")
  3. Binary PCM audio frames flow in both directions
  4. Sinch may send StreamControl JSON frames (heartbeat / clear)

Deepgram side (https://developers.deepgram.com/docs/voice-agent-message-flow):
  1. Server sends Welcome
  2. We send Settings
  3. Server sends SettingsApplied  → only now may audio be sent
  4. Binary audio both ways; JSON events (UserStartedSpeaking, ConversationText, ...)
"""

import asyncio
import json
import logging
import os

import websockets
from dotenv import load_dotenv

load_dotenv(".env.deepgram")

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("sinch-dg-bridge")

# ── Config (all values come from .env.deepgram) ───────────────────────────────
PORT: int = int(os.getenv("PORT", "8765"))
CONNECT_TIMEOUT: float = float(os.getenv("CONNECT_TIMEOUT_SECONDS", "10"))

DEEPGRAM_API_KEY: str = os.getenv("DEEPGRAM_API_KEY", "")
DEEPGRAM_URL: str = os.getenv("DEEPGRAM_AGENT_URL", "wss://agent.deepgram.com/v1/agent/converse")
# Sinch telephony is typically 8 kHz linear PCM; same rate is used in both directions.
AUDIO_SAMPLE_RATE: int = int(os.getenv("AUDIO_SAMPLE_RATE", "8000"))

LISTEN_MODEL: str = os.getenv("DEEPGRAM_LISTEN_MODEL", "nova-3")
THINK_PROVIDER: str = os.getenv("DEEPGRAM_THINK_PROVIDER", "open_ai")
THINK_MODEL: str = os.getenv("DEEPGRAM_THINK_MODEL", "gpt-4o-mini")
SPEAK_MODEL: str = os.getenv("DEEPGRAM_SPEAK_MODEL", "aura-2-thalia-en")
AGENT_PROMPT: str = os.getenv("AGENT_PROMPT", "You are a helpful voice assistant on a phone call. Keep answers short.")
AGENT_GREETING: str = os.getenv("AGENT_GREETING", "Hello! How can I help you today?")


def settings_message() -> dict:
    return {
        "type": "Settings",
        "audio": {
            "input": {"encoding": "linear16", "sample_rate": AUDIO_SAMPLE_RATE},
            "output": {"encoding": "linear16", "sample_rate": AUDIO_SAMPLE_RATE, "container": "none"},
        },
        "agent": {
            "listen": {"provider": {"type": "deepgram", "model": LISTEN_MODEL}},
            "think": {
                "provider": {"type": THINK_PROVIDER, "model": THINK_MODEL},
                "prompt": AGENT_PROMPT,
            },
            "speak": {"provider": {"type": "deepgram", "model": SPEAK_MODEL}},
            "greeting": AGENT_GREETING,
        },
    }


# ── Deepgram → Sinch ──────────────────────────────────────────────────────────
async def dg_to_sinch(dg_ws, sinch_ws, call_id: str, ready: asyncio.Event) -> None:
    """Forward Deepgram binary audio to Sinch; handle JSON events."""
    async for message in dg_ws:
        if isinstance(message, bytes):
            await sinch_ws.send(message)
            continue

        try:
            msg = json.loads(message)
        except json.JSONDecodeError:
            logger.warning("[%s] Non-JSON text from Deepgram (ignored)", call_id)
            continue

        msg_type = msg.get("type")

        if msg_type == "Welcome":
            logger.info("[%s] Deepgram Welcome — request_id=%s", call_id, msg.get("request_id", "?"))
            await dg_ws.send(json.dumps(settings_message()))

        elif msg_type == "SettingsApplied":
            logger.info("[%s] Deepgram settings applied", call_id)
            ready.set()

        elif msg_type == "ConversationText":
            who = "Agent" if msg.get("role") == "assistant" else "User "
            logger.info("[%s] %s : %s", call_id, who, msg.get("content", ""))

        elif msg_type == "UserStartedSpeaking":
            # Barge-in: Deepgram expects the client to drop buffered agent audio.
            logger.info("[%s] User interrupted agent — sending clear to Sinch", call_id)
            await sinch_ws.send(json.dumps({"command": "clear"}))

        elif msg_type in ("Error", "Warning"):
            logger.error("[%s] Deepgram %s: %s", call_id, msg_type, msg)

        else:
            logger.debug("[%s] Deepgram event: %s", call_id, msg_type)


# ── Sinch → Deepgram ──────────────────────────────────────────────────────────
async def sinch_to_dg(sinch_ws, dg_ws, call_id: str, ready: asyncio.Event) -> None:
    """
    Forward Sinch messages to Deepgram.
      - Binary frames  → raw binary audio (dropped until SettingsApplied)
      - JSON control   → handled locally (heartbeat / clear)
    """
    first_frame = True
    async for message in sinch_ws:
        if isinstance(message, bytes):
            if not ready.is_set():
                continue  # Deepgram forbids audio before SettingsApplied
            if first_frame:
                logger.info("[%s] First Sinch audio frame: %d bytes", call_id, len(message))
                first_frame = False
            await dg_ws.send(message)
        else:
            try:
                ctrl = json.loads(message)
            except json.JSONDecodeError:
                logger.warning("[%s] Non-JSON text from Sinch (ignored)", call_id)
                continue

            cmd = ctrl.get("command")
            if cmd == "heartbeat":
                logger.debug("[%s] Heartbeat", call_id)
            elif cmd == "clear":
                logger.info("[%s] Clear requested by Sinch (no-op on Deepgram)", call_id)
            else:
                logger.warning("[%s] Unknown StreamControl command: %s", call_id, cmd)


# ── Bridge ────────────────────────────────────────────────────────────────────
async def bridge_call(sinch_ws, call_id: str) -> None:
    """Open a Deepgram Voice Agent WebSocket and run both forwarding loops concurrently."""
    headers = {"Authorization": f"Token {DEEPGRAM_API_KEY}"}
    async with websockets.connect(DEEPGRAM_URL, additional_headers=headers) as dg_ws:
        logger.info("[%s] Deepgram WebSocket connected", call_id)

        ready = asyncio.Event()
        tasks = [
            asyncio.create_task(dg_to_sinch(dg_ws, sinch_ws, call_id, ready), name="dg→sinch"),
            asyncio.create_task(sinch_to_dg(sinch_ws, dg_ws, call_id, ready), name="sinch→dg"),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        for t in pending:
            t.cancel()

        # Propagate any unexpected exception from the finished task
        for t in done:
            exc = t.exception()
            if exc:
                raise exc


# ── Connection handler ────────────────────────────────────────────────────────
async def handle_connection(websocket) -> None:
    """Entry point for every incoming Sinch WebSocket connection."""
    call_id = "pending"
    try:
        # Step 1 — receive ConnectRequest
        raw = await asyncio.wait_for(websocket.recv(), timeout=CONNECT_TIMEOUT)
        req = json.loads(raw)

        if req.get("command") != "connect":
            logger.warning("First message was not 'connect': %s", req)
            return

        call_id = req.get("callId", "unknown")
        logger.info(
            "[%s] ConnectRequest — appId=%s headers=%s",
            call_id,
            req.get("applicationId", ""),
            req.get("headers", {}),
        )

        # Step 2 — answer the call
        await websocket.send(json.dumps({"command": "answer"}))
        logger.info("[%s] Answered", call_id)

        # Step 3 — bridge audio
        await bridge_call(websocket, call_id)

    except asyncio.TimeoutError:
        logger.warning("[%s] Timed out waiting for ConnectRequest", call_id)
    except websockets.exceptions.ConnectionClosedOK:
        logger.info("[%s] Connection closed cleanly", call_id)
    except websockets.exceptions.ConnectionClosedError as exc:
        logger.warning("[%s] Connection closed with error: %s", call_id, exc)
    except Exception as exc:
        logger.error("[%s] Unhandled error: %s", call_id, exc, exc_info=True)
    finally:
        logger.info("[%s] Session ended", call_id)


# ── Entry point ───────────────────────────────────────────────────────────────
async def main() -> None:
    if not DEEPGRAM_API_KEY:
        raise RuntimeError("DEEPGRAM_API_KEY is not set in .env.deepgram")

    logger.info("Bridge listening on ws://0.0.0.0:%d", PORT)
    async with websockets.serve(handle_connection, "0.0.0.0", PORT):
        await asyncio.Future()  # run until interrupted


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Shutting down")
