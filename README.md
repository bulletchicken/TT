# TED 🧸

TED is a voice-controlled teddy bear. Say “Hey Ted” to start a conversation. When it ends, TED goes back to listening for the wake word.

[Watch the 26-second demo](https://youtu.be/Qu0fmnFuss0)

## Run TED

Use Python 3.13 and install PortAudio for PyAudio (`brew install portaudio` on macOS). Run these commands from the repository root so the wake word model can be found.

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m tt.main --help
```

Create a local `.env` with `PORCUPINE_ACCESS_KEY`, `OPENAI_API_KEY`, `SUPABASE_URL` and `SUPABASE_KEY`. Both backends load the memory tools, which use OpenAI embeddings and a Supabase project with `memories`, `highlights` and the `find_highlights` function. For ElevenLabs, set `ELEVENLABS_AGENT_ID` to your agent and add `ELEVENLABS_API_KEY` if it requires authentication.

```sh
python -m tt.main                     # ElevenLabs
python -m tt.main --backend openai    # OpenAI Realtime over WebRTC
```

Allow microphone access. Press Ctrl+C to quit. Python handles audio by default. To use `--audio rust`, follow the [Rust audio setup](tt_audio_rs/README.md).

## Where to start

- [Conversation loop](tt/main.py) and [wake word](tt/ears/wakeword_start.py)
- [WebRTC transport](tt/utils/realtime_webrtc.py) and [ElevenLabs controller](tt/brain/prefrontal_cortex/elevenlabs_realtime.py)
- [Tool registration](tt/brain/handlers/tools_plug.py) and [available tools](tt/brain/tools/__init__.py). The weather tool returns sample data.
- [Memory storage](tt/brain/hippocampus/memorize.py) and [recall](tt/brain/hippocampus/recall.py)
