"""Régressions audio et Manual, sans clé API, réseau ni enregistrement réel.

Lancer : python -m unittest discover -s tests -v
"""

import asyncio
import io
import json
import queue
import threading
import time
import unittest
import wave
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import numpy as np

import audio_capture as ac
from app import App
from gemini_responder import GeminiResponder
from live_responder import LiveResponder, _pcm


def batch_responder(manual=True):
    responder = GeminiResponder.__new__(GeminiResponder)
    responder.manual = manual
    responder.model = "primary"
    responder.backup_model = "backup"
    responder.answer_style = "short"
    responder.answer_language = "en"  # comme le vrai constructeur (bouton FR / EN)
    responder.custom_instructions = ""
    responder.context = ""
    responder.history = deque(maxlen=6)
    responder._thinking_idx = {}
    return responder


def live_responder(manual=True):
    # Les vrais constructeurs ne font aucun appel, mais ces doublures rendent
    # aussi impossible tout accès API accidentel pendant les tests.
    with patch("live_responder.genai.Client"), patch("live_responder.GeminiResponder"):
        responder = LiveResponder("unused-key", "test-live", Mock())
    responder.manual = manual
    responder._out = asyncio.Queue()
    responder._awaiting_answer = True
    responder._turn_audio = [_pcm(np.full(ac.FRAME, 0.1, dtype=np.float32))]
    responder._t_end = time.perf_counter()
    responder._turn_id = 1
    responder._heard = "Thanks for coming in today."
    return responder


class AudioCaptureTests(unittest.TestCase):
    def test_manual_short_question_after_pause_is_buffered_until_send(self):
        app = App.__new__(App)
        app.s = {"send_mode": "manual"}
        app.live = None
        app._manual_buf = []
        app._manual_frames = 0
        app._manual_lock = threading.Lock()
        app.seg_q = queue.Queue()
        app.ui_q = queue.Queue()
        listener = ac.AudioListener("test", app._on_segment, on_stream=app._on_stream,
                                    on_flush=app._on_flush, min_speech_ms=60)
        voice = np.full(ac.FRAME, 0.1, dtype=np.float32)
        silence = np.zeros(ac.FRAME, dtype=np.float32)
        for frame in [voice] * 3 + [silence] * 30:
            listener.process(frame)
        self.assertTrue(app.seg_q.empty())
        listener.force_flush()
        listener.process(silence)
        samples, _, manual = app.seg_q.get_nowait()
        self.assertTrue(manual)
        self.assertGreater(float(np.max(samples)), 0)
        self.assertEqual(app._manual_buf, [])
        self.assertTrue(app.seg_q.empty())

    def test_default_output_uses_exact_id_when_names_collide(self):
        with patch.object(ac.sc, "default_speaker", return_value=SimpleNamespace(
                id="exact-render-endpoint", name="Same device name")), \
                patch.object(ac.sc, "get_microphone") as get_mic:
            ac._resolve(ac.DEFAULT_OUTPUT)
        get_mic.assert_called_once_with(id="exact-render-endpoint", include_loopback=True)

    def test_capture_keeps_right_channel_audio_and_uses_native_channels(self):
        frames = []
        listener = ac.AudioListener("test", frames.append)
        source = Mock(channels=2)
        # A voice present only on the right must reach the mono stream.
        stereo = np.column_stack((np.zeros(ac.FRAME), np.ones(ac.FRAME) * 0.2))

        def record(**kwargs):
            listener.stop()
            return stereo

        source.recorder.return_value = recorder_context = MagicMock()
        recorder_context.__enter__.return_value.record.side_effect = record
        listener.process = Mock()
        with patch.object(ac, "_resolve", return_value=source):
            listener.run()
        source.recorder.assert_called_once_with(samplerate=ac.SAMPLE_RATE, channels=2,
                                               blocksize=ac.FRAME * 4)
        samples = listener.process.call_args.args[0]
        np.testing.assert_allclose(samples, 0.1)
        self.assertEqual(samples.dtype, np.float32)

    def test_send_accepts_very_short_question(self):
        segmenter = ac.Segmenter()
        voice = np.full(ac.FRAME, 0.1, dtype=np.float32)
        segmenter.feed(voice, -20)
        segmenter.feed(voice, -20)
        self.assertIsNotNone(segmenter.flush())
        self.assertFalse(segmenter.active)

    def test_automatic_mode_still_filters_short_click(self):
        segmenter = ac.Segmenter()
        voice = np.full(ac.FRAME, 0.1, dtype=np.float32)
        silence = np.zeros(ac.FRAME, dtype=np.float32)
        segments = [segmenter.feed(voice, -20) for _ in range(2)]
        segments += [segmenter.feed(silence, -90) for _ in range(30)]
        self.assertTrue(all(segment is None for segment in segments))

    def test_short_manual_live_utterance_survives_pause_until_send(self):
        responder = live_responder()
        responder._send = Mock()
        responder.speech_start(np.full(ac.FRAME * 2, 0.1, dtype=np.float32))
        responder.speech_frame(np.zeros(ac.FRAME, dtype=np.float32))
        responder.speech_end()
        responder._send.assert_not_called()
        self.assertTrue(responder.send_now())
        self.assertEqual([call.args[0][0] for call in responder._send.call_args_list],
                         ["start", "audio", "end"])
        self.assertFalse(responder.send_now())


class ManualResponseTests(unittest.TestCase):
    def test_manual_worker_sends_structured_config_and_handles_fragmented_result(self):
        responder = batch_responder(manual=False)
        responder.client = Mock()
        raw = json.dumps({"transcript": "Hello", "is_question": False,
                          "title": "Opening the conversation", "body": "Hello, glad to be here."})
        chunks = [SimpleNamespace(text=raw[:20], usage_metadata=None),
                  SimpleNamespace(text=raw[20:], usage_metadata=None)]
        responder.client.models.generate_content_stream.return_value = (chunk for chunk in chunks)
        emit = Mock()
        responder.process(b"audio", emit, manual=True)
        config = responder.client.models.generate_content_stream.call_args.kwargs["config"]
        self.assertEqual(config.response_mime_type, "application/json")
        emit.assert_any_call("question", text="Opening the conversation", qtype="note")
        emit.assert_any_call("delta", text="Hello, glad to be here.")
        self.assertEqual(emit.call_args.args[0], "done")

    def process(self, replies, manual=True):
        responder = batch_responder(manual=manual)
        # Fragmenter la réponse comme le ferait le streaming réseau.
        responder._race = Mock(side_effect=[(part for part in (s[:11], s[11:])) for s in replies])
        events = []
        responder.process(b"audio", lambda kind, **data: events.append((kind, data)))
        return responder, events

    def test_question_is_title_and_has_answer(self):
        _, events = self.process([json.dumps({
            "transcript": "Pourquoi ce poste ?", "is_question": True,
            "title": "Why are you interested in this role?",
            "body": "This role fits my experience and goals.",
        })])
        self.assertEqual(events[1], ("question", {
            "text": "Why are you interested in this role?", "qtype": "question"}))
        self.assertEqual(events[2][0], "delta")
        self.assertEqual(events[-1][0], "done")
        self.assertNotIn("none", [kind for kind, _ in events])

    def test_statement_has_descriptive_title_and_useful_reply(self):
        responder, events = self.process([json.dumps({
            "transcript": "Merci d'être venu.", "is_question": False,
            "title": "Opening the interview",
            "body": "Thank you for having me. I'm pleased to be here.",
        })])
        self.assertEqual(events[1][1]["qtype"], "note")
        self.assertEqual(events[1][1]["text"], "Opening the interview")
        self.assertIn("Thank you", events[2][1]["text"])
        self.assertEqual(list(responder.history), ["Merci d'être venu."])

    def test_old_none_or_malformed_output_is_retried(self):
        good = json.dumps({"transcript": "Hello", "is_question": False,
                           "title": "Opening the conversation", "body": "Hello, glad to be here."})
        responder, events = self.process(["T: Hello\nQ: NONE", good])
        self.assertEqual(responder._race.call_count, 2)
        self.assertEqual([kind for kind, _ in events], ["transcript", "question", "delta", "done"])

    def test_empty_body_never_looks_like_success(self):
        bad = json.dumps({"transcript": "Hello", "is_question": False,
                          "title": "Opening the conversation", "body": " "})
        responder, events = self.process([bad, bad])
        self.assertEqual(responder._race.call_count, 2)
        self.assertEqual([kind for kind, _ in events], ["error"])

    def test_auto_still_ignores_statement(self):
        _, events = self.process(["T: Hello there.\nQ: NONE\n"], manual=False)
        self.assertEqual([kind for kind, _ in events], ["transcript", "none"])

    def test_request_mode_survives_later_mode_change(self):
        responder = batch_responder(manual=False)
        responder._race = Mock(return_value=(part for part in [json.dumps({
            "transcript": "Hello", "is_question": False,
            "title": "Opening the conversation", "body": "Hello, glad to be here.",
        })]))
        emit = Mock()
        responder.process(b"audio", emit, manual=True)
        self.assertIn("done", [call.args[0] for call in emit.call_args_list])
        self.assertFalse(responder.manual)


class LiveResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_manual_question_and_note_are_displayed_with_correct_titles(self):
        for is_question in (True, False):
            with self.subTest(is_question=is_question):
                responder = live_responder()
                session = SimpleNamespace(send_tool_response=AsyncMock())
                fc = SimpleNamespace(id="1", name="afficher_reponse", args={
                    "title": "Why this role?" if is_question else "Opening the interview",
                    "body": "A useful reply.", "is_question": is_question})
                await responder._on_call(session, fc)
                responder.emit.assert_any_call("question", text=fc.args["title"],
                                               qtype="question" if is_question else "note")
                responder.emit.assert_any_call("delta", text="A useful reply.")
                self.assertFalse(responder._awaiting_answer)
                self.assertEqual(responder._turn_audio, [])
                responder._fallback.process.assert_not_called()

    async def test_invalid_manual_result_uses_original_audio_and_context(self):
        for args in ({"title": "Incomplete", "body": ""},
                     {"title": "Bad flag", "body": "Useful", "is_question": "false"}):
            with self.subTest(args=args):
                responder = live_responder()
                responder.context = "User-provided notes"
                responder._fallback.process.side_effect = lambda audio, emit, **kwargs: (
                    emit("question", text="Opening the interview", qtype="note"),
                    emit("delta", text="Thank you for having me."),
                    emit("done", first_s=1, total_s=1, model="fallback"))
                session = SimpleNamespace(send_tool_response=AsyncMock())
                await responder._on_call(session, SimpleNamespace(
                    id="1", name="afficher_reponse", args=args))
                await responder._fallback_task
                self.assertTrue(responder._fallback.process.call_args.kwargs["manual"])
                self.assertEqual(responder._fallback.context, "User-provided notes")
                wav = responder._fallback.process.call_args.args[0]
                with wave.open(io.BytesIO(wav), "rb") as audio:
                    self.assertEqual(audio.getnchannels(), 1)
                    self.assertEqual(audio.getnframes(), ac.FRAME)
                responder.emit.assert_any_call("question", text="Opening the interview", qtype="note")
                responder.emit.assert_any_call("done", first_s=1, total_s=1, model="fallback",
                                               fallback_reason="Live returned an invalid answer format")
                self.assertFalse(responder._awaiting_answer)
                self.assertEqual(responder._out.get_nowait(), ("restart", None))

    async def test_manual_no_question_recovers_instead_of_disappearing(self):
        responder = live_responder()
        session = SimpleNamespace(send_tool_response=AsyncMock())
        await responder._on_call(session, SimpleNamespace(id="1", name="no_question", args={}))
        await responder._fallback_task
        responder._fallback.process.assert_called_once()
        responder.emit.assert_any_call("info", text="Live marked the clip as no question. Recovering with Flash Lite…")
        self.assertNotIn("none", [call.args[0] for call in responder.emit.call_args_list])

    async def test_auto_no_question_is_still_silent(self):
        responder = live_responder(manual=False)
        session = SimpleNamespace(send_tool_response=AsyncMock())
        await responder._on_call(session, SimpleNamespace(id="1", name="no_question", args={}))
        responder.emit.assert_any_call("none")
        responder._fallback.process.assert_not_called()

    async def test_manual_spoken_fallback_does_not_use_transcript_as_fake_question(self):
        responder = live_responder()
        responder._spoken = "Thank you for having me today."
        responder._on_turn_complete()
        responder._on_turn_complete()  # un seul secours malgré deux événements de fin
        await responder._fallback_task
        responder._fallback.process.assert_called_once()
        responder.emit.assert_any_call("info", text="Live answered with speech only. Recovering with Flash Lite…")
        self.assertNotIn("question", [call.args[0] for call in responder.emit.call_args_list])

    async def test_disconnected_answer_watch_cannot_trigger_a_second_retry(self):
        responder = live_responder()
        old_session, current_session = object(), object()
        responder._session = current_session
        with patch("live_responder.ANSWER_TIMEOUT_S", 0):
            await responder._watch_answer(old_session, responder._turn_id, final=True)
            self.assertIsNone(responder._fallback_task)
            self.assertTrue(responder._out.empty())
            await responder._watch_answer(current_session, responder._turn_id, final=True)
        await responder._fallback_task
        responder._fallback.process.assert_called_once()
        responder.emit.assert_any_call("info", text="Live retry timed out. Recovering with Flash Lite…")

    async def test_duplicate_function_call_does_not_duplicate_answer(self):
        responder = live_responder()
        session = SimpleNamespace(send_tool_response=AsyncMock())
        fc = SimpleNamespace(id="1", name="afficher_reponse", args={
            "title": "Opening the interview", "body": "Thank you.", "is_question": False})
        await responder._on_call(session, fc)
        await responder._on_call(session, fc)
        self.assertEqual(sum(call.args[0] == "question" for call in responder.emit.call_args_list), 1)
        self.assertEqual(session.send_tool_response.await_count, 2)

    async def test_held_turns_are_sent_one_at_a_time(self):
        responder = live_responder()
        responder._awaiting_answer = False
        responder._held = [("start", None), ("audio", b"a"), ("end", None),
                           ("start", None), ("audio", b"b"), ("end", None)]
        sent = []

        async def send_item(session, kind, data):
            sent.append(kind)
            if kind == "end":
                responder._awaiting_answer = True

        responder._send_item = send_item
        await responder._flush_held(None)
        self.assertEqual(sent, ["start", "audio", "end"])
        self.assertEqual(responder._held, [("start", None), ("audio", b"b"), ("end", None)])


if __name__ == "__main__":
    unittest.main()
