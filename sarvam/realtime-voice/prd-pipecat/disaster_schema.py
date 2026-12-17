from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from disaster_dispatch import (
    ALLOWED_DISASTER_INCIDENT_TYPES,
    ALLOWED_DISASTER_SEVERITIES,
    SERVICE_LABELS,
)

DISASTER_CALLBACK_SCHEMA_VERSION = "2026-04-24"
_JSON_SCHEMA_URL = "https://json-schema.org/draft/2020-12/schema"


class _SchemaModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TranscriptTurn(_SchemaModel):
    speaker: str
    text: str
    language: Optional[str] = None
    source: Optional[str] = None
    atMs: Optional[int] = None


class DisasterLocation(_SchemaModel):
    full_address: Optional[str] = None
    landmark: Optional[str] = None
    locality: Optional[str] = None
    ward: Optional[str] = None
    ward_confidence: str
    pincode: Optional[str] = None


class CallbackTrigger(_SchemaModel):
    recommended: bool
    reason: Optional[str] = None
    priority: str
    target_phone: Optional[str] = None
    target_available: bool


class StructuredTranscript(_SchemaModel):
    caller_opening: Optional[str] = None
    location_statements: list[str] = Field(default_factory=list)
    hazard_statements: list[str] = Field(default_factory=list)
    injury_statements: list[str] = Field(default_factory=list)
    dispatch_commitments_spoken: list[str] = Field(default_factory=list)


class DispatchExtractionMetadata(_SchemaModel):
    method: str
    llm_attempted: bool
    llm_succeeded: bool
    model: Optional[str] = None
    reason: Optional[str] = None
    parse_mode: Optional[str] = None
    repair_applied: Optional[bool] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    raw_preview: Optional[str] = None
    completed_at: str


class SmsDeliveryResult(_SchemaModel):
    attempted: bool
    sent: bool
    reason: Optional[str] = None
    error: Optional[str] = None
    messageSid: Optional[str] = None
    to: Optional[str] = None
    from_: Optional[str] = Field(default=None, alias="from")


class DisasterDispatchPayload(_SchemaModel):
    reference_id: str
    agent_id: str
    call_sid: Optional[str] = None
    call_status: Optional[str] = None
    classification_id: Optional[str] = None
    language: Optional[str] = None
    caller_name: Optional[str] = None
    caller_phone: Optional[str] = None
    anonymous_allowed: bool
    incident_type: str
    severity: str
    life_threatening: bool
    injuries_reported: bool
    trapped_people_reported: bool
    people_at_risk_count: Optional[int] = None
    location: DisasterLocation
    summary_short: str
    services_alerted: list[str] = Field(default_factory=list)
    service_labels: list[str] = Field(default_factory=list)
    dispatcher_notes: list[str] = Field(default_factory=list)
    sms_required: bool
    sms_target: Optional[str] = None
    call_incomplete: bool
    callback_recommended: bool
    callback_reason: Optional[str] = None
    callback_priority: str
    callback_target: Optional[str] = None
    callback_trigger: CallbackTrigger
    follow_up_required: bool
    transcript_full: list[TranscriptTurn] = Field(default_factory=list)
    transcript_structured: StructuredTranscript
    dispatch_extraction: Optional[DispatchExtractionMetadata] = None


class DisasterTerminalCallbackPayload(_SchemaModel):
    callSid: str
    agentId: Optional[str] = None
    callStatus: Optional[str] = None
    recording: Optional[str] = None
    classificationId: Optional[str] = None
    recordingReady: bool
    analysisSummary: Optional[str] = None
    transcriptFull: list[TranscriptTurn] = Field(default_factory=list)
    referenceId: str
    dispatchPayload: DisasterDispatchPayload
    sms: Optional[SmsDeliveryResult] = None


def _add_dispatch_constraints(schema: dict[str, Any]) -> dict[str, Any]:
    definitions = dict(schema.get("$defs") or {})
    dispatch_schema = schema if "incident_type" in dict(schema.get("properties") or {}) else {}
    if not dispatch_schema:
        dispatch_schema = definitions.get("DisasterDispatchPayload") or {}
    dispatch_props = dict(dispatch_schema.get("properties") or {})
    if dispatch_props:
        if "incident_type" in dispatch_props:
            dispatch_props["incident_type"]["enum"] = list(ALLOWED_DISASTER_INCIDENT_TYPES)
        if "severity" in dispatch_props:
            dispatch_props["severity"]["enum"] = sorted(ALLOWED_DISASTER_SEVERITIES)
        if "services_alerted" in dispatch_props:
            dispatch_props["services_alerted"]["items"] = {
                "type": "string",
                "enum": sorted(SERVICE_LABELS.keys()),
            }
        if "callback_priority" in dispatch_props:
            dispatch_props["callback_priority"]["enum"] = ["normal", "high"]
        dispatch_schema["properties"] = dispatch_props

    location_schema = definitions.get("DisasterLocation") or {}
    location_props = dict(location_schema.get("properties") or {})
    if "ward_confidence" in location_props:
        location_props["ward_confidence"]["enum"] = ["low", "medium", "high"]
        location_schema["properties"] = location_props

    callback_schema = definitions.get("CallbackTrigger") or {}
    callback_props = dict(callback_schema.get("properties") or {})
    if "priority" in callback_props:
        callback_props["priority"]["enum"] = ["normal", "high"]
        callback_schema["properties"] = callback_props

    if definitions:
        schema["$defs"] = definitions
    return schema


def build_disaster_dispatch_payload_schema() -> dict[str, Any]:
    schema = DisasterDispatchPayload.model_json_schema(by_alias=True)
    schema["$schema"] = _JSON_SCHEMA_URL
    schema["title"] = "BMC Disaster Dispatch Payload"
    return _add_dispatch_constraints(schema)


def build_disaster_terminal_callback_schema() -> dict[str, Any]:
    schema = DisasterTerminalCallbackPayload.model_json_schema(by_alias=True)
    schema["$schema"] = _JSON_SCHEMA_URL
    schema["title"] = "BMC Disaster Terminal Callback Payload"
    return _add_dispatch_constraints(schema)
