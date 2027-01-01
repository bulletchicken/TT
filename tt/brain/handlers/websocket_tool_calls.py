"""Execute completed Realtime tool calls off the WebRTC event loop."""

import json
import threading
from concurrent.futures import TimeoutError

from tt.brain.handlers.tools_plug import run_tool


def on_response_done(conv, msg: dict):
    """Argument streams can finish even when the parent response was cancelled."""
    response = msg.get("response") or {}
    if not conv.running or response.get("status") != "completed":
        return

    calls = []
    for item in response.get("output") or []:
        if item.get("type") != "function_call" or item.get("status") != "completed":
            continue
        call_id = item.get("call_id")
        if not call_id or call_id in conv.handled_tool_calls:
            continue
        conv.handled_tool_calls.add(call_id)
        calls.append(item)

    if calls:
        # A new utterance can start while a slow tool is running.
        turns = tuple(conv.user_transcripts.values())
        threading.Thread(target=_run_calls, args=(conv, calls, turns), daemon=True).start()


def _memory_query(turns):
    if not turns:
        return ""
    try:
        current = turns[-1].result(timeout=1.0)
    except TimeoutError:
        return ""
    if not current:
        return ""
    previous = [turn.result() for turn in turns[:-1] if turn.done()]
    return " ".join(filter(None, [*previous, current]))


def _execute(conv, item, turns):
    try:
        args = json.loads(item.get("arguments"))
    except (TypeError, json.JSONDecodeError):
        args = None
    if not isinstance(args, dict):
        return {"error": "Tool arguments must be a JSON object."}

    name = item.get("name")
    if name == "get_memories":
        message = _memory_query(turns)
        if not message:
            return {"error": "No transcript for this question. Ask the user to repeat it."}
        args = {"message": message}
    if not conv.running:
        return None

    conv.log.add_tool_call(name, args)
    try:
        return run_tool(name, args)
    except Exception:
        # Provider exceptions can contain request details or credentials.
        return {"error": "Tool failed. Tell the user the result is unavailable."}


def _run_calls(conv, calls, turns):
    for item in calls:
        if not conv.running:
            return
        output = _execute(conv, item, turns)
        if not conv.running:
            return
        try:
            encoded = json.dumps(output, allow_nan=False)
        except (TypeError, ValueError):
            output = {"error": "Tool result could not be encoded as JSON."}
            encoded = json.dumps(output)
        conv.log.add_tool_result(item.get("name"), output)
        conv.sock.send({
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": item["call_id"],
                "output": encoded,
            },
        })

    # Check on the event loop. Speech can start while the reply is queued.
    def can_resume():
        return (
            conv.running
            and conv.pending_speech_id is None
            and tuple(conv.user_transcripts.values()) == turns
        )

    conv.sock.send({"type": "response.create"}, when=can_resume)
