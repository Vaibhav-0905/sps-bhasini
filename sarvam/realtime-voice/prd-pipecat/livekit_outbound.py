from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from loguru import logger


def _preview_livekit_items(items: Any, *, limit: int = 5) -> list[dict[str, Any]]:
    preview: list[dict[str, Any]] = []
    for item in list(items or [])[:limit]:
        preview.append(
            {
                "id": getattr(item, "id", None),
                "agent_name": getattr(item, "agent_name", None),
                "room": getattr(item, "room", None),
                "identity": getattr(item, "identity", None),
                "name": getattr(item, "name", None),
                "state": str(getattr(item, "state", "")),
                "kind": str(getattr(item, "kind", "")),
            }
        )
    return preview


async def _list_room_participants(lk: Any, lk_api_module: Any, room_name: str) -> list[Any]:
    participants = await lk.room.list_participants(
        lk_api_module.ListParticipantsRequest(room=room_name)
    )
    return list(getattr(participants, "participants", []) or [])


def _has_livekit_agent_participant(participants: list[Any]) -> bool:
    for participant in participants:
        identity = str(getattr(participant, "identity", "") or "")
        kind = str(getattr(participant, "kind", "") or "")
        if identity.startswith("agent-") or kind == "4":
            return True
    return False


def _has_named_dispatch(dispatches: list[Any], agent_name: str) -> bool:
    expected = str(agent_name or "").strip()
    if not expected:
        return False
    return any(str(getattr(dispatch, "agent_name", "") or "").strip() == expected for dispatch in dispatches or [])


@dataclass(frozen=True)
class LiveKitOutboundResult:
    participant_identity: str
    total_elapsed_seconds: float


class LiveKitOutboundStepError(Exception):
    def __init__(self, phase: str, original: Exception) -> None:
        super().__init__(str(original))
        self.phase = phase
        self.original = original


async def place_livekit_outbound_call(
    *,
    livekit_url: str,
    livekit_api_key: str,
    livekit_api_secret: str,
    sip_trunk_id: str,
    sip_call_to: str,
    sip_number: str,
    room_name: str,
    room_metadata: str,
    call_id: str,
    participant_identity: str,
    participant_name: str,
    ringing_timeout_seconds: int,
    log_label: str,
    agent_name: str = "inbound-agent",
    lk_api_module: Any = None,
    duration_cls: Any = None,
) -> LiveKitOutboundResult:
    if lk_api_module is None or duration_cls is None:
        from google.protobuf.duration_pb2 import Duration
        from livekit import api as lk_api

        lk_api_module = lk_api
        duration_cls = Duration

    livekit_started_at = time.perf_counter()
    lk = lk_api_module.LiveKitAPI(
        url=livekit_url,
        api_key=livekit_api_key,
        api_secret=livekit_api_secret,
    )

    try:
        try:
            room_started_at = time.perf_counter()
            await lk.room.create_room(
                lk_api_module.CreateRoomRequest(
                    name=room_name,
                    metadata=room_metadata,
                    empty_timeout=300,
                    max_participants=5,
                )
            )
            logger.info(
                "{} timing sid={} room={} step=create_room elapsed={:.3f}s total={:.3f}s",
                log_label,
                call_id,
                room_name,
                time.perf_counter() - room_started_at,
                time.perf_counter() - livekit_started_at,
            )
        except Exception as room_exc:
            logger.warning("LiveKit room pre-create warning for {} room {}: {}", log_label, room_name, room_exc)

        try:
            dispatch_started_at = time.perf_counter()
            await lk.agent_dispatch.create_dispatch(
                lk_api_module.CreateAgentDispatchRequest(
                    agent_name=agent_name,
                    room=room_name,
                    metadata=room_metadata,
                )
            )
            logger.info(
                "Pre-dispatched LiveKit agent for {} sid={} room={} elapsed={:.3f}s total={:.3f}s",
                log_label,
                call_id,
                room_name,
                time.perf_counter() - dispatch_started_at,
                time.perf_counter() - livekit_started_at,
            )
            try:
                dispatches = await lk.agent_dispatch.list_dispatch(room_name)
                logger.info(
                    "LiveKit dispatch verification for {} sid={} room={} agent_name={} dispatch_count={} dispatches={}",
                    log_label,
                    call_id,
                    room_name,
                    agent_name,
                    len(dispatches or []),
                    _preview_livekit_items(dispatches or []),
                )
            except Exception as verify_exc:
                logger.warning(
                    "LiveKit dispatch verification failed for {} sid={} room={} agent_name={}: {}",
                    log_label,
                    call_id,
                    room_name,
                    agent_name,
                    verify_exc,
                )
        except Exception as dispatch_exc:
            raise LiveKitOutboundStepError("dispatch", dispatch_exc) from dispatch_exc

        try:
            sip_started_at = time.perf_counter()
            sip_result = await lk.sip.create_sip_participant(
                lk_api_module.CreateSIPParticipantRequest(
                    sip_trunk_id=sip_trunk_id,
                    sip_call_to=sip_call_to,
                    sip_number=sip_number,
                    room_name=room_name,
                    participant_identity=participant_identity,
                    participant_name=participant_name,
                    ringing_timeout=duration_cls(seconds=ringing_timeout_seconds),
                    wait_until_answered=True,
                )
            )
            logger.info(
                "{} timing sid={} room={} step=create_sip_participant_answered elapsed={:.3f}s total={:.3f}s",
                log_label,
                call_id,
                room_name,
                time.perf_counter() - sip_started_at,
                time.perf_counter() - livekit_started_at,
            )
            try:
                participants = await _list_room_participants(lk, lk_api_module, room_name)
                logger.info(
                    "LiveKit participant verification for {} sid={} room={} participant_count={} participants={}",
                    log_label,
                    call_id,
                    room_name,
                    len(participants),
                    _preview_livekit_items(participants),
                )
                if not _has_livekit_agent_participant(participants):
                    dispatches = await lk.agent_dispatch.list_dispatch(room_name)
                    if _has_named_dispatch(list(dispatches or []), agent_name):
                        logger.warning(
                            "LiveKit agent participant not visible yet for {} sid={} room={} but named dispatch already exists; skipping recovery dispatch dispatches={}",
                            log_label,
                            call_id,
                            room_name,
                            _preview_livekit_items(dispatches or []),
                        )
                    else:
                        recovery_started_at = time.perf_counter()
                        await lk.agent_dispatch.create_dispatch(
                            lk_api_module.CreateAgentDispatchRequest(
                                agent_name=agent_name,
                                room=room_name,
                                metadata=room_metadata,
                            )
                        )
                        logger.warning(
                            "Recovered missing LiveKit agent dispatch for {} sid={} room={} elapsed={:.3f}s total={:.3f}s",
                            log_label,
                            call_id,
                            room_name,
                            time.perf_counter() - recovery_started_at,
                            time.perf_counter() - livekit_started_at,
                        )
            except Exception as verify_exc:
                logger.warning(
                    "LiveKit participant verification/recovery failed for {} sid={} room={}: {}",
                    log_label,
                    call_id,
                    room_name,
                    verify_exc,
                )
        except Exception as sip_exc:
            try:
                await lk.room.delete_room(lk_api_module.DeleteRoomRequest(room=room_name))
            except Exception as cleanup_exc:
                logger.warning("Failed to delete LiveKit room {} after {} SIP failure: {}", room_name, log_label, cleanup_exc)
            raise LiveKitOutboundStepError("sip", sip_exc) from sip_exc

        resolved_identity = getattr(sip_result, "participant_identity", participant_identity)
        return LiveKitOutboundResult(
            participant_identity=resolved_identity,
            total_elapsed_seconds=time.perf_counter() - livekit_started_at,
        )
    finally:
        await lk.aclose()
