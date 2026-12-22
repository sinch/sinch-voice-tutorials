{% partial file="/partials/voice/_v1-v2-statement.md"/ %}

# Connect a Deepgram Voice Agent (STREAM bridge)

## Overview

This tutorial shows a WebSocket server that sits between the Sinch Voice API and the [Deepgram Voice Agent API](https://developers.deepgram.com/docs/voice-agent-message-flow). Sinch routes a call leg to your server as a `STREAM` destination (raw PCM audio). Your server opens a second WebSocket to Deepgram and passes audio and events between the two. Deepgram does the speech-to-text, the LLM turn and the text-to-speech, so the caller talks to a full voice agent with no ASR, LLM or TTS code on your side.

```
Caller ⇄ Sinch Voice API ⇄ (STREAM, PCM) ⇄ your bridge ⇄ (Voice Agent WS, PCM + JSON) ⇄ Deepgram
```

The bridge is one file, `bridge_deepgram.py`, about 190 lines. The [WebSocket Server](../websocket-agent/index.md) tutorial covers the Sinch side of the protocol in detail; this page covers what changes when the other end is a Deepgram agent.

## Get the code

The bridge and its example config live next to this page:

| File | What it does |
| --- | --- |
| [`bridge_deepgram.py`](https://github.com/sinch/sinch-voice-tutorials/blob/main/4.7-deepgram-stream/bridge_deepgram.py) | The Sinch ⇄ Deepgram bridge. |
| [`.env.deepgram.example`](https://github.com/sinch/sinch-voice-tutorials/blob/main/4.7-deepgram-stream/.env.deepgram.example) | Template for the configuration file. Copy it to `.env.deepgram`. |

## Setup

You need Python 3.8+ and:

```bash
pip install websockets python-dotenv
```

To drive the bridge from a **real call** you additionally need:

- A [Sinch account](https://dashboard.sinch.com) with API credentials and a virtual number (see [Outbound Call](../outbound-tts/index.md)).
- A [Deepgram](https://console.deepgram.com) API key with Voice Agent access.
- A publicly reachable `wss://` endpoint. [ngrok](https://ngrok.com) gives you one for free: `ngrok http 8765`.

## Configuration

All settings come from `.env.deepgram` (loaded with `python-dotenv`, not from `.env`):

```bash
cp .env.deepgram.example .env.deepgram
# then set DEEPGRAM_API_KEY
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `DEEPGRAM_API_KEY` | none, required | Deepgram API key. The bridge refuses to start without it. |
| `PORT` | `8765` | Port the bridge listens on. |
| `CONNECT_TIMEOUT_SECONDS` | `10` | How long to wait for Sinch's `connect` message before dropping the connection. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `AUDIO_SAMPLE_RATE` | `8000` | Sample rate in Hz, used for both directions. **Must equal `streamOptions.sampleRate` in your SVAML.** |
| `DEEPGRAM_LISTEN_MODEL` | `nova-3` | Speech-to-text model. |
| `DEEPGRAM_THINK_PROVIDER` | `open_ai` | LLM provider. |
| `DEEPGRAM_THINK_MODEL` | `gpt-4o-mini` | LLM model. |
| `DEEPGRAM_SPEAK_MODEL` | `aura-2-thalia-en` | Text-to-speech voice. |
| `AGENT_PROMPT` | short phone-assistant prompt | System prompt for the agent. |
| `AGENT_GREETING` | `Hello! How can I help you today?` | First thing the agent says. |
| `DEEPGRAM_AGENT_URL` | `wss://agent.deepgram.com/v1/agent/converse` | Voice Agent endpoint. |


## Run it

```bash
python3 bridge_deepgram.py        # listens on ws://0.0.0.0:8765
```

You should see `Bridge listening on ws://0.0.0.0:8765`. Then:

1. Expose it: `ngrok http 8765`, and copy the `wss://<id>.ngrok-free.app` URL.
2. Put that URL in the `endpoint` of a `STREAM` destination. See [Stream audio](../stream-audio/index.md).
3. Place the call. After `Answered` and `Deepgram settings applied` appear in the log, the agent speaks its greeting.
### Shell (curl)

```bash
#!/bin/bash
set -e
export PROJECT_ID=[Set your ProjectId] 
export KEY_ID=[Set your Sinch Project Access Key ID] 
export KEY_SECRET=[Set your Sinch Project Access Key Secret] 
export SINCH_NUMBER=[Set your Sinch Number to use as CLI] 
export DESTINATION_NUMBER=[Set the Number Sinch will call] 
export YOUR_WEBSOCKET=[Set your Websocket endpoint/ngrok] 

echo "Calling your phone ${DESTINATION_NUMBER}, will bridge to your Websocket server connected to Deepgram on answer ..."

RESPONSE=$(curl -s -w "\n%{http_code}" \
  -X POST \
  -u "${KEY_ID}:${KEY_SECRET}" \
  "https://voice.api.sinch.com/v2/projects/${PROJECT_ID}/calls" \
  -H "Content-Type: application/json" \
  -d @- <<EOF
{
    "commands": [
        {
            "command": "dial",
            "callName": "Human-call",
            "from": {
                "type": "PHONE",
                "phone": {
                    "number": "${SINCH_NUMBER}"
                }
            },
            "to": {
                "type": "PHONE",
                "phone": {
                    "number": "${DESTINATION_NUMBER}"
                }
            },
            "dialTimeoutDurationSeconds": 45,
            "maxCallDurationSeconds": 3600,
            "events": {
                "onAnswer": [
                    {
                        "command": "bridgeCall",
                        "bridgeName": "Human-Agent"
                    },
                    {
                        "command": "dial",
                        "callName": "Agent-call",
                        "from": {
                            "type": "PHONE",
                            "phone": {
                                "number": "${SINCH_NUMBER}"
                            }
                        },
                        "to": {
                            "type": "STREAM",
                            "stream": {
                                "endpoint": "wss://${YOUR_WEBSOCKET}",
                                "streamOptions": {
                                    "codec": "PCM",
                                    "sampleRate": 8000
                                }
                            }
                        },
                        "dialTimeoutDurationSeconds": 10,
                        "events": {
                            "onAnswer": [
                                {
                                    "command": "bridgeCall",
                                    "bridgeName": "Human-Agent"
                                }
                            ],
                            "onHangup": [
                                {
                                    "command": "hangup",
                                    "callName": "Human-call"
                                }
                            ]
                        }
                    }
                ],
                "onHangup": [
                    {
                        "command": "hangup",
                        "callName": "Agent-call"
                    }
                ]
            }
        }
    ]
}
EOF
)

HTTP_BODY=$(echo "${RESPONSE}" | sed '$d')
HTTP_CODE=$(echo "${RESPONSE}" | tail -n 1)

if [ "${HTTP_CODE}" -eq 201 ]; then
  echo "Call created (HTTP ${HTTP_CODE}):"
  echo "${HTTP_BODY}" | (command -v jq > /dev/null && jq '.' || cat)
else
  echo "ERROR: API returned HTTP ${HTTP_CODE}:" >&2
  echo "${HTTP_BODY}" >&2
  exit 1
fi
```

A healthy call logs, in order:

```
[call-id] ConnectRequest — appId=… headers=…
[call-id] Answered
[call-id] Deepgram WebSocket connected
[call-id] Deepgram Welcome — request_id=…
[call-id] Deepgram settings applied
[call-id] First Sinch audio frame: 320 bytes
[call-id] User  : what's the weather like
[call-id] Agent : …
```

## How the bridge works

### Sinch side (unchanged from the echo server)

| Direction | Format | Message |
| --- | --- | --- |
| Sinch to bridge | JSON | `{"command":"connect","callId":"…","applicationId":"…","headers":{…}}` |
| Bridge to Sinch | JSON | `{"command":"answer"}` |
| Sinch and bridge | Binary | Raw PCM frames, continuous. |
| Bridge to Sinch | JSON | `{"command":"clear"}` on barge-in (see below). |
| Sinch to bridge | JSON | `{"command":"heartbeat"}` is logged and ignored. |

### Deepgram side

| Direction | Format | Message | Notes |
| --- | --- | --- | --- |
| Deepgram to bridge | JSON | `Welcome` | First message. Send nothing before it. |
| Bridge to Deepgram | JSON | `Settings` | Audio format, listen/think/speak providers, prompt, greeting. |
| Deepgram to bridge | JSON | `SettingsApplied` | Audio may flow only after this. |
| Bridge to Deepgram | Binary | Caller audio | Raw PCM, **not** base64 and not wrapped in JSON. |
| Deepgram to bridge | Binary | Agent audio | Forwarded unchanged to Sinch. |
| Deepgram to bridge | JSON | `ConversationText` | `role` is `user` or `assistant`; logged. |
| Deepgram to bridge | JSON | `UserStartedSpeaking` | Barge-in signal. |
| Deepgram to bridge | JSON | `Error` / `Warning` | Logged at error level. |

Other events (`AgentThinking`, `AgentAudioDone`, `History`, …) are logged at `DEBUG` and otherwise ignored.

### The Settings message

Built by `settings_message()` from the variables above:

```json
{
  "type": "Settings",
  "audio": {
    "input":  {"encoding": "linear16", "sample_rate": 8000},
    "output": {"encoding": "linear16", "sample_rate": 8000, "container": "none"}
  },
  "agent": {
    "listen": {"provider": {"type": "deepgram", "model": "nova-3"}},
    "think":  {"provider": {"type": "open_ai", "model": "gpt-4o-mini"},
               "prompt": "You are a helpful voice assistant on a phone call. Keep answers short."},
    "speak":  {"provider": {"type": "deepgram", "model": "aura-2-thalia-en"}},
    "greeting": "Hello! How can I help you today?"
  }
}
```

`container: "none"` makes Deepgram return headerless PCM, which is what Sinch expects. A WAV header in the stream would play as a click at the start of every chunk.

### Ordering: why audio is dropped at the start

Deepgram forbids audio before `SettingsApplied`, but Sinch starts streaming the moment you answer. The bridge shares an `asyncio.Event` between the two forwarding loops. `sinch_to_dg` discards binary frames until `dg_to_sinch` sets the event on `SettingsApplied`. This costs a few hundred milliseconds of caller audio at the start of the call; the agent is still delivering its greeting then, so nothing is lost.

### Barge-in

When the caller speaks over the agent, Deepgram sends `UserStartedSpeaking` and expects the client to discard buffered agent audio. The bridge translates that into Sinch's `{"command":"clear"}`, which cancels audio Sinch has queued for playback. In the other direction, a `clear` from Sinch is logged and ignored, because Deepgram has no equivalent command.

## What the bridge does not do

- **No `KeepAlive`.** Sinch streams audio continuously, so the Deepgram socket is never idle. If you add silence suppression upstream, send `{"type":"KeepAlive"}` periodically.
- **No function calling.** `FunctionCallRequest` events are not handled. The agent can only talk.
- **No reconnect.** If either socket drops, the call ends. This matches the crash-only guidance in the [WebSocket Server](index.md) production checklist.
- **No inbound authentication.** The bridge accepts any connection that sends a valid `connect` message.

## Production checklist

| Concern | What to do |
| --- | --- |
| **TLS** | Run behind `wss://` (ngrok, or a reverse proxy). |
| **Secrets** | Keep `.env.deepgram` out of version control; only the `.example` file is meant to be committed. |
| **Inbound auth** | The endpoint is public. Check a token from the query string or `callHeaders` in the `connect` message and drop the connection if it doesn't match. |
| **Cost** | Every call holds a Deepgram agent session open for its full duration. Cap concurrent connections per process. |
| **Observability** | Every log line carries `callId`; use it to join with [Track Call Status](../track-call-status/index.md) and Deepgram's `request_id` from the `Welcome` line. |
| **Sample rate** | Keep `AUDIO_SAMPLE_RATE` in sync with `streamOptions.sampleRate`. |

## Verify on first run

These details come from the Deepgram docs and were not confirmed against a live account:

- **Auth header.** The bridge sends `Authorization: Token <key>`. If the connection is rejected with a 401, check the format in Deepgram's authentication docs (`Bearer` is used for temporary tokens).
- **Endpoint path.** `wss://agent.deepgram.com/v1/agent/converse` was taken from the API reference. Override it with `DEEPGRAM_AGENT_URL` if it has moved.
- **Model names.** `nova-3`, `gpt-4o-mini` and `aura-2-thalia-en` are defaults, not requirements. An unsupported combination returns an `Error` event with `INVALID_SETTINGS`, which the bridge logs.
- **`clear` on Sinch.** As in the [WebSocket Server](index.md) tutorial, confirm the `clear` command name in the Streams product docs.
