from __future__ import annotations

import asyncio
import sys
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
from google.genai.errors import ClientError

ANALYSIS_ROOT = Path(__file__).resolve().parents[1]
if str(ANALYSIS_ROOT) not in sys.path:
    sys.path.insert(0, str(ANALYSIS_ROOT))

from app.main import _parse_transcript_form_field, analyze_upload
from app.schemas import ExternalCallQCResponse


class _FakeUploadFile:
    def __init__(self, *, filename: str, content_type: str, payload: bytes) -> None:
        self.filename = filename
        self.content_type = content_type
        self._buffer = BytesIO(payload)

    async def read(self) -> bytes:
        return self._buffer.read()


class _EngineStub:
    def __init__(self) -> None:
        self.last_request = None
        self.last_audio_filename = None
        self.last_audio_bytes = None

    async def analyze_request(self, request, *, audio_bytes: bytes | None = None, audio_filename: str | None = None):
        self.last_request = request
        self.last_audio_bytes = audio_bytes
        self.last_audio_filename = audio_filename
        return ExternalCallQCResponse()


class _GeminiErrorEngineStub:
    async def analyze_request(self, request, *, audio_bytes: bytes | None = None, audio_filename: str | None = None):
        raise ClientError(404, {"error": {"status": "NOT_FOUND", "message": "model missing"}})


class MainTests(unittest.TestCase):
    def test_parse_transcript_form_field_accepts_actionabl_array(self) -> None:
        parsed = _parse_transcript_form_field(
            """
            [
              {"speaker":"agent","text":"Hello there","language":"en-IN","source":"realtime_stt","atMs":0},
              {"speaker":"customer","text":"Namaste","language":"hi-IN","source":"realtime_stt","atMs":1200}
            ]
            """
        )

        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].speaker, "agent")
        self.assertEqual(parsed[0].source, "realtime_stt")
        self.assertEqual(parsed[1].speaker, "user")
        self.assertEqual(parsed[1].at_ms, 1200)

    def test_parse_transcript_form_field_accepts_actionabl_upload_shape_with_optional_voice_times(self) -> None:
        parsed = _parse_transcript_form_field(
            """
            [
              {"Speker":"SPEAKER_01","voice_start_time":0,"voice_end_time":3.45,"Text":"Good morning, [inaudible] here from [inaudible]..."},
              {"Speker":"SPEAKER_00","Text":"Okay, what?"}
            ]
            """
        )

        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].speaker, "agent")
        self.assertEqual(parsed[0].text, "Good morning, [inaudible] here from [inaudible]...")
        self.assertEqual(parsed[0].voice_start_time, 0.0)
        self.assertEqual(parsed[0].voice_end_time, 3.45)
        self.assertEqual(parsed[0].at_ms, 0)
        self.assertEqual(parsed[1].speaker, "user")
        self.assertEqual(parsed[1].text, "Okay, what?")
        self.assertIsNone(parsed[1].voice_start_time)
        self.assertIsNone(parsed[1].voice_end_time)
        self.assertIsNone(parsed[1].at_ms)

    def test_parse_transcript_form_field_rejects_non_array_json(self) -> None:
        with self.assertRaisesRegex(ValueError, "JSON array"):
            _parse_transcript_form_field('{"speaker":"agent","text":"Hello"}')

    def test_parse_transcript_form_field_accepts_console_style_dump(self) -> None:
        parsed = _parse_transcript_form_field(
            """
            p.transcript
            (2) [{…}, {…}]
            0: {speaker: 'agent', text: 'Good morning', language: 'en-IN', source: 'tts', atMs: 8718}
            1: {speaker: 'user', text: 'What kind of matter?', language: 'en-IN', source: 'realtime_stt', atMs: 13436}
            length: 2
            [[Prototype]]: Array(0)
            """
        )

        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].speaker, "agent")
        self.assertEqual(parsed[0].source, "tts")
        self.assertEqual(parsed[1].speaker, "user")
        self.assertEqual(parsed[1].at_ms, 13436)

    def test_analyze_upload_passes_transcript_entries_into_request_dialogue(self) -> None:
        engine = _EngineStub()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=engine)))
        audio_file = _FakeUploadFile(filename="sample.wav", content_type="audio/wav", payload=b"RIFF")
        transcript = '[{"speaker":"agent","text":"Hello","language":"en-IN","source":"realtime_stt","atMs":0}]'

        response = asyncio.run(analyze_upload(request, audio_file=audio_file, transcript=transcript))

        self.assertIsInstance(response, ExternalCallQCResponse)
        self.assertIsNotNone(engine.last_request)
        self.assertEqual(len(engine.last_request.dialogue), 1)
        self.assertEqual(engine.last_request.dialogue[0].text, "Hello")
        self.assertEqual(engine.last_request.dialogue[0].source, "realtime_stt")
        self.assertEqual(engine.last_audio_filename, "sample.wav")
        self.assertEqual(engine.last_audio_bytes, b"RIFF")

    def test_analyze_upload_passes_actionabl_transcript_shape_into_request_dialogue(self) -> None:
        engine = _EngineStub()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=engine)))
        audio_file = _FakeUploadFile(filename="sample.wav", content_type="audio/wav", payload=b"RIFF")
        transcript = (
            '[{"Speker":"SPEAKER_01","voice_start_time":0,"voice_end_time":3.45,'
            '"Text":"Good morning"},{"Speker":"SPEAKER_00","Text":"Okay, what?"}]'
        )

        response = asyncio.run(analyze_upload(request, audio_file=audio_file, transcript=transcript))

        self.assertIsInstance(response, ExternalCallQCResponse)
        self.assertIsNotNone(engine.last_request)
        self.assertEqual(len(engine.last_request.dialogue), 2)
        self.assertEqual(engine.last_request.dialogue[0].speaker, "agent")
        self.assertEqual(engine.last_request.dialogue[0].text, "Good morning")
        self.assertEqual(engine.last_request.dialogue[0].voice_start_time, 0.0)
        self.assertEqual(engine.last_request.dialogue[0].voice_end_time, 3.45)
        self.assertEqual(engine.last_request.dialogue[1].speaker, "user")
        self.assertEqual(engine.last_request.dialogue[1].text, "Okay, what?")

    def test_analyze_upload_rejects_invalid_transcript_payload(self) -> None:
        engine = _EngineStub()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=engine)))
        audio_file = _FakeUploadFile(filename="sample.wav", content_type="audio/wav", payload=b"RIFF")

        with self.assertRaises(HTTPException) as context:
            asyncio.run(analyze_upload(request, audio_file=audio_file, transcript="not-json"))

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("`transcript`", context.exception.detail)

    def test_analyze_upload_maps_gemini_api_errors_to_bad_gateway(self) -> None:
        engine = _GeminiErrorEngineStub()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=engine)))
        audio_file = _FakeUploadFile(filename="sample.wav", content_type="audio/wav", payload=b"RIFF")

        with self.assertRaises(HTTPException) as context:
            asyncio.run(analyze_upload(request, audio_file=audio_file, transcript=None))

        self.assertEqual(context.exception.status_code, 502)
        self.assertIn("Gemini API request failed", context.exception.detail)


if __name__ == "__main__":
    unittest.main()
