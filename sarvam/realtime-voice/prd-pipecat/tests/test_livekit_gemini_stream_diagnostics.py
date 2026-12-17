import asyncio
import types
import unittest
from unittest.mock import patch

import livekit_agent


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)


class _ErrorStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise RuntimeError("Executor shutdown has been called")


def _chunk(text: str):
    part = types.SimpleNamespace(text=text)
    content = types.SimpleNamespace(parts=[part])
    candidate = types.SimpleNamespace(
        content=content,
        finish_reason="STOP",
        safety_ratings=[],
    )
    usage = types.SimpleNamespace(
        prompt_token_count=10,
        candidates_token_count=2,
        total_token_count=12,
    )
    return types.SimpleNamespace(
        candidates=[candidate],
        usage_metadata=usage,
        prompt_feedback=None,
        model_version="gemini-test",
        response_id="response-1",
    )


def _empty_chunk():
    return types.SimpleNamespace(
        candidates=[types.SimpleNamespace(content=types.SimpleNamespace(parts=[]), finish_reason="STOP", safety_ratings=[])],
        usage_metadata=None,
        prompt_feedback=None,
        model_version="gemini-test",
        response_id="response-empty",
    )


def _service():
    service = object.__new__(livekit_agent._SharedClientGoogleLLMService)
    service._api_key = "test-key"
    service._client = "old-client"
    service._settings = types.SimpleNamespace(model="gemini-test-model")
    service.set_diagnostic_context(call_sid="CA-test", room_name="outbound-test")
    return service


class GeminiStreamDiagnosticsTests(unittest.TestCase):
    def tearDown(self) -> None:
        livekit_agent._reset_google_client()

    def test_zero_chunk_stream_retries_with_fresh_client(self):
        calls = []

        async def fake_parent_stream(self, params):
            calls.append(dict(params))
            if len(calls) == 1:
                return _FakeStream([])
            return _FakeStream([_chunk("hello")])

        service = _service()
        with (
            patch.object(livekit_agent.GoogleLLMService, "_stream_content", fake_parent_stream),
            patch.object(livekit_agent, "_get_google_client", return_value="fresh-client") as get_client,
        ):
            async def collect():
                stream = await service._stream_content({"messages": ["hi"]})
                return [chunk async for chunk in stream]

            chunks = asyncio.run(collect())

        self.assertEqual(2, len(calls))
        self.assertEqual(1, len(chunks))
        self.assertEqual("fresh-client", service._client)
        self.assertEqual(2, get_client.call_count)

    def test_iteration_error_before_first_chunk_retries_with_fresh_client(self):
        calls = []

        async def fake_parent_stream(self, params):
            calls.append(dict(params))
            if len(calls) == 1:
                return _ErrorStream()
            return _FakeStream([_chunk("hello")])

        service = _service()
        with (
            patch.object(livekit_agent.GoogleLLMService, "_stream_content", fake_parent_stream),
            patch.object(livekit_agent, "_get_google_client", return_value="fresh-client") as get_client,
        ):
            async def collect():
                stream = await service._stream_content({"messages": ["hi"]})
                return [chunk async for chunk in stream]

            chunks = asyncio.run(collect())

        self.assertEqual(2, len(calls))
        self.assertEqual(1, len(chunks))
        self.assertEqual("fresh-client", service._client)
        self.assertEqual(2, get_client.call_count)

    def test_retry_zero_chunk_stream_completes_without_hiding_failure(self):
        calls = []

        async def fake_parent_stream(self, params):
            calls.append(dict(params))
            return _FakeStream([])

        service = _service()
        with (
            patch.object(livekit_agent.GoogleLLMService, "_stream_content", fake_parent_stream),
            patch.object(livekit_agent, "_get_google_client", return_value="fresh-client"),
        ):
            async def collect():
                stream = await service._stream_content({"messages": ["hi"]})
                return [chunk async for chunk in stream]

            chunks = asyncio.run(collect())

        self.assertEqual(2, len(calls))
        self.assertEqual([], chunks)

    def test_empty_text_stream_retries_with_fresh_client(self):
        calls = []

        async def fake_parent_stream(self, params):
            calls.append(dict(params))
            if len(calls) == 1:
                return _FakeStream([_empty_chunk()])
            return _FakeStream([_chunk("hello")])

        service = _service()
        with (
            patch.object(livekit_agent.GoogleLLMService, "_stream_content", fake_parent_stream),
            patch.object(livekit_agent, "_get_google_client", return_value="fresh-client") as get_client,
        ):
            async def collect():
                stream = await service._stream_content({"messages": ["hi"]})
                return [chunk async for chunk in stream]

            chunks = asyncio.run(collect())

        self.assertEqual(2, len(calls))
        self.assertEqual(2, len(chunks))
        self.assertEqual("fresh-client", service._client)
        self.assertEqual(2, get_client.call_count)

    def test_google_client_ttl_refresh_closes_old_client(self):
        class FakeClient:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        old_client = FakeClient()
        new_client = FakeClient()
        livekit_agent._SHARED_GOOGLE_CLIENT = old_client
        livekit_agent._SHARED_GOOGLE_CLIENT_API_KEY = "test-key"
        livekit_agent._SHARED_GOOGLE_CLIENT_CREATED_AT = 100.0
        livekit_agent._SHARED_GOOGLE_CLIENT_LOOP_ID = None

        with (
            patch.dict("os.environ", {"PRD_GEMINI_CLIENT_MAX_AGE_SECONDS": "1"}),
            patch.object(livekit_agent.time, "monotonic", return_value=102.0),
            patch("google.genai.Client", return_value=new_client),
        ):
            client = livekit_agent._get_google_client("test-key", source="test")

        self.assertIs(new_client, client)
        self.assertTrue(old_client.closed)

    def test_google_client_loop_mismatch_refreshes_before_use(self):
        class FakeClient:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        old_client = FakeClient()
        new_client = FakeClient()
        livekit_agent._SHARED_GOOGLE_CLIENT = old_client
        livekit_agent._SHARED_GOOGLE_CLIENT_API_KEY = "test-key"
        livekit_agent._SHARED_GOOGLE_CLIENT_CREATED_AT = 100.0
        livekit_agent._SHARED_GOOGLE_CLIENT_LOOP_ID = 111

        with (
            patch.dict("os.environ", {"PRD_GEMINI_CLIENT_MAX_AGE_SECONDS": "0"}),
            patch.object(livekit_agent.time, "monotonic", return_value=101.0),
            patch("google.genai.Client", return_value=new_client),
        ):
            client = livekit_agent._get_google_client("test-key", loop_id=222, source="test")

        self.assertIs(new_client, client)
        self.assertTrue(old_client.closed)
        self.assertEqual(222, livekit_agent._SHARED_GOOGLE_CLIENT_LOOP_ID)


if __name__ == "__main__":
    unittest.main()
