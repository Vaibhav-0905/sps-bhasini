from __future__ import annotations

import sys
import unittest
import uuid
import wave
from pathlib import Path

ANALYSIS_ROOT = Path(__file__).resolve().parents[1]
if str(ANALYSIS_ROOT) not in sys.path:
    sys.path.insert(0, str(ANALYSIS_ROOT))

from app.engine import _resolve_duration_seconds
from app.schemas import AnalysisRequest


class EngineTests(unittest.TestCase):
    def test_resolve_duration_seconds_prefers_timestamp_delta(self) -> None:
        request = AnalysisRequest(
            startedAt="2026-04-10T10:00:00Z",
            endedAt="2026-04-10T10:05:05Z",
            durationSeconds=505,
        )

        resolved = _resolve_duration_seconds(request, None)

        self.assertEqual(resolved, 305)

    def test_resolve_duration_seconds_prefers_audio_length_over_metadata(self) -> None:
        temp_dir = ANALYSIS_ROOT / "tests" / f".tmp-{uuid.uuid4().hex}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        audio_path = temp_dir / "call.wav"
        try:
            with wave.open(str(audio_path), "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(1)
                wav_file.writeframes(b"\x00\x00" * 305)

            request = AnalysisRequest(durationSeconds=505)

            resolved = _resolve_duration_seconds(request, audio_path)

            self.assertEqual(resolved, 305)
        finally:
            if audio_path.exists():
                audio_path.unlink()
            if temp_dir.exists():
                temp_dir.rmdir()


if __name__ == "__main__":
    unittest.main()
