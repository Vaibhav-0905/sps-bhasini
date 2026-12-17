from __future__ import annotations

import asyncio
import json
import random
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from agent_catalog import build_agent_prompt_preview, build_customer_context, load_prd_agents, uses_prompt_config_runtime
from agent_profiles import SAARAS_LISTEN_LANGUAGE_CODES
from loguru import logger

APP_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = APP_DIR.parent
DATA_DIR = APP_DIR / "data"
LEGACY_BACKEND_DATA_DIR = RUNTIME_DIR / "backend" / "data"
LEGACY_CALLS_DIR = LEGACY_BACKEND_DATA_DIR / "calls"
LEGACY_RECORDINGS_DIR = LEGACY_BACKEND_DATA_DIR / "recordings"
LEGACY_ANALYSIS_DIR = LEGACY_BACKEND_DATA_DIR / "analysis"
LEGACY_USERS_DIR = LEGACY_BACKEND_DATA_DIR / "users"
LEGACY_CALL_STATUS_FILE = LEGACY_BACKEND_DATA_DIR / "_call_status.json"
CALLS_DIR = DATA_DIR / "calls"
RECORDINGS_DIR = DATA_DIR / "recordings"
ANALYSIS_DIR = DATA_DIR / "analysis"
USERS_DIR = DATA_DIR / "users"
CALL_STATUS_FILE = DATA_DIR / "_call_status.json"
AGENT_OVERRIDES_FILE = DATA_DIR / "agents_api_overrides.json"

DEFAULT_LANGUAGE = "en-IN"
DYNAMIC_LANGUAGE = "dynamic"

LANGUAGE_CODE_ALIASES = {
    "dynamic": DYNAMIC_LANGUAGE,
    "as-in": "as-IN",
    "bn-in": "bn-IN",
    "brx-in": "brx-IN",
    "doi-in": "doi-IN",
    "en-in": "en-IN",
    "gu-in": "gu-IN",
    "hi-in": "hi-IN",
    "kn-in": "kn-IN",
    "kok-in": "kok-IN",
    "ks-in": "ks-IN",
    "mai-in": "mai-IN",
    "ml-in": "ml-IN",
    "mni-in": "mni-IN",
    "mr-in": "mr-IN",
    "ne-in": "ne-IN",
    "od-in": "od-IN",
    "or-in": "od-IN",
    "pa-in": "pa-IN",
    "pa-guru-in": "pa-IN",
    "sa-in": "sa-IN",
    "sat-in": "sat-IN",
    "sd-in": "sd-IN",
    "ta-in": "ta-IN",
    "te-in": "te-IN",
    "ur-in": "ur-IN",
}

SUPPORTED_LANGUAGE_CODES = tuple(dict.fromkeys(SAARAS_LISTEN_LANGUAGE_CODES))
ACCEPTED_LANGUAGE_CODES = tuple(dict.fromkeys((*SUPPORTED_LANGUAGE_CODES, DYNAMIC_LANGUAGE)))
SUPPORTED_LANGUAGE_SET = set(SUPPORTED_LANGUAGE_CODES)
PRD_AGENT_IDS = frozenset(agent.get("id") for agent in load_prd_agents())

CALL_STATUS_MAP: dict[str, dict[str, Any]] = {}
TERMINAL_STATUSES = {"completed", "failed", "canceled", "busy", "no-answer", "transferred"}

CATEGORY_TO_TYPE = {
    "sales": "sales",
    "finance": "debt_collection",
    "retail": "ecommerce",
    "it": "general",
    "healthcare": "healthcare",
    "real estate": "real_estate",
    "insurance": "insurance",
    "hospitality": "general",
    "education": "education",
    "banking": "banking",
    "recruitment": "general",
    "hr": "general",
}

AGENT_EDITABLE_FIELDS = {
    "name",
    "description",
    "personaSummary",
    "category",
    "language",
    "voiceId",
    "systemPrompt",
    "accentColor",
}
AGENT_FORBIDDEN_FIELDS = {"id", "userDbFile", "userSchema"}

NAME_KEYS = {
    "name",
    "customerName",
    "borrowerName",
    "patientName",
    "guestName",
    "studentName",
    "employeeName",
    "prospectName",
    "policyholderName",
}
PHONE_KEYS = {"phone", "phoneNumber", "mobile"}
COMPANY_KEYS = {"company", "companyName", "organization"}
IGNORED_USER_PAYLOAD_KEYS = {"agent_id", "agentId", "language"}
LEGACY_OPTIONAL_USER_PAYLOAD_KEYS = {
    "productInterest",
    "product_interest",
    "leadScore",
    "lead_score",
}
_JSON_IO_LOCK = threading.RLock()


def ensure_runtime_dirs() -> None:
    for directory in (
        CALLS_DIR,
        RECORDINGS_DIR,
        ANALYSIS_DIR,
        USERS_DIR,
        AGENT_OVERRIDES_FILE.parent,
        CALL_STATUS_FILE.parent,
    ):
        directory.mkdir(parents=True, exist_ok=True)


def _resolve_existing_read_path(primary: Path, *fallbacks: Path) -> Path:
    for path in (primary, *fallbacks):
        if path.exists():
            return path
    return primary


def _agent_schema_file() -> Path:
    return _resolve_existing_read_path(
        DATA_DIR / "agents.json",
        DATA_DIR / "agents_prd.json",
        LEGACY_BACKEND_DATA_DIR / "agents.json",
    )


def _analysis_types_file() -> Path:
    return _resolve_existing_read_path(
        DATA_DIR / "analysis_types.json",
        LEGACY_BACKEND_DATA_DIR / "analysis_types.json",
    )


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonicalize_language_code(language: Any, fallback: Optional[str] = None) -> Optional[str]:
    raw = str(language or "").strip()
    if not raw:
        return fallback
    return LANGUAGE_CODE_ALIASES.get(raw.lower(), raw) or fallback


def is_supported_language(language: Any) -> bool:
    normalized = canonicalize_language_code(language, DEFAULT_LANGUAGE)
    return normalized == DYNAMIC_LANGUAGE or normalized in SUPPORTED_LANGUAGE_SET


def _read_json_file(path: Path, fallback: Any) -> Any:
    if not path.exists():
        return fallback
    try:
        with _JSON_IO_LOCK:
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to read JSON file {} - using fallback: {}", path, exc)
        return fallback


def _write_json_file(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, indent=2, ensure_ascii=False)
    with _JSON_IO_LOCK:
        temp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f"{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temp_file:
                temp_file.write(encoded)
                temp_file.flush()
                temp_path = Path(temp_file.name)
            temp_path.replace(path)
        finally:
            if temp_path and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass


def load_persisted_call_statuses() -> None:
    ensure_runtime_dirs()
    data: dict[str, Any] = {}
    legacy_data = _read_json_file(LEGACY_CALL_STATUS_FILE, {})
    primary_data = _read_json_file(CALL_STATUS_FILE, {})
    CALL_STATUS_MAP.clear()
    if isinstance(legacy_data, dict):
        data.update({str(key): value for key, value in legacy_data.items() if isinstance(value, dict)})
    if isinstance(primary_data, dict):
        data.update({str(key): value for key, value in primary_data.items() if isinstance(value, dict)})
    for key, value in data.items():
        if isinstance(value, dict):
            CALL_STATUS_MAP[str(key)] = value


def persist_call_statuses() -> None:
    ensure_runtime_dirs()
    _write_json_file(CALL_STATUS_FILE, dict(CALL_STATUS_MAP))
    logger.debug("Persisted {} call status entries to {}", len(CALL_STATUS_MAP), CALL_STATUS_FILE)


def _load_agent_schema_map() -> dict[str, dict[str, Any]]:
    agents = _read_json_file(_agent_schema_file(), [])
    return {
        agent.get("id"): agent
        for agent in agents
        if isinstance(agent, dict) and agent.get("id") in PRD_AGENT_IDS
    }


def _load_agent_overrides() -> dict[str, dict[str, str]]:
    data = _read_json_file(AGENT_OVERRIDES_FILE, {})
    if not isinstance(data, dict):
        return {}
    return {str(key): value for key, value in data.items() if isinstance(value, dict)}


def _save_agent_overrides(overrides: dict[str, dict[str, str]]) -> None:
    _write_json_file(AGENT_OVERRIDES_FILE, overrides)


def load_api_agents() -> list[dict[str, Any]]:
    schema_map = _load_agent_schema_map()
    overrides = _load_agent_overrides()
    agents: list[dict[str, Any]] = []

    for prd_agent in load_prd_agents():
        agent_id = prd_agent.get("id")
        if not agent_id:
            continue

        schema_agent = schema_map.get(agent_id, {})
        merged = {
            **schema_agent,
            **prd_agent,
            "language": prd_agent.get("language") or schema_agent.get("language") or DYNAMIC_LANGUAGE,
            "preferredLanguage": prd_agent.get("preferredLanguage")
            or schema_agent.get("preferredLanguage")
            or DEFAULT_LANGUAGE,
            "voiceId": prd_agent.get("voiceId") or schema_agent.get("voiceId") or "",
            "systemPrompt": schema_agent.get("systemPrompt") or prd_agent.get("systemPrompt") or "",
        }
        merged.update(overrides.get(agent_id, {}))
        agents.append(merged)

    return agents


def get_api_agent(agent_id: str) -> Optional[dict[str, Any]]:
    return next((agent for agent in load_api_agents() if agent.get("id") == agent_id), None)


def update_api_agent(agent_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    agent = get_api_agent(agent_id)
    if not agent:
        raise KeyError("Agent not found")

    payload_keys = list(payload.keys())
    forbidden_key = next((key for key in payload_keys if key in AGENT_FORBIDDEN_FIELDS), None)
    if forbidden_key:
        raise ValueError(f'Field "{forbidden_key}" cannot be modified')

    invalid_key = next((key for key in payload_keys if key not in AGENT_EDITABLE_FIELDS), None)
    if invalid_key:
        raise ValueError(f'Field "{invalid_key}" is not editable')

    if not payload_keys:
        raise ValueError("No fields provided for update")

    overrides = _load_agent_overrides()
    current = dict(overrides.get(agent_id, {}))
    for key in payload_keys:
        value = payload[key]
        if not isinstance(value, str):
            raise TypeError(f'Field "{key}" must be a string')
        if key == "language" and not is_supported_language(value):
            raise RuntimeError(
                f'Unsupported language "{value}". Supported languages: {", ".join(ACCEPTED_LANGUAGE_CODES)}'
            )
        current[key] = value

    overrides[agent_id] = current
    _save_agent_overrides(overrides)

    updated = get_api_agent(agent_id)
    if not updated:
        raise KeyError("Agent not found")
    return updated


def strip_api_agent_summary(agent: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in agent.items()
        if key
        not in {
            "systemPrompt",
            "userSchema",
            "userDbFile",
            "voiceId",
            "promptConfig",
            "openingBehavior",
            "runtimePromptSource",
        }
    }


def strip_api_agent_detail(agent: dict[str, Any]) -> dict[str, Any]:
    detail = {key: value for key, value in agent.items() if key != "userDbFile"}
    if uses_prompt_config_runtime(agent) and not str(detail.get("systemPrompt") or "").strip():
        detail["systemPrompt"] = build_agent_prompt_preview(agent)
    return detail


def get_users_file_for_agent(agent: dict[str, Any]) -> Path:
    ensure_runtime_dirs()
    return USERS_DIR / str(agent.get("userDbFile") or f"{agent['id']}.json")


def _legacy_users_file_for_agent(agent: dict[str, Any]) -> Path:
    return LEGACY_USERS_DIR / str(agent.get("userDbFile") or f"{agent['id']}.json")


def read_users_data(agent: dict[str, Any]) -> dict[str, Any]:
    users_file = get_users_file_for_agent(agent)
    legacy_users_file = _legacy_users_file_for_agent(agent)
    selected_file = users_file if users_file.exists() or not legacy_users_file.exists() else legacy_users_file
    if not selected_file.exists():
        return {"agentId": agent["id"], "users": []}
    data = _read_json_file(selected_file, {"agentId": agent["id"], "users": []})
    return {
        "agentId": agent["id"],
        "users": data.get("users") if isinstance(data.get("users"), list) else [],
    }


def write_users_data(agent: dict[str, Any], data: dict[str, Any]) -> None:
    users_file = get_users_file_for_agent(agent)
    _write_json_file(users_file, {"agentId": agent["id"], "users": data.get("users", [])})


def get_schema_field_map(agent: dict[str, Any]) -> dict[str, dict[str, Any]]:
    fields = ((agent.get("userSchema") or {}).get("fields") or [])
    return {
        field["key"]: field
        for field in fields
        if isinstance(field, dict) and field.get("key")
    }


def parse_user_value(raw_value: Any, field_type: str) -> str | float | int:
    if field_type == "number":
        if raw_value in ("", None):
            return 0
        value = float(raw_value)
        if value.is_integer():
            return int(value)
        return value
    if raw_value is None:
        return ""
    return str(raw_value)


def sanitize_user_payload(agent: dict[str, Any], payload: dict[str, Any], *, partial: bool) -> dict[str, Any]:
    field_map = get_schema_field_map(agent)
    raw_payload = payload if isinstance(payload, dict) else {}
    filtered_payload: dict[str, Any] = {}
    ignored_keys: list[str] = []

    has_company_field = any(key in field_map for key in COMPANY_KEYS)
    for key, value in raw_payload.items():
        if key in IGNORED_USER_PAYLOAD_KEYS:
            ignored_keys.append(key)
            continue
        if key == "company" and not has_company_field:
            ignored_keys.append(key)
            continue
        if key in LEGACY_OPTIONAL_USER_PAYLOAD_KEYS and key not in field_map:
            ignored_keys.append(key)
            continue
        filtered_payload[key] = value

    if ignored_keys:
        logger.debug(
            "Ignoring compatibility user payload keys for agent {}: {}",
            agent.get("id"),
            ", ".join(ignored_keys),
        )

    keys = list(filtered_payload.keys())

    if "id" in keys:
        return {"error": 'Field "id" cannot be modified'}

    invalid_key = next((key for key in keys if key not in field_map), None)
    if invalid_key:
        return {"error": f'Field "{invalid_key}" is not part of this agent schema'}

    if partial and not keys:
        return {"error": "No fields provided for update"}

    updates: dict[str, Any] = {}
    try:
        for key in keys:
            updates[key] = parse_user_value(filtered_payload[key], field_map[key].get("type", "string"))
    except Exception:
        return {"error": "Number fields must contain valid numeric values"}

    return {"updates": updates}


def build_default_user(agent: dict[str, Any]) -> dict[str, Any]:
    defaults: dict[str, Any] = {}
    for field in ((agent.get("userSchema") or {}).get("fields") or []):
        key = field.get("key")
        if not key:
            continue
        defaults[key] = 0 if field.get("type") == "number" else ""
    return defaults


def generate_user_id() -> str:
    return f"usr_{int(datetime.now().timestamp() * 1000):x}_{random.randint(0, 0xFFFF):04x}"


def create_user_from_payload(agent: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    data = read_users_data(agent)
    sanitized = sanitize_user_payload(agent, payload, partial=False)
    if sanitized.get("error"):
        raise ValueError(sanitized["error"])

    user = {"id": generate_user_id(), **build_default_user(agent), **sanitized["updates"]}
    data["users"].append(user)
    write_users_data(agent, data)
    return user


def update_user(agent: dict[str, Any], user_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = read_users_data(agent)
    index = next((idx for idx, user in enumerate(data["users"]) if user.get("id") == user_id), -1)
    if index == -1:
        raise KeyError("User not found")

    sanitized = sanitize_user_payload(agent, payload, partial=True)
    if sanitized.get("error"):
        raise ValueError(sanitized["error"])

    data["users"][index] = {**data["users"][index], **sanitized["updates"]}
    write_users_data(agent, data)
    return data["users"][index]


def delete_user(agent: dict[str, Any], user_id: str) -> dict[str, Any]:
    data = read_users_data(agent)
    index = next((idx for idx, user in enumerate(data["users"]) if user.get("id") == user_id), -1)
    if index == -1:
        raise KeyError("User not found")

    removed = data["users"].pop(index)
    write_users_data(agent, data)
    return removed


def get_user(agent: dict[str, Any], user_id: str) -> Optional[dict[str, Any]]:
    data = read_users_data(agent)
    return next((user for user in data["users"] if user.get("id") == user_id), None)


def create_user_from_details(agent: dict[str, Any], name: str, phone: str, company: str) -> str:
    data = read_users_data(agent)
    schema_fields = ((agent.get("userSchema") or {}).get("fields") or [])
    normalized_phone = str(phone or "").replace(" ", "")

    existing = next(
        (
            user
            for user in data["users"]
            if str(user.get("phone") or user.get("phoneNumber") or user.get("mobile") or "").replace(" ", "")
            == normalized_phone
            and normalized_phone
        ),
        None,
    )
    if existing is not None:
        for field in schema_fields:
            key = field.get("key")
            if not key:
                continue
            if key in NAME_KEYS and name:
                existing[key] = name
            elif key in COMPANY_KEYS and company:
                existing[key] = company
        write_users_data(agent, data)
        return str(existing["id"])

    user_id = generate_user_id()
    user = {"id": user_id}

    for field in schema_fields:
        key = field.get("key")
        if not key:
            continue
        if key in NAME_KEYS:
            user[key] = name or ""
        elif key in PHONE_KEYS:
            user[key] = phone or ""
        elif key in COMPANY_KEYS:
            user[key] = company or ""
        else:
            user[key] = 0 if field.get("type") == "number" else ""

    data["users"].append(user)
    write_users_data(agent, data)
    return user_id


def _normalize_user_context(user: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not user:
        return {}

    context = {key: value for key, value in user.items() if key != "id"}
    if "phone" in context and "phone_number" not in context:
        context["phone_number"] = context["phone"]
    if "phoneNumber" in context and "phone_number" not in context:
        context["phone_number"] = context["phoneNumber"]
    if "mobile" in context and "phone_number" not in context:
        context["phone_number"] = context["mobile"]
    return context


def _drop_empty_context_values(context: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in context.items()
        if value is not None and (not isinstance(value, str) or value.strip())
    }


def build_call_customer_context(
    *,
    agent: Optional[dict[str, Any]],
    user: Optional[dict[str, Any]],
    name: Optional[str],
    phone_number: Optional[str],
    company: Optional[str],
) -> dict[str, Any]:
    generated = build_customer_context(
        agent=agent,
        name=name or (user or {}).get("name"),
        phone_number=phone_number or (user or {}).get("phone") or (user or {}).get("phoneNumber"),
        company=company or (user or {}).get("company") or (agent or {}).get("companyName"),
        extra_context=_normalize_user_context(user),
    )
    stored = _drop_empty_context_values(_normalize_user_context(user))
    combined = {**generated, **stored}
    if name:
        combined["name"] = name
    if phone_number:
        combined["phone_number"] = phone_number
        combined.setdefault("phone", phone_number)
    if company:
        combined["company"] = company
    if "resume" in combined:
        raw_resume = combined.pop("resume")
        if isinstance(raw_resume, str) and raw_resume.strip():
            combined.setdefault("resume_received", "Resume uploaded")
    return combined


def get_classification_id(agent_category: Optional[str]) -> str:
    if not agent_category:
        return "general"
    return CATEGORY_TO_TYPE.get(agent_category.lower(), "general")


def call_log_path(call_sid: str) -> Path:
    ensure_runtime_dirs()
    return CALLS_DIR / f"{call_sid}.json"


def recording_path(call_sid: str) -> Path:
    ensure_runtime_dirs()
    return RECORDINGS_DIR / f"{call_sid}.wav"


def analysis_path(call_sid: str, classification_id: str) -> Path:
    ensure_runtime_dirs()
    return ANALYSIS_DIR / f"{call_sid}_{classification_id}.json"


def resolve_call_log_path(call_sid: str) -> Path:
    return _resolve_existing_read_path(call_log_path(call_sid), LEGACY_CALLS_DIR / f"{call_sid}.json")


def resolve_recording_path(call_sid: str) -> Path:
    return _resolve_existing_read_path(recording_path(call_sid), LEGACY_RECORDINGS_DIR / f"{call_sid}.wav")


def resolve_analysis_path(call_sid: str, classification_id: str) -> Path:
    return _resolve_existing_read_path(
        analysis_path(call_sid, classification_id),
        LEGACY_ANALYSIS_DIR / f"{call_sid}_{classification_id}.json",
    )


def read_call_log(call_sid: str) -> Optional[dict[str, Any]]:
    path = resolve_call_log_path(call_sid)
    if not path.exists():
        return None
    return _read_json_file(path, None)


def write_call_log(call_sid: str, payload: dict[str, Any]) -> None:
    _write_json_file(call_log_path(call_sid), payload)


def list_call_logs() -> list[dict[str, Any]]:
    ensure_runtime_dirs()
    records: list[dict[str, Any]] = []
    seen_paths: set[Path] = set()
    for base_dir in (CALLS_DIR, LEGACY_CALLS_DIR):
        for path in base_dir.glob("*.json"):
            resolved = path.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            try:
                payload = _read_json_file(path, None)
            except Exception:
                payload = None
            if payload:
                records.append(payload)
    records.sort(key=lambda item: str(item.get("startedAt") or ""), reverse=True)
    deduped: list[dict[str, Any]] = []
    seen_call_sids: set[str] = set()
    for record in records:
        try:
            call_sid = str(record.get("callSid") or "")
        except Exception:
            call_sid = ""
        if call_sid and call_sid in seen_call_sids:
            continue
        if call_sid:
            seen_call_sids.add(call_sid)
        deduped.append(record)
    return deduped


def load_analysis_types() -> list[dict[str, Any]]:
    return _read_json_file(_analysis_types_file(), [])


def load_saved_analysis(call_sid: str, classification_id: str) -> Optional[dict[str, Any]]:
    path = resolve_analysis_path(call_sid, classification_id)
    if not path.exists():
        return None
    return _read_json_file(path, None)


def write_saved_analysis(call_sid: str, classification_id: str, payload: dict[str, Any]) -> None:
    _write_json_file(analysis_path(call_sid, classification_id), payload)


async def fire_callback(
    callback_url: str,
    payload: dict[str, Any],
    headers: Optional[dict[str, str]] = None,
) -> None:
    body = json.dumps(payload).encode("utf-8")
    request_headers = {"Content-Type": "application/json"}
    for key, value in (headers or {}).items():
        if value is None:
            continue
        request_headers[str(key)] = str(value)
    request = urllib.request.Request(
        callback_url,
        data=body,
        headers=request_headers,
        method="POST",
    )

    def _send() -> None:
        with urllib.request.urlopen(request, timeout=15):
            return None

    try:
        await asyncio.to_thread(_send)
        logger.info("Posted terminal call callback to {}", callback_url)
    except urllib.error.HTTPError as exc:
        logger.warning("Callback POST to {} failed with HTTP {}", callback_url, exc.code)
    except urllib.error.URLError as exc:
        logger.warning("Callback POST to {} failed: {}", callback_url, exc.reason)
    except Exception as exc:
        logger.warning("Callback POST to {} failed unexpectedly: {}", callback_url, exc)
