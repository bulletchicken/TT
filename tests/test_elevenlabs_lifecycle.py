"""Exercise the wake loop without devices, credentials or an agent connection."""

import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from tt.main import run
from tt.state_manager import State, StateManager


class ElevenLabsSessionTest(unittest.TestCase):
    def setUp(self):
        self.audio = Mock()
        self.session = Mock(
            spec=["start_session", "wait_for_session_end", "end_session", "audio_interface"],
            audio_interface=self.audio,
        )
        self.ended = None

        def conversation(*args, **kwargs):
            self.ended = kwargs.get("callback_end_session")
            return self.session

        def end():
            if self.ended:
                self.ended()

        self.session.end_session.side_effect = end
        self.wake = Mock()
        modules = {
            "elevenlabs.client": SimpleNamespace(ElevenLabs=Mock()),
            "elevenlabs.conversational_ai.conversation": SimpleNamespace(
                Conversation=conversation, ClientTools=Mock(), AudioInterface=object
            ),
            "tt.config": SimpleNamespace(
                AUDIO_BACKEND="python", ELEVENLABS_AGENT_ID="agent", ELEVENLABS_API_KEY=None
            ),
            "tt.brain.tools": Mock(),
            "tt.brain.handlers.tools_plug": SimpleNamespace(
                register_with_elevenlabs=Mock(), run_tool=Mock()
            ),
            "tt.utils.audio_interface": SimpleNamespace(PyAudioInterface=lambda: self.audio),
            "tt.ears.wakeword_start": SimpleNamespace(wait_for_wakeword=self.wake),
        }
        imported = patch.dict(sys.modules, modules)
        imported.start()
        self.addCleanup(imported.stop)
        self.states = []
        manager = StateManager()
        manager.on_change(lambda old, new: self.states.append(new))
        factory = patch("tt.main.StateManager", return_value=manager)
        factory.start()
        self.addCleanup(factory.stop)

    def test_remote_close_returns_to_wake_word_after_the_worker_finishes(self):
        def remote_close():
            self.assertEqual(self.wake.call_count, 1)
            self.assertEqual(self.states, [State.ACTIVE])
            self.session.end_session()

        self.session.wait_for_session_end.side_effect = remote_close
        self.wake.side_effect = [None, KeyboardInterrupt]
        run()
        self.assertEqual(self.wake.call_count, 2)
        self.assertEqual(self.states, [State.ACTIVE, State.WINDING_DOWN, State.IDLE])
        self.session.wait_for_session_end.assert_called_once()
        self.session.end_session.assert_called_once()

    def test_ctrl_c_ends_the_session_before_exiting(self):
        self.wake.side_effect = [None, AssertionError("unexpected restart")]
        self.session.wait_for_session_end.side_effect = [KeyboardInterrupt, None]
        run()
        self.assertEqual(self.session.method_calls[:4], [
            call.start_session(), call.wait_for_session_end(),
            call.end_session(), call.wait_for_session_end(),
        ])
        self.assertEqual(self.states, [State.ACTIVE, State.WINDING_DOWN, State.IDLE])

    def test_failed_start_releases_the_client_tools(self):
        self.session.start_session.side_effect = RuntimeError("offline")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            run()
        self.session.end_session.assert_called_once()
        self.session.wait_for_session_end.assert_not_called()
        self.assertEqual(self.states, [State.ACTIVE, State.WINDING_DOWN, State.IDLE])

    def test_worker_that_exits_before_connecting_releases_the_sdk(self):
        self.wake.side_effect = [None, KeyboardInterrupt]
        self.session.wait_for_session_end.return_value = None
        run()
        self.session.end_session.assert_called_once()
        self.assertEqual(self.states, [State.ACTIVE, State.WINDING_DOWN, State.IDLE])


class PythonAudioTest(unittest.TestCase):
    def setUp(self):
        self.pa = Mock()
        self.pa.get_default_output_device_info.return_value = {"defaultSampleRate": 16000}
        self.mic, self.speaker = Mock(), Mock()
        self.pa.open.side_effect = lambda **options: self.mic if options.get("input") else self.speaker
        self.driver = Mock(PyAudio=Mock(return_value=self.pa))
        with patch.dict(sys.modules, {
            "pyaudio": self.driver,
            "audioop": Mock(),
            "elevenlabs.conversational_ai.conversation": SimpleNamespace(AudioInterface=object),
        }):
            from tt.utils.audio_interface import PyAudioInterface
            self.audio = PyAudioInterface()
        self.pa.terminate.reset_mock()
        self.addCleanup(self.audio.stop_event.set)

    def test_shutdown_joins_playback_and_releases_each_device_once(self):
        played = threading.Event()
        self.speaker.write.side_effect = lambda data: played.set()
        self.audio.start(Mock())
        self.audio.output(b"\x00\x00")
        self.assertTrue(played.wait(1))
        self.audio.stop()
        self.audio.stop()
        self.assertTrue(self.audio.stop_event.is_set())
        for stream in [self.mic, self.speaker]:
            self.assertEqual(stream.method_calls[-2:], [call.stop_stream(), call.close()])
            stream.close.assert_called_once()
        self.pa.terminate.assert_called_once()

    def test_socket_close_in_mic_callback_defers_device_release(self):
        def disconnected(data):
            self.audio.stop()
            self.mic.close.assert_not_called()
            self.speaker.close.assert_not_called()

        self.audio.start(disconnected)
        receive = self.pa.open.call_args_list[0].kwargs["stream_callback"]
        self.assertEqual(receive(b"silence", 1, None, None), (None, self.driver.paComplete))
        self.audio.stop()
        self.mic.close.assert_called_once()
        self.speaker.close.assert_called_once()
        self.assertEqual(receive(b"late", 1, None, None), (None, self.driver.paComplete))

    def test_stop_before_the_first_audio_frame(self):
        self.audio.stop()
        self.audio.start(Mock())
        self.pa.open.assert_not_called()
