"""ElevenLabs Conversational AI controller."""

from __future__ import annotations

import threading

from elevenlabs.client import ElevenLabs
from elevenlabs.conversational_ai.conversation import Conversation, ClientTools

from tt.config import AUDIO_BACKEND, ELEVENLABS_AGENT_ID, ELEVENLABS_API_KEY
from tt.state_manager import State, StateManager
import tt.brain.tools  # Register tools on import
from tt.brain.handlers.tools_plug import register_with_elevenlabs

if AUDIO_BACKEND == "rust":
    from tt.utils.audio_interface_rust import RustAudioInterface as AudioInterfaceImpl
else:
    from tt.utils.audio_interface import PyAudioInterface as AudioInterfaceImpl


def _build_conversation(on_end):
    """Create a fresh ElevenLabs Conversation instance."""
    elevenlabs = ElevenLabs(api_key=ELEVENLABS_API_KEY)

    client_tools = ClientTools()
    # Register all tools so they're available to the agent
    register_with_elevenlabs(client_tools)

    return Conversation(
        # API client and agent ID.
        elevenlabs,
        ELEVENLABS_AGENT_ID,

        # Assume auth is required when API_KEY is set.
        requires_auth=bool(ELEVENLABS_API_KEY),

        # Use the custom audio interface (16 kHz input, 44.1 kHz output).
        audio_interface=AudioInterfaceImpl(),

        # Simple callbacks that print the conversation to the console.
        callback_agent_response=lambda response: print(f"Agent: {response}"),
        callback_agent_response_correction=lambda original, corrected: print(
            f"Agent: {original} -> {corrected}"
        ),
        callback_user_transcript=lambda transcript: print(f"User: {transcript}"),

        # Uncomment if you want to see latency measurements.
        callback_latency_measurement=lambda latency: print(f"Latency: {latency}ms"),
        client_tools=client_tools,
        callback_end_session=on_end,
    )


def play_audio(state_mgr: StateManager | None = None):
    """Keep the wake word listener off until the conversation has shut down."""
    ended = threading.Event()
    conversation = _build_conversation(ended.set)
    try:
        conversation.start_session()
        print("Session started. Press Ctrl+C to stop.")
        try:
            conversation.wait_for_session_end()
        except KeyboardInterrupt:
            if not ended.is_set():
                conversation.end_session()
            conversation.wait_for_session_end()
            raise
    finally:
        # ClientTools starts in the SDK constructor, even if the connection fails.
        if not ended.is_set():
            conversation.end_session()
        # A send failure can call stop() inside PortAudio's own mic callback.
        # Finish releasing the streams here before another listener opens them.
        conversation.audio_interface.stop()
        if state_mgr:
            state_mgr.transition(State.WINDING_DOWN)
