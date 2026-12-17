import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import compat_store


def _agent() -> dict:
    return {
        "id": "test-agent",
        "category": "Finance",
        "userDbFile": "test-agent.json",
        "userSchema": {
            "fields": [
                {"key": "name", "type": "string"},
                {"key": "phone", "type": "string"},
                {"key": "company", "type": "string"},
                {"key": "amount", "type": "number"},
            ]
        },
    }


class CompatStoreUnitTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.patches = [
            patch.object(compat_store, "DATA_DIR", self.root / "data"),
            patch.object(compat_store, "CALLS_DIR", self.root / "data" / "calls"),
            patch.object(compat_store, "RECORDINGS_DIR", self.root / "data" / "recordings"),
            patch.object(compat_store, "ANALYSIS_DIR", self.root / "data" / "analysis"),
            patch.object(compat_store, "USERS_DIR", self.root / "data" / "users"),
            patch.object(compat_store, "CALL_STATUS_FILE", self.root / "data" / "_call_status.json"),
            patch.object(compat_store, "AGENT_OVERRIDES_FILE", self.root / "data" / "agents_api_overrides.json"),
            patch.object(compat_store, "LEGACY_CALLS_DIR", self.root / "legacy" / "calls"),
            patch.object(compat_store, "LEGACY_RECORDINGS_DIR", self.root / "legacy" / "recordings"),
            patch.object(compat_store, "LEGACY_ANALYSIS_DIR", self.root / "legacy" / "analysis"),
            patch.object(compat_store, "LEGACY_USERS_DIR", self.root / "legacy" / "users"),
            patch.object(compat_store, "LEGACY_CALL_STATUS_FILE", self.root / "legacy" / "_call_status.json"),
        ]
        for item in self.patches:
            item.start()
        compat_store.CALL_STATUS_MAP.clear()

    def tearDown(self):
        compat_store.CALL_STATUS_MAP.clear()
        for item in reversed(self.patches):
            item.stop()
        self.tempdir.cleanup()

    def test_language_helpers_accept_aliases_and_dynamic(self):
        self.assertEqual("hi-IN", compat_store.canonicalize_language_code("hi-in"))
        self.assertEqual("od-IN", compat_store.canonicalize_language_code("or-in"))
        self.assertEqual("dynamic", compat_store.canonicalize_language_code("dynamic"))
        self.assertTrue(compat_store.is_supported_language("dynamic"))
        self.assertFalse(compat_store.is_supported_language("xx-IN"))

    def test_json_read_write_handles_missing_invalid_and_atomic_write(self):
        path = self.root / "data" / "sample.json"

        self.assertEqual({"fallback": True}, compat_store._read_json_file(path, {"fallback": True}))

        path.parent.mkdir(parents=True)
        path.write_text("{broken", encoding="utf-8")
        self.assertEqual([], compat_store._read_json_file(path, []))

        compat_store._write_json_file(path, {"items": [1, 2]})
        self.assertEqual({"items": [1, 2]}, json.loads(path.read_text(encoding="utf-8")))

    def test_user_payload_validation_and_crud(self):
        agent = _agent()

        self.assertEqual(12, compat_store.parse_user_value("12", "number"))
        self.assertEqual(12.5, compat_store.parse_user_value("12.5", "number"))
        self.assertEqual(0, compat_store.parse_user_value("", "number"))
        self.assertEqual("", compat_store.parse_user_value(None, "string"))

        self.assertEqual(
            {"error": 'Field "id" cannot be modified'},
            compat_store.sanitize_user_payload(agent, {"id": "x"}, partial=False),
        )
        self.assertEqual(
            {"error": 'Field "bogus" is not part of this agent schema'},
            compat_store.sanitize_user_payload(agent, {"bogus": "x"}, partial=False),
        )
        self.assertEqual(
            {"error": "No fields provided for update"},
            compat_store.sanitize_user_payload(agent, {"agentId": "ignored"}, partial=True),
        )
        self.assertEqual(
            {"error": "Number fields must contain valid numeric values"},
            compat_store.sanitize_user_payload(agent, {"amount": "not a number"}, partial=False),
        )

        with patch("compat_store.generate_user_id", return_value="usr_test"):
            user = compat_store.create_user_from_payload(
                agent,
                {"name": "Avnish", "phone": "+911234567890", "company": "Feat", "amount": "10"},
            )

        self.assertEqual("usr_test", user["id"])
        self.assertEqual(10, user["amount"])
        self.assertEqual(user, compat_store.get_user(agent, "usr_test"))

        updated = compat_store.update_user(agent, "usr_test", {"amount": "11.5"})
        self.assertEqual(11.5, updated["amount"])

        removed = compat_store.delete_user(agent, "usr_test")
        self.assertEqual("usr_test", removed["id"])
        with self.assertRaises(KeyError):
            compat_store.delete_user(agent, "missing")

    def test_api_agent_loading_update_and_strip_helpers(self):
        prd_agent = {
            "id": "test-agent",
            "name": "Test Agent",
            "language": "",
            "preferredLanguage": "",
            "voiceId": "",
            "systemPrompt": "",
            "userDbFile": "hidden.json",
            "runtimePromptSource": "prompt_config",
            "promptConfig": {"identity": {"companyName": "Feat"}},
        }
        schema_agent = {
            "id": "test-agent",
            "language": "en-IN",
            "preferredLanguage": "hi-IN",
            "voiceId": "simran",
            "systemPrompt": "schema prompt",
        }

        with (
            patch("compat_store.load_prd_agents", return_value=[prd_agent]),
            patch("compat_store._load_agent_schema_map", return_value={"test-agent": schema_agent}),
            patch("compat_store._load_agent_overrides", return_value={"test-agent": {"name": "Override"}}),
        ):
            agents = compat_store.load_api_agents()

        self.assertEqual("Override", agents[0]["name"])
        self.assertEqual("en-IN", agents[0]["language"])
        self.assertEqual("hi-IN", agents[0]["preferredLanguage"])
        self.assertEqual("simran", agents[0]["voiceId"])
        self.assertEqual("schema prompt", agents[0]["systemPrompt"])
        self.assertNotIn("systemPrompt", compat_store.strip_api_agent_summary(agents[0]))
        self.assertNotIn("userDbFile", compat_store.strip_api_agent_detail(agents[0]))

        with (
            patch("compat_store.get_api_agent", return_value=None),
        ):
            with self.assertRaises(KeyError):
                compat_store.update_api_agent("missing", {"name": "x"})

        with patch("compat_store.get_api_agent", return_value={"id": "test-agent"}):
            with self.assertRaises(ValueError):
                compat_store.update_api_agent("test-agent", {"id": "new"})
            with self.assertRaises(ValueError):
                compat_store.update_api_agent("test-agent", {"unknown": "x"})
            with self.assertRaises(ValueError):
                compat_store.update_api_agent("test-agent", {})
            with self.assertRaises(TypeError):
                compat_store.update_api_agent("test-agent", {"name": 123})
            with self.assertRaises(RuntimeError):
                compat_store.update_api_agent("test-agent", {"language": "xx-IN"})

        calls = {"saved": None}

        def _save(overrides):
            calls["saved"] = overrides

        with (
            patch("compat_store.get_api_agent", side_effect=[{"id": "test-agent"}, {"id": "test-agent", "name": "Saved"}]),
            patch("compat_store._load_agent_overrides", return_value={}),
            patch("compat_store._save_agent_overrides", side_effect=_save),
        ):
            updated = compat_store.update_api_agent("test-agent", {"name": "Saved"})

        self.assertEqual("Saved", updated["name"])
        self.assertEqual("Saved", calls["saved"]["test-agent"]["name"])

    def test_create_user_from_details_updates_existing_by_phone(self):
        agent = _agent()

        with patch("compat_store.generate_user_id", return_value="usr_existing"):
            user_id = compat_store.create_user_from_details(agent, "Old Name", "+911234567890", "Old Co")

        self.assertEqual("usr_existing", user_id)
        same_id = compat_store.create_user_from_details(agent, "New Name", "+911234567890", "New Co")
        user = compat_store.get_user(agent, same_id)

        self.assertEqual("usr_existing", same_id)
        self.assertEqual("New Name", user["name"])
        self.assertEqual("New Co", user["company"])

    def test_call_customer_context_normalizes_phone_and_resume(self):
        context = compat_store.build_call_customer_context(
            agent=None,
            user={"id": "u1", "name": "Stored", "phoneNumber": "+911234567890", "resume": "resume text"},
            name="Explicit",
            phone_number="+919999999999",
            company="Feat",
        )

        self.assertEqual("Explicit", context["name"])
        self.assertEqual("+919999999999", context["phone_number"])
        self.assertEqual("+919999999999", context["phone"])
        self.assertEqual("Feat", context["company"])
        self.assertEqual("Resume uploaded", context["resume_received"])
        self.assertNotIn("resume", context)

    def test_status_and_artifact_helpers_persist_and_dedupe(self):
        compat_store.CALL_STATUS_MAP["CA1"] = {"status": "queued"}
        compat_store.persist_call_statuses()
        compat_store.CALL_STATUS_MAP.clear()
        compat_store.load_persisted_call_statuses()

        self.assertEqual("queued", compat_store.CALL_STATUS_MAP["CA1"]["status"])

        compat_store.write_call_log("CA1", {"callSid": "CA1", "startedAt": "2026-01-02"})
        compat_store.write_call_log("CA2", {"callSid": "CA2", "startedAt": "2026-01-03"})
        logs = compat_store.list_call_logs()
        self.assertEqual(["CA2", "CA1"], [item["callSid"] for item in logs])

        compat_store.write_saved_analysis("CA1", "general", {"summary": "ok"})
        self.assertEqual({"summary": "ok"}, compat_store.load_saved_analysis("CA1", "general"))
        self.assertIsNone(compat_store.read_call_log("missing"))
        self.assertEqual("debt_collection", compat_store.get_classification_id("Finance"))
        self.assertEqual("general", compat_store.get_classification_id("unknown"))

        compat_store.CALLS_DIR.mkdir(parents=True, exist_ok=True)
        bad = compat_store.CALLS_DIR / "bad.json"
        bad.write_text("{broken", encoding="utf-8")
        self.assertTrue(isinstance(compat_store.list_call_logs(), list))

    def test_legacy_paths_and_analysis_type_loading(self):
        agent = _agent()
        compat_store.LEGACY_USERS_DIR.mkdir(parents=True, exist_ok=True)
        legacy_file = compat_store.LEGACY_USERS_DIR / "test-agent.json"
        legacy_file.write_text(json.dumps({"users": [{"id": "legacy"}]}), encoding="utf-8")

        self.assertEqual("legacy", compat_store.read_users_data(agent)["users"][0]["id"])

        compat_store.LEGACY_CALLS_DIR.mkdir(parents=True, exist_ok=True)
        (compat_store.LEGACY_CALLS_DIR / "CA1.json").write_text(json.dumps({"callSid": "CA1"}), encoding="utf-8")
        self.assertEqual("CA1", compat_store.read_call_log("CA1")["callSid"])

        compat_store.LEGACY_ANALYSIS_DIR.mkdir(parents=True, exist_ok=True)
        (compat_store.LEGACY_ANALYSIS_DIR / "CA1_general.json").write_text(json.dumps({"summary": "legacy"}), encoding="utf-8")
        self.assertEqual("legacy", compat_store.load_saved_analysis("CA1", "general")["summary"])

        analysis_file = compat_store.DATA_DIR / "analysis_types.json"
        analysis_file.parent.mkdir(parents=True, exist_ok=True)
        analysis_file.write_text(json.dumps([{"id": "general"}]), encoding="utf-8")
        self.assertEqual("general", compat_store.load_analysis_types()[0]["id"])

    def test_fire_callback_posts_json_with_headers_and_swallows_errors(self):
        captured = {}

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def _fake_urlopen(request, timeout=0):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode("utf-8"))
            captured["headers"] = dict(request.header_items())
            captured["timeout"] = timeout
            return _Response()

        with patch("compat_store.urllib.request.urlopen", side_effect=_fake_urlopen):
            asyncio.run(
                compat_store.fire_callback(
                    "https://callback.example/test",
                    {"ok": True},
                    headers={"Authorization": "Bearer test", "skip": None},
                )
            )

        self.assertEqual("https://callback.example/test", captured["url"])
        self.assertEqual({"ok": True}, captured["body"])
        self.assertEqual("Bearer test", captured["headers"]["Authorization"])
        self.assertEqual(15, captured["timeout"])

        with patch("compat_store.urllib.request.urlopen", side_effect=compat_store.urllib.error.URLError("down")):
            asyncio.run(compat_store.fire_callback("https://callback.example/test", {}))
