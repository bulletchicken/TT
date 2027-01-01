"""Replay Realtime events without an audio device, API key, or network."""

import json
import sys
import threading
import unittest
from concurrent.futures import TimeoutError
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from tt.brain.handlers import find_and_run, tools_plug
from tt.brain.handlers import websocket_tool_calls as tools


def channel(receive, dispatch=lambda f, *args: f(*args)):
    """Run the real send path with an offline data channel and a controlled event loop."""
    modules = {
        "av": Mock(), "httpx": Mock(),
        "aiortc": Mock(MediaStreamTrack=object),
        "aiortc.mediastreams": SimpleNamespace(MediaStreamError=Exception),
    }
    with patch.dict(sys.modules, modules):
        from tt.utils.realtime_webrtc import RealtimeWebRTC
    sock = RealtimeWebRTC.__new__(RealtimeWebRTC)
    sock._dc = SimpleNamespace(send=lambda raw: receive(json.loads(raw)))
    sock._loop = SimpleNamespace(call_soon_threadsafe=dispatch)
    return sock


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
        self.messages = []
        self.conv = SimpleNamespace(
            running=True,
            log=Mock(messages=[]),
            sock=channel(self.messages.append),
            handled_tool_calls=set(),
            pending_speech_id=None,
            user_transcripts={},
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
        return self.messages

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

    def commit_audio(self, item):
        find_and_run(self.conv, {"type": "input_audio_buffer.committed", "item_id": item})

    def transcribe(self, item, words):
        find_and_run(self.conv, {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": item, "transcript": words,
        })

    def test_memory_query_uses_last_three_turns_in_speech_order(self):
        for item in ("a", "b", "c", "d"):
            self.commit_audio(item)
        for item, words in (("a", "first"), ("c", "third"), ("b", "second"), ("d", "fourth")):
            self.transcribe(item, words)
        self.done(function(name="get_memories", arguments="{}"))
        self.run_tool.assert_called_once_with("get_memories", {"message": "second third fourth"})

    def test_failed_transcription_never_searches_the_previous_question(self):
        self.commit_audio("a")
        self.transcribe("a", "old question")
        self.commit_audio("b")
        find_and_run(self.conv, {
            "type": "conversation.item.input_audio_transcription.failed", "item_id": "b",
        })
        self.done(function(name="get_memories", arguments="{}"))
        self.run_tool.assert_not_called()
        error, resume = self.sent()
        self.assertIn("error", json.loads(error["item"]["output"]))
        self.assertEqual(resume, {"type": "response.create"})

    def test_new_question_prevents_a_slow_tool_from_starting_a_second_reply(self):
        self.commit_audio("a")
        self.transcribe("a", "old question")

        def new_question(*args):
            self.commit_audio("b")
            self.transcribe("b", "new question")
            return {"ok": True}

        self.run_tool.side_effect = new_question
        self.done(function())
        self.assertEqual([m["type"] for m in self.sent()], ["conversation.item.create"])

    def start_speech(self, item):
        find_and_run(self.conv, {"type": "input_audio_buffer.speech_started", "item_id": item})

    def test_cancelled_playback_does_not_clear_the_interruption(self):
        self.start_speech("new")
        find_and_run(self.conv, {"type": "response.output_audio.done"})
        self.done(status="cancelled")
        self.assertEqual(self.sent(), [])

    def test_tool_returns_its_result_without_talking_over_the_next_question(self):
        self.commit_audio("old")

        def interrupt(*args):
            self.start_speech("new")
            return {"ok": True}

        self.run_tool.side_effect = interrupt
        self.done(function())
        self.assertEqual([m["type"] for m in self.sent()], ["conversation.item.create"])
        self.assertEqual(self.sent()[0]["item"]["call_id"], "call1")

        self.run_tool.side_effect = None
        self.commit_audio("new")
        self.done(function("call2"))
        self.assertEqual(self.sent()[1]["item"]["call_id"], "call2")
        self.assertEqual(self.sent()[2:], [{"type": "response.create"}])

    def test_late_commit_for_previous_speech_does_not_end_the_interruption(self):
        self.start_speech("new")
        self.commit_audio("old")
        find_and_run(self.conv, {"type": "input_audio_buffer.speech_stopped", "item_id": "new"})
        self.done(function())
        self.assertEqual([m["type"] for m in self.sent()], ["conversation.item.create"])

    def test_speech_can_start_after_the_worker_queues_its_reply(self):
        queued = []
        self.conv.sock = channel(self.messages.append, lambda f, *args: queued.append((f, args)))
        self.done(function())
        self.start_speech("new")
        for callback, args in queued:
            callback(*args)
        self.assertEqual([m["type"] for m in self.sent()], ["conversation.item.create"])

    def test_missing_transcript_times_out_and_other_calls_continue(self):
        self.commit_audio("a")
        waiting = self.conv.user_transcripts["a"]
        with patch.object(waiting, "result", side_effect=TimeoutError):
            self.done(function(name="get_memories", arguments="{}"), function("next"))
        first, second, resume = self.sent()
        self.assertIn("error", json.loads(first["item"]["output"]))
        self.assertEqual(second["item"]["call_id"], "next")
        self.assertEqual(resume, {"type": "response.create"})
        self.run_tool.assert_called_once_with("get_weather", {"city": "Toronto"})

    def test_provider_error_details_are_not_read_back(self):
        self.run_tool.side_effect = RuntimeError("sensitive provider response")
        self.done(function())
        result, resume = self.sent()
        self.assertNotIn("sensitive provider response", str(result))
        self.assertIn("error", json.loads(result["item"]["output"]))

    def test_memory_without_speech_does_not_request_an_embedding(self):
        self.done(function(name="get_memories", arguments="{}"))
        self.run_tool.assert_not_called()
        self.assertEqual(self.sent()[-1], {"type": "response.create"})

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
    def test_worker_waits_for_its_own_transcript(self):
        waiting, resumed = threading.Event(), threading.Event()
        conv = SimpleNamespace(
            running=True, log=Mock(), handled_tool_calls=set(),
            pending_speech_id=None, user_transcripts={},
        )

        def send(msg):
            if msg["type"] == "response.create":
                resumed.set()

        conv.sock = channel(send)
        find_and_run(conv, {"type": "input_audio_buffer.committed", "item_id": "first"})
        first = conv.user_transcripts["first"]
        original = first.result

        def wait_for_speech(timeout):
            waiting.set()
            return original(timeout)

        run = Mock(return_value={})
        with patch.object(first, "result", wait_for_speech), patch.object(tools, "run_tool", run):
            find_and_run(conv, {
                "type": "response.done",
                "response": {
                    "status": "completed",
                    "output": [function(name="get_memories", arguments="{}")],
                },
            })
            self.assertTrue(waiting.wait(timeout=1))
            for item, text in (("other", "ignore"), ("first", "my interview")):
                find_and_run(conv, {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "item_id": item, "transcript": text,
                })
            self.assertTrue(resumed.wait(timeout=2))
            run.assert_called_once_with("get_memories", {"message": "my interview"})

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
            running=True, log=Mock(), sock=channel(send), pending_speech_id=None,
            handled_tool_calls=set(), user_transcripts={},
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


class BuiltinToolsTest(unittest.TestCase):
    @patch.dict(tools_plug._REGISTRY, clear=True)
    def test_sample_data_is_not_advertised_or_executed_as_live(self):
        with patch.dict(sys.modules, {"tt.brain.hippocampus.recall": Mock()}):
            import tt.brain.tools

            definitions = tools_plug.get_tool_definitions()
            self.assertEqual({d["name"] for d in definitions}, {"get_memories", "get_current_time"})
            client = Mock()
            tools_plug.register_with_elevenlabs(client)
            names = {c.args[0] for c in client.register.call_args_list}
            self.assertEqual(names, {"get_memories", "get_current_time"})
            with self.assertRaises(ValueError):
                tools_plug.run_tool("get_weather", {"city": "Toronto"})
