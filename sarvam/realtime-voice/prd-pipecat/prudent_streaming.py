from __future__ import annotations

import base64
import json
from typing import Any

from loguru import logger

from pipecat.frames.frames import (
    AudioRawFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
)
from pipecat.serializers.base_serializer import FrameSerializer


class PrudentStreamingFrameSerializer(FrameSerializer):
    """Serializer for VI CPaaS bidirectional voice streaming.

    VI sends JSON websocket events and base64-encoded raw PCM16 audio at 8 kHz.
    The same PCM16/8 kHz format is used for audio sent back to VI.
    """

    class InputParams(FrameSerializer.InputParams):
        sample_rate: int = 8000
        num_channels: int = 1

    def __init__(
        self,
        *,
        room_id: str,
        call_id: str,
        params: InputParams | None = None,
    ) -> None:
        params = params or PrudentStreamingFrameSerializer.InputParams()
        super().__init__(params)
        self._params = params
        self._room_id = str(room_id)
        self._call_id = str(call_id)
        self._sample_rate = int(params.sample_rate)
        self._sequence_number = 1
        self._chunk_number = 1
        self._output_timestamp_ms = 0
        # VI Flow is configured for 1600-byte chunks (~100 ms at 8 kHz PCM16).
        # Pipecat TTS commonly emits much smaller frames, so buffer them here.
        self._output_buffer = bytearray()
        self._vi_chunk_bytes = 1600
        self._exit_parameters: dict[str, Any] = {}

    def set_exit_parameters(self, params: dict[str, Any]) -> None:
        """Configure parameters to be passed in the VI exit message."""
        self._exit_parameters = dict(params or {})

    async def setup(self, frame: Any) -> None:
        # VI and the Pipecat pipeline are both configured for 8 kHz PCM16.
        # Keep the configured transport rate if the caller overrides it.
        self._sample_rate = int(getattr(frame, "audio_in_sample_rate", self._sample_rate) or self._sample_rate)

    async def serialize(self, frame: Frame) -> str | bytes | None:
        if isinstance(frame, InterruptionFrame):
            self._output_buffer.clear()
            return json.dumps({"event": "clear", "room_id": self._room_id})

        if isinstance(frame, (EndFrame, CancelFrame)):
            # VI documentation specifies sending an exit event to terminate
            # the active streaming session gracefully so IVR continues to next logic.
            params = dict(self._exit_parameters or {})
            msg = {
                "event": "exit",
                "room_id": self._room_id,
                "parameters": params,
                "exit": {
                    "parameters": params
                },
            }
            if params:
                msg.update(params)
            return json.dumps(msg)

        if isinstance(frame, AudioRawFrame):
            if not frame.audio:
                return None
            self._output_buffer.extend(frame.audio)
            if len(self._output_buffer) < self._vi_chunk_bytes:
                return None

            chunk = bytes(self._output_buffer[:self._vi_chunk_bytes])
            del self._output_buffer[:self._vi_chunk_bytes]
            payload = base64.b64encode(chunk).decode("ascii")
            duration_ms = int(
                len(chunk) * 1000 / max(1, 2 * self._params.num_channels * self._sample_rate)
            )
            message = {
                "event": "media",
                "sequence_number": self._sequence_number,
                "room_id": self._room_id,
                "media": {
                    "chunk": self._chunk_number,
                    "timestamp": str(self._output_timestamp_ms),
                    "payload": payload,
                },
            }
            self._sequence_number += 1
            self._chunk_number += 1
            self._output_timestamp_ms += duration_ms
            return json.dumps(message)

        return None

    async def deserialize(self, data: str | bytes) -> Frame | None:
        if isinstance(data, bytes):
            data = data.decode("utf-8")

        message = json.loads(data)
        event = str(message.get("event") or "").lower()

        if event == "media":
            media = message.get("media") or {}
            payload = media.get("payload")
            if not payload:
                return None
            audio = base64.b64decode(payload)
            if not audio:
                return None
            return InputAudioRawFrame(
                audio=audio,
                num_channels=self._params.num_channels,
                sample_rate=self._sample_rate,
            )

        if event == "clear":
            return InterruptionFrame()
        if event == "stop":
            logger.info("VI streaming stop received call_id={} room_id={}", self._call_id, self._room_id)
            return EndFrame()
        if event == "dtmf":
            dtmf_data = message.get("dtmf") or {}
            logger.info(
                "VI streaming DTMF received call_id={} room_id={} digit={} duration={}",
                self._call_id,
                self._room_id,
                dtmf_data.get("digit"),
                dtmf_data.get("duration"),
            )
            return None
        if event == "mark":
            mark_data = message.get("mark") or {}
            logger.debug(
                "VI streaming mark received call_id={} room_id={} name={}",
                self._call_id,
                self._room_id,
                mark_data.get("name"),
            )
            return None

        # connected/start are control events consumed before PipelineRunner starts.
        return None


import time


async def wait_for_prudent_start(websocket) -> dict[str, Any]:
    """Read VI's connected/start handshake and return the normalized start event."""
    while True:
        raw_message = await websocket.receive_text()
        logger.info("VI handshake incoming raw event: {}", raw_message)
        payload = json.loads(raw_message)
        event = str(payload.get("event") or "").lower()

        if event == "connected":
            continue
        if event == "start":
            start = payload.get("start") or {}
            if not isinstance(start, dict):
                start = {}
            clean_start = {str(k).strip(): v for k, v in start.items()} if isinstance(start, dict) else {}
            call_id = (
                clean_start.get("call_id")
                or clean_start.get("callId")
                or payload.get("call_id")
                or payload.get("callId")
                or clean_start.get("session_id")
                or payload.get("session_id")
                or f"vi_call_{int(time.time()*1000)}"
            )
            room_id = (
                clean_start.get("room_id")
                or clean_start.get("roomId")
                or payload.get("room_id")
                or payload.get("roomId")
                or clean_start.get("stream_id")
                or payload.get("stream_id")
                or f"vi_room_{int(time.time()*1000)}"
            )
            logger.info(
                "VI streaming handshake connected call_id={} room_id={} start_keys={}",
                call_id,
                room_id,
                sorted(clean_start.keys()),
            )

            custom_params = (
                clean_start.get("custom_params")
                or clean_start.get("customParameters")
                or clean_start.get("custom_parameters")
                or {}
            )
            normalized = {
                "event": "start",
                "start": {
                    "callSid": str(call_id),
                    "streamSid": str(room_id),
                    "customParameters": custom_params if isinstance(custom_params, dict) else {},
                    "vi": clean_start,
                },
            }
            return normalized
        if event == "stop":
            raise RuntimeError("VI sent stop before start.")

