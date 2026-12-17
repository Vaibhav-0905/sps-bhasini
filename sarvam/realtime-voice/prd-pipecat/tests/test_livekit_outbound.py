import asyncio
import sys
import types
import unittest
from unittest.mock import patch

from livekit_outbound import LiveKitOutboundStepError, place_livekit_outbound_call


class _Request:
    def __init__(self, **kwargs) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


class _Duration:
    def __init__(self, *, seconds: int) -> None:
        self.seconds = seconds


class _Room:
    def __init__(self, api: "_FakeLiveKitAPI") -> None:
        self._api = api

    async def create_room(self, request) -> None:
        if self._api.room_error:
            raise self._api.room_error
        self._api.created_room = request

    async def delete_room(self, request) -> None:
        if self._api.delete_room_error:
            raise self._api.delete_room_error
        self._api.deleted_room = request

    async def list_participants(self, request):
        self._api.list_participants_request = request
        return type("Participants", (), {"participants": self._api.participants})()


class _Dispatch:
    def __init__(self, api: "_FakeLiveKitAPI") -> None:
        self._api = api

    async def create_dispatch(self, request) -> None:
        if self._api.dispatch_error:
            raise self._api.dispatch_error
        self._api.created_dispatch = request
        self._api.created_dispatches.append(request)

    async def list_dispatch(self, room_name):
        self._api.list_dispatch_room = room_name
        return self._api.dispatches


class _Sip:
    def __init__(self, api: "_FakeLiveKitAPI") -> None:
        self._api = api

    async def create_sip_participant(self, request):
        if self._api.sip_error:
            raise self._api.sip_error
        self._api.created_sip_participant = request
        return type("SipResult", (), {"participant_identity": "sip-participant"})()


class _FakeLiveKitAPI:
    latest: "_FakeLiveKitAPI | None" = None
    room_error: Exception | None = None
    dispatch_error: Exception | None = None
    sip_error: Exception | None = None
    delete_room_error: Exception | None = None
    dispatches = []
    participants = [
        type("Participant", (), {"identity": "agent-AJ_test", "kind": "4"})(),
        type("Participant", (), {"identity": "caller-abcd", "kind": "3"})(),
    ]

    def __init__(self, *, url: str, api_key: str, api_secret: str) -> None:
        self.url = url
        self.api_key = api_key
        self.api_secret = api_secret
        self.created_room = None
        self.created_dispatch = None
        self.created_dispatches = []
        self.created_sip_participant = None
        self.deleted_room = None
        self.list_dispatch_room = None
        self.list_participants_request = None
        self.dispatches = list(type(self).dispatches)
        self.participants = list(type(self).participants)
        self.closed = False
        self.room_error = type(self).room_error
        self.dispatch_error = type(self).dispatch_error
        self.sip_error = type(self).sip_error
        self.delete_room_error = type(self).delete_room_error
        self.room = _Room(self)
        self.agent_dispatch = _Dispatch(self)
        self.sip = _Sip(self)
        type(self).latest = self

    async def aclose(self) -> None:
        self.closed = True


class _FakeLiveKitModule:
    LiveKitAPI = _FakeLiveKitAPI
    CreateRoomRequest = _Request
    CreateAgentDispatchRequest = _Request
    CreateSIPParticipantRequest = _Request
    DeleteRoomRequest = _Request
    ListParticipantsRequest = _Request


class LiveKitOutboundTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakeLiveKitAPI.latest = None
        _FakeLiveKitAPI.room_error = None
        _FakeLiveKitAPI.dispatch_error = None
        _FakeLiveKitAPI.sip_error = None
        _FakeLiveKitAPI.delete_room_error = None
        _FakeLiveKitAPI.dispatches = []
        _FakeLiveKitAPI.participants = [
            type("Participant", (), {"identity": "agent-AJ_test", "kind": "4"})(),
            type("Participant", (), {"identity": "caller-abcd", "kind": "3"})(),
        ]

    def test_places_livekit_outbound_call(self):
        result = asyncio.run(
            place_livekit_outbound_call(
                livekit_url="wss://example.livekit.cloud",
                livekit_api_key="key",
                livekit_api_secret="secret",
                sip_trunk_id="trunk",
                sip_call_to="+911234567890",
                sip_number="+912212345678",
                room_name="outbound-abcd",
                room_metadata='{"agentId":"agent"}',
                call_id="call-1",
                participant_identity="caller-abcd",
                participant_name="Avnish Singh",
                ringing_timeout_seconds=45,
                log_label="test outbound",
                lk_api_module=_FakeLiveKitModule,
                duration_cls=_Duration,
            )
        )

        api = _FakeLiveKitAPI.latest
        self.assertIsNotNone(api)
        self.assertEqual("sip-participant", result.participant_identity)
        self.assertTrue(result.total_elapsed_seconds >= 0)
        self.assertEqual("outbound-abcd", api.created_room.name)
        self.assertEqual("outbound-abcd", api.created_dispatch.room)
        self.assertEqual(1, len(api.created_dispatches))
        self.assertEqual("outbound-abcd", api.list_dispatch_room)
        self.assertEqual("outbound-abcd", api.list_participants_request.room)
        self.assertEqual("trunk", api.created_sip_participant.sip_trunk_id)
        self.assertEqual("+911234567890", api.created_sip_participant.sip_call_to)
        self.assertEqual(45, api.created_sip_participant.ringing_timeout.seconds)
        self.assertIsNone(api.deleted_room)
        self.assertTrue(api.closed)

    def test_recovers_dispatch_when_no_agent_participant_after_answer(self):
        _FakeLiveKitAPI.participants = []

        result = asyncio.run(
            place_livekit_outbound_call(
                livekit_url="wss://example.livekit.cloud",
                livekit_api_key="key",
                livekit_api_secret="secret",
                sip_trunk_id="trunk",
                sip_call_to="+911234567890",
                sip_number="+912212345678",
                room_name="outbound-abcd",
                room_metadata='{"agentId":"agent","participantIdentity":"caller-abcd"}',
                call_id="call-1",
                participant_identity="caller-abcd",
                participant_name="Avnish Singh",
                ringing_timeout_seconds=45,
                log_label="test outbound",
                lk_api_module=_FakeLiveKitModule,
                duration_cls=_Duration,
            )
        )

        api = _FakeLiveKitAPI.latest
        self.assertEqual("sip-participant", result.participant_identity)
        self.assertEqual(2, len(api.created_dispatches))
        self.assertEqual("inbound-agent", api.created_dispatches[-1].agent_name)
        self.assertTrue(api.closed)

    def test_does_not_recover_when_named_dispatch_already_exists(self):
        _FakeLiveKitAPI.participants = [
            type("Participant", (), {"identity": "caller-abcd", "kind": "3"})(),
        ]
        _FakeLiveKitAPI.dispatches = [
            type("Dispatch", (), {"agent_name": "inbound-agent", "room": "outbound-abcd"})(),
        ]

        result = asyncio.run(
            place_livekit_outbound_call(
                livekit_url="wss://example.livekit.cloud",
                livekit_api_key="key",
                livekit_api_secret="secret",
                sip_trunk_id="trunk",
                sip_call_to="+911234567890",
                sip_number="+912212345678",
                room_name="outbound-abcd",
                room_metadata='{"agentId":"agent","participantIdentity":"caller-abcd"}',
                call_id="call-1",
                participant_identity="caller-abcd",
                participant_name="Avnish Singh",
                ringing_timeout_seconds=45,
                log_label="test outbound",
                lk_api_module=_FakeLiveKitModule,
                duration_cls=_Duration,
            )
        )

        api = _FakeLiveKitAPI.latest
        self.assertEqual("sip-participant", result.participant_identity)
        self.assertEqual(1, len(api.created_dispatches))
        self.assertTrue(api.closed)

    def test_uses_default_livekit_imports_when_not_injected(self):
        livekit_module = types.ModuleType("livekit")
        livekit_api_module = types.ModuleType("livekit.api")
        livekit_api_module.LiveKitAPI = _FakeLiveKitAPI
        livekit_api_module.CreateRoomRequest = _Request
        livekit_api_module.CreateAgentDispatchRequest = _Request
        livekit_api_module.CreateSIPParticipantRequest = _Request
        livekit_api_module.DeleteRoomRequest = _Request
        livekit_module.api = livekit_api_module

        duration_module = types.ModuleType("google.protobuf.duration_pb2")
        duration_module.Duration = _Duration

        with patch.dict(
            sys.modules,
            {
                "livekit": livekit_module,
                "livekit.api": livekit_api_module,
                "google.protobuf.duration_pb2": duration_module,
            },
        ):
            result = asyncio.run(
                place_livekit_outbound_call(
                    livekit_url="wss://example.livekit.cloud",
                    livekit_api_key="key",
                    livekit_api_secret="secret",
                    sip_trunk_id="trunk",
                    sip_call_to="+911234567890",
                    sip_number="+912212345678",
                    room_name="outbound-abcd",
                    room_metadata="{}",
                    call_id="call-1",
                    participant_identity="caller-abcd",
                    participant_name="Avnish Singh",
                    ringing_timeout_seconds=45,
                    log_label="test outbound",
                )
            )

        api = _FakeLiveKitAPI.latest
        self.assertEqual("sip-participant", result.participant_identity)
        self.assertEqual(45, api.created_sip_participant.ringing_timeout.seconds)
        self.assertTrue(api.closed)

    def test_room_precreate_failure_is_non_terminal(self):
        _FakeLiveKitAPI.room_error = RuntimeError("room already exists")

        result = asyncio.run(
            place_livekit_outbound_call(
                livekit_url="wss://example.livekit.cloud",
                livekit_api_key="key",
                livekit_api_secret="secret",
                sip_trunk_id="trunk",
                sip_call_to="+911234567890",
                sip_number="+912212345678",
                room_name="outbound-abcd",
                room_metadata="{}",
                call_id="call-1",
                participant_identity="caller-abcd",
                participant_name="Avnish Singh",
                ringing_timeout_seconds=45,
                log_label="test outbound",
                lk_api_module=_FakeLiveKitModule,
                duration_cls=_Duration,
            )
        )

        api = _FakeLiveKitAPI.latest
        self.assertEqual("sip-participant", result.participant_identity)
        self.assertIsNone(api.created_room)
        self.assertEqual("outbound-abcd", api.created_dispatch.room)
        self.assertEqual("+911234567890", api.created_sip_participant.sip_call_to)
        self.assertTrue(api.closed)

    def test_dispatch_failure_closes_without_deleting_room(self):
        _FakeLiveKitAPI.dispatch_error = RuntimeError("dispatch failed")

        with self.assertRaises(LiveKitOutboundStepError) as raised:
            asyncio.run(
                place_livekit_outbound_call(
                    livekit_url="wss://example.livekit.cloud",
                    livekit_api_key="key",
                    livekit_api_secret="secret",
                    sip_trunk_id="trunk",
                    sip_call_to="+911234567890",
                    sip_number="+912212345678",
                    room_name="outbound-abcd",
                    room_metadata="{}",
                    call_id="call-1",
                    participant_identity="caller-abcd",
                    participant_name="Avnish Singh",
                    ringing_timeout_seconds=45,
                    log_label="test outbound",
                    lk_api_module=_FakeLiveKitModule,
                    duration_cls=_Duration,
                )
            )

        api = _FakeLiveKitAPI.latest
        self.assertEqual("dispatch", raised.exception.phase)
        self.assertIsNone(api.deleted_room)
        self.assertTrue(api.closed)

    def test_sip_failure_deletes_room_before_closing(self):
        _FakeLiveKitAPI.sip_error = RuntimeError("sip failed")

        with self.assertRaises(LiveKitOutboundStepError) as raised:
            asyncio.run(
                place_livekit_outbound_call(
                    livekit_url="wss://example.livekit.cloud",
                    livekit_api_key="key",
                    livekit_api_secret="secret",
                    sip_trunk_id="trunk",
                    sip_call_to="+911234567890",
                    sip_number="+912212345678",
                    room_name="outbound-abcd",
                    room_metadata="{}",
                    call_id="call-1",
                    participant_identity="caller-abcd",
                    participant_name="Avnish Singh",
                    ringing_timeout_seconds=45,
                    log_label="test outbound",
                    lk_api_module=_FakeLiveKitModule,
                    duration_cls=_Duration,
                )
            )

        api = _FakeLiveKitAPI.latest
        self.assertEqual("sip", raised.exception.phase)
        self.assertEqual("outbound-abcd", api.deleted_room.room)
        self.assertTrue(api.closed)

    def test_sip_failure_still_raises_when_room_cleanup_fails(self):
        _FakeLiveKitAPI.sip_error = RuntimeError("sip failed")
        _FakeLiveKitAPI.delete_room_error = RuntimeError("delete failed")

        with self.assertRaises(LiveKitOutboundStepError) as raised:
            asyncio.run(
                place_livekit_outbound_call(
                    livekit_url="wss://example.livekit.cloud",
                    livekit_api_key="key",
                    livekit_api_secret="secret",
                    sip_trunk_id="trunk",
                    sip_call_to="+911234567890",
                    sip_number="+912212345678",
                    room_name="outbound-abcd",
                    room_metadata="{}",
                    call_id="call-1",
                    participant_identity="caller-abcd",
                    participant_name="Avnish Singh",
                    ringing_timeout_seconds=45,
                    log_label="test outbound",
                    lk_api_module=_FakeLiveKitModule,
                    duration_cls=_Duration,
                )
            )

        api = _FakeLiveKitAPI.latest
        self.assertEqual("sip", raised.exception.phase)
        self.assertTrue(api.closed)


if __name__ == "__main__":
    unittest.main()
