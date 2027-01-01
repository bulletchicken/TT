"""Replay Realtime events without an audio device, API key, or network."""

import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from tt.brain.handlers import find_and_run, tools_plug
from tt.brain.handlers import websocket_tool_calls as tools


def function(call_id="call1", name="get_weather", arguments='{"city":"Toronto"}'):
    return {
        "type": "function_call",
        "status": "completed",
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
    }


class RealtimeToolsTest(unittest.TestCase):
    def setUp(self):
        self.conv = SimpleNamespace(
            running=True,
            log=Mock(messages=[]),
            sock=Mock(),
            handled_tool_calls=set(),
        )
        run = patch.object(tools, "run_tool", return_value={"ok": True})
        self.run_tool = run.start()
        self.addCleanup(run.stop)
        # Dispatch inline to inspect exactly what the worker sends.
        thread = patch.object(tools.threading, "Thread")
        thread.start().side_effect = lambda *, target, args, daemon: SimpleNamespace(
            start=lambda: target(*args)
        )
        self.addCleanup(thread.stop)

    def done(self, *items, status="completed"):
        find_and_run(self.conv, {
            "type": "response.done",
            "response": {"status": status, "output": list(items)},
        })

    def sent(self):
        return [args.args[0] for args in self.conv.sock.send.call_args_list]

    def stream(self):
        event = {"call_id": "call1", "name": "get_weather"}
        for chunk in ['{"city":', '"Toronto"}']:
            find_and_run(self.conv, {
                **event, "type": "response.function_call_arguments.delta", "delta": chunk,
            })
        find_and_run(self.conv, {
            **event, "type": "response.function_call_arguments.done",
            "arguments": '{"city":"Toronto"}',
        })

    def test_streamed_arguments_are_not_appended_to_the_final_object(self):
        self.stream()
        self.done(function())
        self.run_tool.assert_called_once_with("get_weather", {"city": "Toronto"})
        self.assertEqual(self.sent()[0]["item"]["call_id"], "call1")

    def test_interrupted_turn_does_not_run_a_tool(self):
        self.stream()
        self.done(function(), status="cancelled")
        self.done(function(), status="incomplete")
        self.done({**function(), "status": "incomplete"})
        self.run_tool.assert_not_called()
        self.assertEqual(self.sent(), [])

    def test_multiple_calls_request_one_continuation_after_all_outputs(self):
        second = function("call2", "get_current_time", "{}")
        self.done({"type": "message"}, function(), second)
        self.assertEqual(self.run_tool.call_args_list, [
            call("get_weather", {"city": "Toronto"}), call("get_current_time", {}),
        ])
        first_result, second_result, resume = self.sent()
        self.assertEqual(first_result["item"]["call_id"], "call1")
        self.assertEqual(second_result["item"]["call_id"], "call2")
        self.assertEqual(resume, {"type": "response.create"})

    def test_bad_arguments_return_errors_without_calling_tools(self):
        self.done(function("broken", arguments="{"), function("array", arguments="[]"))
        self.run_tool.assert_not_called()
        first, second, resume = self.sent()
        for msg in (first, second):
            self.assertIn("error", json.loads(msg["item"]["output"]))
        self.assertEqual(resume, {"type": "response.create"})

    def test_repeated_event_does_not_repeat_tool_or_continuation(self):
        self.done(function())
        self.done(function())
        self.run_tool.assert_called_once()
        self.assertEqual(len(self.sent()), 2)

    def test_normal_text_turn_needs_no_followup(self):
        self.done({"type": "message"})
        self.run_tool.assert_not_called()
        self.assertEqual(self.sent(), [])

    def test_stopped_conversation_does_not_send_late_results(self):
        def stop(*args):
            self.conv.running = False
            return {"ok": True}

        self.run_tool.side_effect = stop
        self.done(function(), function("call2"))
        self.run_tool.assert_called_once()
        self.assertEqual(self.sent(), [])

    def test_memory_query_uses_recent_user_turns_only(self):
        self.conv.log.messages = [
            {"role": "user", "content": "first"},
            {"role": "user", "content": "second"},
            {"role": "assistant", "content": "ignore"},
            {"role": "user", "content": "third"},
            {"role": "user", "content": "fourth"},
        ]
        self.done(function(name="get_memories", arguments="{}"))
        self.run_tool.assert_called_once_with("get_memories", {"message": "second third fourth"})

    def test_incomplete_call_in_finished_turn_is_ignored(self):
        self.done({**function(), "status": "incomplete"})
        self.run_tool.assert_not_called()
        self.assertEqual(self.sent(), [])

    def test_unserializable_output_does_not_strand_the_next_call(self):
        self.run_tool.side_effect = [object(), {"ok": True}]
        self.done(function(), function("call2"))
        first, second, resume = self.sent()
        self.assertIn("error", json.loads(first["item"]["output"]))
        self.assertEqual(json.loads(second["item"]["output"]), {"ok": True})
        self.assertEqual(resume, {"type": "response.create"})


class RealtimeWorkerTest(unittest.TestCase):
    @patch.dict(tools_plug._REGISTRY, clear=True)
    def test_worker_reports_unknown_tool_then_runs_a_registered_tool(self):
        @tools_plug.tool(description="Echo a city")
        def echo(city):
            return {"city": city}

        resumed = threading.Event()
        sent = []

        def send(message):
            sent.append(message)
            if message["type"] == "response.create":
                resumed.set()

        conv = SimpleNamespace(
            running=True, log=Mock(), sock=SimpleNamespace(send=send), handled_tool_calls=set()
        )
        find_and_run(conv, {
            "type": "response.done",
            "response": {
                "status": "completed",
                "output": [function("unknown", "missing"), function("known", "echo")],
            },
        })
        self.assertTrue(resumed.wait(timeout=2))
        failed, succeeded, resume = sent
        self.assertIn("error", json.loads(failed["item"]["output"]))
        self.assertEqual(succeeded["item"]["call_id"], "known")
        self.assertEqual(json.loads(succeeded["item"]["output"]), {"city": "Toronto"})
        self.assertEqual(resume, {"type": "response.create"})
