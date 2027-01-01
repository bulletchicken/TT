"""
Message handlers for OpenAI Realtime API events.

Each handler receives (conv, msg) where:
- conv: RealtimeConversation instance
- msg: The message dict from the API
"""

from tt.brain.handlers.transcript import (
    on_ai_transcript_delta,
    on_ai_transcript_done,
    on_audio_committed,
    on_speech_started,
    on_user_transcript_completed,
    on_user_transcript_failed,
)
from tt.brain.handlers.websocket_tool_calls import on_response_done


# Handler registry: maps event type -> handler function
# (model audio arrives on the WebRTC media track, not as events)
HANDLERS = {
    "input_audio_buffer.speech_started": on_speech_started,
    "response.output_audio_transcript.delta": on_ai_transcript_delta,
    "response.output_audio_transcript.done": on_ai_transcript_done,
    "input_audio_buffer.committed": on_audio_committed,
    "conversation.item.input_audio_transcription.completed": on_user_transcript_completed,
    "conversation.item.input_audio_transcription.failed": on_user_transcript_failed,
    "response.done": on_response_done,
}


def find_and_run(conv, msg: dict) -> bool:
    """
    Find the right handler for this message type and run it.
    Returns True if handled, False otherwise.
    """
    handler = HANDLERS.get(msg.get("type"))
    if handler:
        handler(conv, msg)
        return True
    return False

