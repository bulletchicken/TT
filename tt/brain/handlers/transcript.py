"""Handlers for transcript events (user and AI)."""

from concurrent.futures import Future


def on_ai_transcript_delta(conv, msg: dict):
    """Stream AI transcript to console."""
    rid = msg.get("response_id", "_default")
    delta = msg.get("delta", "")

    # Buffer the transcript
    conv.transcript_buffers[rid] = conv.transcript_buffers.get(rid, "") + delta

    # Print prefix once per response
    if rid not in conv.transcript_printed:
        print("\nAI: ", end="", flush=True)
        conv.transcript_printed.add(rid)

    print(delta, end="", flush=True)


def on_ai_transcript_done(conv, msg: dict):
    """Finalize AI transcript and save to history."""
    rid = msg.get("response_id", "_default")
    full_transcript = conv.transcript_buffers.pop(rid, "")
    conv.transcript_printed.discard(rid)
    print()

    if full_transcript:
        conv.log.add_assistant(full_transcript)


def on_speech_started(conv, msg: dict):
    """Server VAD reserves an item ID before it commits the new question."""
    conv.pending_speech_id = msg["item_id"]


def on_audio_committed(conv, msg: dict):
    """Transcripts can arrive out of order and after the tool request."""
    item_id = msg.get("item_id")
    if item_id == conv.pending_speech_id:
        conv.pending_speech_id = None
    turns = conv.user_transcripts
    if item_id and item_id not in turns:
        turns[item_id] = Future()
        if len(turns) > 3:
            turns.pop(next(iter(turns)))


def _finish_turn(conv, msg, words):
    turn = conv.user_transcripts.get(msg.get("item_id"))
    if turn is not None and not turn.done():
        turn.set_result(words)


def on_user_transcript_completed(conv, msg: dict):
    """Handle completed user speech transcription."""
    transcript = (msg.get("transcript") or "").strip()
    if transcript:
        print(f"\nUser: {transcript}")
        conv.log.add_user(transcript)
    _finish_turn(conv, msg, transcript)


def on_user_transcript_failed(conv, msg: dict):
    """Handle failed user speech transcription."""
    _finish_turn(conv, msg, "")
    error = msg.get("error", {})
    print(f"\n⚠️  Transcription failed: {error.get('message', 'Unknown error')}")
