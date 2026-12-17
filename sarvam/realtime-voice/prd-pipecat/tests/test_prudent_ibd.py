import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import main
from prudent_streaming import PrudentStreamingFrameSerializer


class PrudentIbdUnitTests(unittest.TestCase):
    def setUp(self):
        main.CALL_STATUS_MAP.clear()

    def test_settings_has_ibd_fields(self):
        settings = main.get_settings()
        self.assertTrue(hasattr(settings, "prudent_ibd_dni"))
        self.assertTrue(hasattr(settings, "prudent_ibd_agent_id"))
        self.assertTrue(hasattr(settings, "prudent_ibd_language"))
        self.assertTrue(hasattr(settings, "prudent_ibd_company"))
        self.assertTrue(hasattr(settings, "prudent_ibd_opening_line"))

    def test_prudent_streaming_serializer_dtmf_and_mark(self):
        serializer = PrudentStreamingFrameSerializer(
            room_id="AP_TEST_ROOM_1",
            call_id="CALL_TEST_1",
        )
        import asyncio

        # Test DTMF deserialization
        dtmf_json = json.dumps({
            "event": "dtmf",
            "sequence_number": 2,
            "room_id": "AP_TEST_ROOM_1",
            "dtmf": {"duration": "100", "digit": "5"},
        })
        frame = asyncio.run(serializer.deserialize(dtmf_json))
        self.assertIsNone(frame)

        # Test Mark deserialization
        mark_json = json.dumps({
            "event": "mark",
            "sequence_number": 3,
            "room_id": "AP_TEST_ROOM_1",
            "mark": {"name": "greeting_done"},
        })
        frame = asyncio.run(serializer.deserialize(mark_json))
        self.assertIsNone(frame)

    def test_pingback_handler_ibd(self):
        import asyncio
        from starlette.requests import Request

        # Create mock starlette request for IBD pingback
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/ibd/pingback",
            "headers": [(b"content-type", b"application/json")],
            "query_string": b"",
        }

        async def receive():
            return {
                "type": "http.request",
                "body": json.dumps({
                    "SERVICE_TYPE": "IBD",
                    "CALL_ID": "IBD_CALL_999",
                    "DNI": "8657997158",
                    "A_PARTY_NO": "9876543210",
                    "EVENT_TYPE": "Call connected",
                }).encode("utf-8"),
            }

        req = Request(scope, receive)
        resp = asyncio.run(main.handle_prudent_pingback(req, flow_hint="ibd"))
        data = json.loads(resp.body.decode("utf-8"))
        self.assertEqual(data.get("status"), "success")
        self.assertEqual(data.get("call_id"), "IBD_CALL_999")

        # Verify entry in CALL_STATUS_MAP
        tracked = main.CALL_STATUS_MAP.get("IBD_CALL_999")
        self.assertIsNotNone(tracked)
        self.assertEqual(tracked.get("mode"), "ibd")
        self.assertEqual(tracked.get("direction"), "inbound")
        self.assertEqual(tracked.get("phoneNumber"), "9876543210")
        self.assertEqual(tracked.get("dni"), "8657997158")

    def test_settings_has_forwarding_agent_number(self):
        settings = main.get_settings()
        self.assertTrue(len(settings.prudent_forwarding_agent_number) >= 10)
        main.get_settings.cache_clear()
        try:
            with patch.dict(os.environ, {"PRUDENT_FORWARDING_AGENT_NUMBER": "7977937805"}):
                loaded = main.get_settings()
                self.assertEqual(loaded.prudent_forwarding_agent_number, "7977937805")
        finally:
            main.get_settings.cache_clear()

    def test_prudent_streaming_serializer_exit_parameters(self):
        import asyncio
        serializer = PrudentStreamingFrameSerializer(room_id="ROOM_ABC", call_id="CALL_DEF")
        serializer.set_exit_parameters({"agent_no": "7977937805"})
        self.assertEqual(serializer._exit_parameters, {"agent_no": "7977937805"})

    def test_vi_transfer_decision_endpoint_transferred(self):
        import asyncio
        from starlette.requests import Request

        main.CALL_STATUS_MAP["TRANSFER_CALL_1"] = {
            "status": "transferred",
            "transferNumber": "7977937805",
            "endReason": "transferred_to_agent",
        }

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/vi/transfer-decision",
            "headers": [(b"content-type", b"application/json")],
            "query_string": b"",
        }
        async def receive():
            return {
                "type": "http.request",
                "body": json.dumps({"Callid": "TRANSFER_CALL_1", "dni": "8657997158", "cli": "9876543210"}).encode("utf-8"),
            }

        req = Request(scope, receive)
        resp = asyncio.run(main.api_vi_transfer_decision(req))
        data = json.loads(resp.body.decode("utf-8"))
        self.assertEqual(data.get("callstatus"), "1")
        self.assertEqual(data.get("rm_number"), "7977937805")

    def test_vi_transfer_decision_endpoint_completed(self):
        import asyncio
        from starlette.requests import Request

        main.CALL_STATUS_MAP["COMPLETED_CALL_1"] = {
            "status": "completed",
            "endReason": "issue_resolved",
        }

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/vi/transfer-decision",
            "headers": [(b"content-type", b"application/json")],
            "query_string": b"",
        }
        async def receive():
            return {
                "type": "http.request",
                "body": json.dumps({"Callid": "COMPLETED_CALL_1", "dni": "8657997158", "cli": "9876543210"}).encode("utf-8"),
            }

        req = Request(scope, receive)
        resp = asyncio.run(main.api_vi_transfer_decision(req))
        data = json.loads(resp.body.decode("utf-8"))
        self.assertEqual(data.get("callstatus"), "0")


if __name__ == "__main__":
    unittest.main()
