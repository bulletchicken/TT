"""Execute completed Realtime tool calls off the WebRTC event loop."""

import json
import threading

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
        threading.Thread(target=_run_calls, args=(conv, calls), daemon=True).start()


def _memory_args(conv):
    # The voice transcript can arrive just after the model calls get_memories.
    condition = getattr(conv, "user_turn_condition", None)
    if condition:
        with condition:
            start_turn = conv.user_turn
            condition.wait_for(
                lambda: conv.user_turn > start_turn or not conv.running,
                timeout=1.0,
            )
    user_messages = [
        entry.get("content", "")
        for entry in reversed(conv.log.messages)
        if entry.get("role") == "user"
    ][:3]
    return {"message": " ".join(reversed(user_messages)).strip()}


def _execute(conv, item):
    try:
        args = json.loads(item.get("arguments"))
    except (TypeError, json.JSONDecodeError):
        args = None
    if not isinstance(args, dict):
        return {"error": "Tool arguments must be a JSON object."}

    name = item.get("name")
    if name == "get_memories":
        args = _memory_args(conv)
    if not conv.running:
        return None

    conv.log.add_tool_call(name, args)
    try:
        return run_tool(name, args)
    except Exception as exc:
        return {"error": str(exc)}


def _run_calls(conv, calls):
    for item in calls:
        if not conv.running:
            return
        output = _execute(conv, item)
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

    # A continuation per call would start overlapping replies on multi-tool turns.
    if conv.running:
        conv.sock.send({"type": "response.create"})
