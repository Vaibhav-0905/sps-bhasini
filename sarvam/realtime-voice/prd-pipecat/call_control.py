from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, Optional

from loguru import logger
from twilio.rest import Client

from compat_store import CALL_STATUS_MAP, now_iso, persist_call_statuses

from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMTextFrame,
    TTSStoppedFrame,
    UserStartedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

END_CALL_MARKER = "[[END_CALL:"
END_CALL_MARKER_RE = re.compile(r"\[\[END_CALL:([^\]]{0,128})\]\]", re.IGNORECASE)

TRANSFER_CALL_MARKER = "[[TRANSFER_CALL"
TRANSFER_CALL_MARKER_RE = re.compile(r"\[\[TRANSFER_CALL(?::([0-9+]{8,15}))?\]\]", re.IGNORECASE)

ALLOWED_END_CALL_REASONS = frozenset(
    {
        "abusive_caller",
        "callback_scheduled",
        "do_not_call",
        "issue_resolved",
        "no_response",
        "payment_committed",
        "user_requested_end",
        "wrong_number",
        "wrong_person",
    }
)


@dataclass
class PendingCallEndState:
    reason: Optional[str] = None
    transfer_number: Optional[str] = None

    def request(self, reason: str) -> None:
        self.reason = reason

    def request_transfer(self, number: str) -> None:
        self.transfer_number = number

    def cancel(self) -> Optional[str]:
        prev_reason = self.reason
        prev_transfer = self.transfer_number
        self.reason = None
        self.transfer_number = None
        return prev_reason or prev_transfer

    def take(self) -> Optional[str]:
        reason = self.reason
        self.reason = None
        return reason

    def take_transfer(self) -> Optional[str]:
        number = self.transfer_number
        self.transfer_number = None
        return number

    @property
    def has_pending(self) -> bool:
        return bool(self.reason or self.transfer_number)

    @property
    def has_pending_transfer(self) -> bool:
        return bool(self.transfer_number)


def _extract_control_markers(text: str, state: PendingCallEndState, default_transfer_number: str = "7977937805") -> str:
    def _replace_end(match: re.Match[str]) -> str:
        reason = str(match.group(1) or "").strip().lower()
        if reason in ALLOWED_END_CALL_REASONS:
            logger.info("Queued pending bot end-call action with reason={}", reason)
            state.request(reason)
        else:
            logger.warning("Ignoring unsupported end-call marker reason={}", reason)
        return ""

    def _replace_transfer(match: re.Match[str]) -> str:
        raw_number = (match.group(1) or "").strip()
        clean_number = re.sub(r"\D", "", raw_number) if raw_number else default_transfer_number
        if len(clean_number) >= 10:
            clean_number = clean_number[-10:]
        target_number = clean_number or default_transfer_number
        logger.info("Queued pending bot call transfer to agent_no={}", target_number)
        state.request_transfer(target_number)
        return ""

    text = END_CALL_MARKER_RE.sub(_replace_end, text)
    text = TRANSFER_CALL_MARKER_RE.sub(_replace_transfer, text)
    return text


_extract_end_call_markers = _extract_control_markers


def _split_safe_text(text: str) -> tuple[str, str]:
    upper_text = text.upper()
    for marker in (END_CALL_MARKER, TRANSFER_CALL_MARKER):
        upper_marker = marker.upper()
        marker_index = upper_text.find(upper_marker)
        if marker_index >= 0:
            return text[:marker_index], text[marker_index:]

    for marker in (END_CALL_MARKER, TRANSFER_CALL_MARKER):
        upper_marker = marker.upper()
        max_fragment_length = min(len(text), len(marker) - 1)
        for fragment_length in range(max_fragment_length, 0, -1):
            trailing_fragment = text[-fragment_length:]
            if upper_marker.startswith(trailing_fragment.upper()):
                return text[:-fragment_length], trailing_fragment

    return text, ""


class AssistantEndCallTagProcessor(FrameProcessor):
    def __init__(self, *, state: PendingCallEndState, default_transfer_number: str = "7977937805", **kwargs):
        super().__init__(**kwargs)
        self._state = state
        self._default_transfer_number = default_transfer_number
        self._pending_fragment = ""

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMTextFrame):
            await self._process_llm_text(frame.text)
            return

        if isinstance(frame, LLMFullResponseEndFrame):
            await self._flush_pending_fragment()
            await self.push_frame(frame, direction)
            return

        await self.push_frame(frame, direction)

    async def _process_llm_text(self, text: str) -> None:
        combined = _extract_control_markers(
            f"{self._pending_fragment}{text}",
            self._state,
            default_transfer_number=self._default_transfer_number,
        )
        safe_text, pending_fragment = _split_safe_text(combined)
        self._pending_fragment = pending_fragment
        if safe_text:
            await self.push_frame(LLMTextFrame(safe_text))

    async def _flush_pending_fragment(self) -> None:
        remaining = _extract_control_markers(
            self._pending_fragment,
            self._state,
            default_transfer_number=self._default_transfer_number,
        ).strip()
        self._pending_fragment = ""
        if remaining:
            await self.push_frame(LLMTextFrame(remaining))


class CallEndAfterSpeechProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        state: PendingCallEndState,
        call_sid: str,
        twilio_account_sid: str,
        twilio_auth_token: str,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._state = state
        self._call_sid = call_sid
        self._twilio_account_sid = twilio_account_sid
        self._twilio_auth_token = twilio_auth_token
        self._end_call_task: Optional[asyncio.Task] = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, (InterruptionFrame, UserStartedSpeakingFrame)) and self._state.has_pending:
                cancelled_reason = self._state.cancel()
                logger.info(
                    "Cancelled pending bot end-call action for call_sid={} because the caller interrupted reason={}",
                    self._call_sid,
                    cancelled_reason,
                )
            elif isinstance(frame, (BotStoppedSpeakingFrame, TTSStoppedFrame)):
                reason = self._state.take()
                if reason:
                    logger.info(
                        "Executing bot end-call action for call_sid={} after final bot speech reason={}",
                        self._call_sid,
                        reason,
                    )
                    self._end_call_task = asyncio.create_task(self._end_call(reason))

        await self.push_frame(frame, direction)

    async def _end_call(self, reason: str) -> None:
        try:
            call = await asyncio.to_thread(self._complete_call)
            tracked = CALL_STATUS_MAP.get(self._call_sid, {})
            tracked["status"] = str(getattr(call, "status", "completed") or "completed")
            tracked["endReason"] = reason
            tracked["updatedAt"] = now_iso()
            CALL_STATUS_MAP[self._call_sid] = tracked
            persist_call_statuses()
            logger.info(
                "Completed bot-driven call end for call_sid={} status={} reason={}",
                self._call_sid,
                tracked["status"],
                reason,
            )
        except Exception as exc:
            logger.exception(
                "Failed to complete bot-driven call end for call_sid={} reason={} error={}",
                self._call_sid,
                reason,
                exc,
            )

    def _complete_call(self):
        client = Client(self._twilio_account_sid, self._twilio_auth_token)
        return client.calls(self._call_sid).update(status="completed")


class PrudentCallControlAfterSpeechProcessor(FrameProcessor):
    """Executes call forwarding (agent transfer via VI exit message) or call completion for VI CPaaS."""

    def __init__(
        self,
        *,
        state: PendingCallEndState,
        call_sid: str,
        stream_sid: str,
        websocket: Any,
        serializer: Any,
        recorder: Optional[Any] = None,
        default_agent_number: str = "7977937805",
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._state = state
        self._call_sid = call_sid
        self._stream_sid = stream_sid
        self._websocket = websocket
        self._serializer = serializer
        self._recorder = recorder
        self._default_agent_number = default_agent_number
        self._action_task: Optional[asyncio.Task] = None
        self._action_executed = False
        self._pipeline_task: Optional[Any] = None

    def attach_task(self, task: Any) -> None:
        self._pipeline_task = task

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, (InterruptionFrame, UserStartedSpeakingFrame)) and self._state.has_pending:
                cancelled = self._state.cancel()
                logger.info(
                    "Cancelled pending call action for call_sid={} on interruption (cancelled={})",
                    self._call_sid,
                    cancelled,
                )
            elif isinstance(frame, (BotStoppedSpeakingFrame, TTSStoppedFrame)):
                # 1. First priority: Check if transfer to human agent was requested
                transfer_number = self._state.take_transfer()
                if transfer_number and not self._action_executed:
                    self._action_executed = True
                    logger.info(
                        "Executing bot call transfer for call_sid={} to agent_no={} after speech",
                        self._call_sid,
                        transfer_number,
                    )
                    self._action_task = asyncio.create_task(self._execute_transfer(transfer_number))
                elif not self._action_executed:
                    # 2. Check if normal call termination was requested
                    end_reason = self._state.take()
                    if end_reason:
                        self._action_executed = True
                        logger.info(
                            "Executing bot call end for call_sid={} reason={} after speech",
                            self._call_sid,
                            end_reason,
                        )
                        self._action_task = asyncio.create_task(self._execute_hangup(end_reason))

        await self.push_frame(frame, direction)

    async def _execute_transfer(self, target_agent_number: str) -> None:
        try:
            clean_number = re.sub(r"\D", "", target_agent_number)
            if len(clean_number) >= 10:
                clean_number = clean_number[-10:]
            target_no = clean_number or self._default_agent_number

            # Update call tracking
            tracked = CALL_STATUS_MAP.get(self._call_sid, {})
            tracked["status"] = "transferred"
            tracked["transferNumber"] = target_no
            tracked["endReason"] = "transferred_to_agent"
            tracked["updatedAt"] = now_iso()
            CALL_STATUS_MAP[self._call_sid] = tracked
            persist_call_statuses()

            if self._recorder:
                self._recorder.add_trace(
                    "call.transfer_initiated",
                    agentNumber=target_no,
                    callSid=self._call_sid,
                )

            # VI CPaaS Flow has Exit Parameter: Key="agent_no", Value="streaming_1_agent_no"
            params = {
                "agent_no": target_no,
                "agent_number": target_no,
                "streaming_1_agent_no": target_no,
                "action": "transfer",
                "rm_number": target_no,
            }
            if hasattr(self._serializer, "set_exit_parameters"):
                self._serializer.set_exit_parameters(params)

            exit_message = {
                "event": "exit",
                "room_id": self._stream_sid,
                "parameters": params,
                "exit": {
                    "parameters": params
                },
                **params,
            }
            logger.info(
                "VI CPaaS: Emitting exit message for call transfer call_sid={} room_id={} exit_message={}",
                self._call_sid,
                self._stream_sid,
                exit_message,
            )

            # Send exit directly over the WebSocket
            await self._websocket.send_text(json.dumps(exit_message))

            # Small pause so VI CPaaS receives and processes the frame
            await asyncio.sleep(0.4)

            # Cancel pipeline task or close websocket
            if self._pipeline_task:
                await self._pipeline_task.cancel()
            try:
                await self._websocket.close(code=1000)
            except Exception:
                pass
            logger.info("VI CPaaS: Closed websocket after exit transfer for call_sid={}", self._call_sid)
        except Exception as exc:
            logger.exception("Failed to execute call transfer for call_sid={}: {}", self._call_sid, exc)

    async def _execute_hangup(self, reason: str) -> None:
        try:
            tracked = CALL_STATUS_MAP.get(self._call_sid, {})
            tracked["status"] = "completed"
            tracked["endReason"] = reason
            tracked["updatedAt"] = now_iso()
            CALL_STATUS_MAP[self._call_sid] = tracked
            persist_call_statuses()

            exit_message = {
                "event": "exit",
                "room_id": self._stream_sid,
                "exit": {
                    "parameters": {}
                }
            }
            await self._websocket.send_text(json.dumps(exit_message))
            await asyncio.sleep(0.4)
            if self._pipeline_task:
                await self._pipeline_task.cancel()
            try:
                await self._websocket.close(code=1000)
            except Exception:
                pass
        except Exception as exc:
            logger.exception("Failed to execute call hangup for call_sid={}: {}", self._call_sid, exc)
