from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone
from typing import Any, Optional

DISASTER_AGENT_ID = "bmc-disaster-helpline"
DEFAULT_INBOUND_AGENT_ID = DISASTER_AGENT_ID

SERVICE_LABELS = {
    "bmc_1916_control_room": "BMC Control Room",
    "ward_control_room": "Ward Control Room",
    "fire_101": "Fire Brigade",
    "ambulance_108": "Ambulance",
    "police_112": "Police",
    "gas_1906": "Gas Emergency",
}

SERVICE_ORDER = (
    "bmc_1916_control_room",
    "ward_control_room",
    "fire_101",
    "ambulance_108",
    "police_112",
    "gas_1906",
)

LOCATION_CUES = (
    " near ",
    " nearby ",
    " opposite ",
    " behind ",
    " beside ",
    " next to ",
    " at ",
    " in ",
    " road",
    " street",
    " lane",
    " signal",
    " chowk",
    " circle",
    " nagar",
    " society",
    " building",
    " tower",
    " apartment",
    " पास ",
    " के पास",
    " सामने",
    " पीछे",
    " जवळ",
    " समोर",
    " मागे",
    " પાસે",
    " નજીક",
    " સામે",
)

INJURY_KEYWORDS = (
    "injured",
    "injury",
    "bleeding",
    "hurt",
    "unconscious",
    "not breathing",
    "medical",
    "ambulance",
    "घायल",
    "चोट",
    "खून",
    "बेहोश",
    "सांस नहीं",
    "જખ્મી",
    "લોહી",
    "બેભાન",
    "जखमी",
    "रक्त",
    "बेशुद्ध",
)

TRAPPED_KEYWORDS = (
    "trapped",
    "stuck",
    "stranded",
    "cannot get out",
    "blocked inside",
    "फंसे",
    "अटके",
    "अडकले",
    "અટવાયા",
    "ફસાયા",
)

POLICE_KEYWORDS = (
    "police",
    "threat",
    "unsafe crowd",
    "violence",
    "fight",
    "weapon",
    "मारपीट",
    "धमकी",
    "पुलिस",
    "गुंडे",
    "પોલીસ",
    "ધમકી",
    "भांडण",
    "धोका",
)

INCIDENT_RULES = (
    {
        "incident_type": "gas_leak",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "gas_1906", "fire_101"),
        "keywords": (
            "gas leak",
            "gas smell",
            "lpg leak",
            "cylinder leak",
            "गैस लीक",
            "गैस की बदबू",
            "गैस की smell",
            "गॅस गळती",
            "गॅसचा वास",
            "ગેસ લીક",
            "ગેસની વાસ",
        ),
    },
    {
        "incident_type": "building_collapse",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "ward_control_room", "fire_101", "ambulance_108"),
        "keywords": (
            "building collapse",
            "house collapse",
            "collapsed building",
            "structure collapsed",
            "इमारत गिर",
            "बिल्डिंग गिर",
            "घर गिर",
            "इमारत कोसळ",
            "बिल्डिंग कोसळ",
            "मकान गिर",
            "મકાન પડ્યું",
            "બિલ્ડિંગ પડી",
        ),
    },
    {
        "incident_type": "wall_collapse",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "ward_control_room", "fire_101", "ambulance_108"),
        "keywords": (
            "wall collapse",
            "wall fell",
            "boundary wall",
            "दीवार गिर",
            "भिंत पडली",
            "ભીંત પડી",
        ),
    },
    {
        "incident_type": "fire",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "fire_101"),
        "keywords": (
            "fire",
            "smoke",
            "burning",
            "flames",
            "aag",
            "आग",
            "धुआं",
            "धुँआ",
            "धूर",
            "આગ",
            "ધુમાડો",
        ),
    },
    {
        "incident_type": "medical_emergency",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "ambulance_108"),
        "keywords": (
            "medical emergency",
            "ambulance",
            "heart attack",
            "stroke",
            "serious injury",
            "घायल",
            "बेहोश",
            "एम्बुलेंस",
            "जखमी",
            "रुग्णवाहिका",
            "જખ્મી",
            "એમ્બ્યુલન્સ",
        ),
    },
    {
        "incident_type": "electrocution_risk",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "ward_control_room", "fire_101"),
        "keywords": (
            "electric shock",
            "electrocution",
            "live wire",
            "fallen wire",
            "wire is live",
            "करंट",
            "बिजली का तार",
            "वीजेचा तार",
            "करंट लागला",
            "કરંટ",
            "લાઇવ વાયર",
        ),
    },
    {
        "incident_type": "short_circuit",
        "severity": "urgent",
        "services": ("bmc_1916_control_room", "ward_control_room", "fire_101"),
        "keywords": (
            "short circuit",
            "sparking",
            "spark",
            "शॉर्ट सर्किट",
            "चिंगारी",
            "ठिणगी",
            "સ્પાર્ક",
            "શોર્ટ સર્કિટ",
        ),
    },
    {
        "incident_type": "landslide",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "ward_control_room", "fire_101", "ambulance_108"),
        "keywords": (
            "landslide",
            "भूस्खलन",
            "દરડ",
            "ભૂસ્ખલન",
            "दरड कोसळली",
        ),
    },
    {
        "incident_type": "major_accident",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "ambulance_108", "police_112"),
        "keywords": (
            "accident",
            "major accident",
            "crash",
            "collision",
            "truck hit",
            "bus accident",
            "दुर्घटना",
            "अपघात",
            "અકસ્મત",
        ),
    },
    {
        "incident_type": "flooding",
        "severity": "urgent",
        "services": ("bmc_1916_control_room", "ward_control_room"),
        "keywords": (
            "flood",
            "flooding",
            "badh",
            "बाढ़",
            "पूर",
            "પૂર",
            "flood water",
        ),
    },
    {
        "incident_type": "waterlogging",
        "severity": "urgent",
        "services": ("bmc_1916_control_room", "ward_control_room"),
        "keywords": (
            "waterlogging",
            "water logging",
            "water logged",
            "जलभराव",
            "पानी भर",
            "पाणी साचलं",
            "પાણી ભરાઈ",
        ),
    },
    {
        "incident_type": "tree_fall",
        "severity": "urgent",
        "services": ("bmc_1916_control_room", "ward_control_room"),
        "keywords": (
            "tree fall",
            "tree fell",
            "fallen tree",
            "पेड़ गिर",
            "झाड पडले",
            "ઝાડ પડ્યું",
        ),
    },
    {
        "incident_type": "stranded_persons",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "ward_control_room", "police_112"),
        "keywords": (
            "stranded",
            "stuck in water",
            "trapped in water",
            "rescue",
            "फंसे",
            "अडकले",
            "ફસાયા",
        ),
    },
    {
        "incident_type": "road_blockage",
        "severity": "urgent",
        "services": ("bmc_1916_control_room", "ward_control_room", "police_112"),
        "keywords": (
            "road blocked",
            "road blockage",
            "blocked road",
            "रास्ता बंद",
            "रस्ता बंद",
            "રસ્તો બંધ",
        ),
    },
    {
        "incident_type": "manhole_hazard",
        "severity": "urgent",
        "services": ("bmc_1916_control_room", "ward_control_room"),
        "keywords": (
            "manhole",
            "open drain",
            "missing cover",
            "मैनहोल",
            "खुला नाला",
            "मॅनहोल",
            "મેનહોલ",
        ),
    },
    {
        "incident_type": "public_safety_threat",
        "severity": "critical",
        "services": ("bmc_1916_control_room", "police_112"),
        "keywords": POLICE_KEYWORDS,
    },
)

CRITICAL_INCIDENT_TYPES = {
    "fire",
    "medical_emergency",
    "building_collapse",
    "wall_collapse",
    "gas_leak",
    "electrocution_risk",
    "landslide",
    "major_accident",
    "stranded_persons",
    "public_safety_threat",
}

INCOMPLETE_CALL_STATUSES = {"failed", "busy", "canceled", "no-answer"}
ALLOWED_DISASTER_SEVERITIES = {"routine", "urgent", "critical"}
ALLOWED_DISASTER_INCIDENT_TYPES = tuple(
    dict.fromkeys([str(rule["incident_type"]) for rule in INCIDENT_RULES] + ["general_civic_help", "other"])
)


def is_disaster_helpline_agent(agent_reference: Optional[str]) -> bool:
    return str(agent_reference or "").strip().lower() == DISASTER_AGENT_ID


def build_reference_id(call_sid: Optional[str], *, started_at: Optional[str] = None) -> str:
    if started_at:
        normalized = str(started_at).replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError:
            dt = datetime.now(timezone.utc)
    else:
        dt = datetime.now(timezone.utc)

    suffix_source = re.sub(r"[^A-Za-z0-9]", "", str(call_sid or "").upper())
    suffix = (suffix_source[-6:] or secrets.token_hex(3).upper())[:6]
    if len(suffix) < 6:
        suffix = f"{suffix}{secrets.token_hex(3).upper()}"[:6]
    return f"BMC-DM-{dt.strftime('%Y%m%d')}-{suffix}"


def build_disaster_sms_body(dispatch_payload: dict[str, Any]) -> str:
    services = ", ".join(dispatch_payload.get("service_labels") or []) or "BMC Control Room"
    location_summary = _build_location_summary(dispatch_payload.get("location") or {}) or "Location being verified"
    issue = str(dispatch_payload.get("summary_short") or "Emergency report received").strip()
    if len(issue) > 90:
        issue = f"{issue[:87].rstrip()}..."

    return "\n".join(
        (
            "Mumbai Mahanagarpalika Disaster Helpline",
            f"Reference ID: {dispatch_payload.get('reference_id') or 'Pending'}",
            f"Issue: {issue}",
            f"Location: {location_summary}",
            f"Services alerted: {services}",
        )
    )


def build_disaster_dispatch_payload(
    record: Optional[dict[str, Any]],
    *,
    tracked: Optional[dict[str, Any]] = None,
    analysis: Optional[dict[str, Any]] = None,
    reference_id: Optional[str] = None,
    classification_id: Optional[str] = None,
    call_status: Optional[str] = None,
) -> dict[str, Any]:
    safe_record = dict(record or {})
    safe_tracked = dict(tracked or {})
    dialogue = list(safe_record.get("dialogue") or [])
    customer_context = dict(safe_record.get("customerContext") or safe_tracked.get("customerContext") or {})
    combined_text = _combined_dialogue_text(dialogue)
    user_text = _combined_dialogue_text([turn for turn in dialogue if turn.get("speaker") == "user"])

    incident_type = _detect_incident_type(user_text or combined_text)
    injuries_reported = _contains_any(user_text or combined_text, INJURY_KEYWORDS)
    trapped_people_reported = _contains_any(user_text or combined_text, TRAPPED_KEYWORDS)
    police_risk = _contains_any(user_text or combined_text, POLICE_KEYWORDS)
    people_at_risk_count = _extract_people_count(user_text)
    severity = _resolve_severity(
        incident_type=incident_type,
        injuries_reported=injuries_reported,
        trapped_people_reported=trapped_people_reported,
        combined_text=user_text or combined_text,
    )
    location = _extract_location(customer_context=customer_context, dialogue=dialogue)
    services_alerted = _resolve_services(
        incident_type=incident_type,
        severity=severity,
        injuries_reported=injuries_reported,
        trapped_people_reported=trapped_people_reported,
        police_risk=police_risk,
    )
    service_labels = [SERVICE_LABELS[service] for service in services_alerted if service in SERVICE_LABELS]
    summary_short = _build_summary(
        incident_type=incident_type,
        severity=severity,
        location=location,
        injuries_reported=injuries_reported,
        trapped_people_reported=trapped_people_reported,
        analysis_summary=(analysis or {}).get("summary"),
    )
    caller_phone = _normalize_phone_number(
        _first_present(
            safe_tracked.get("phoneNumber"),
            customer_context.get("phone_number"),
            customer_context.get("phone"),
            customer_context.get("mobile"),
        )
    )
    caller_name = _normalize_caller_name(
        _first_present(
            customer_context.get("name"),
            safe_tracked.get("name"),
            safe_record.get("userName"),
        )
    )
    reference = reference_id or safe_record.get("referenceId") or safe_tracked.get("referenceId")
    if not reference:
        reference = build_reference_id(
            safe_record.get("callSid") or safe_tracked.get("callSid"),
            started_at=safe_record.get("startedAt") or safe_tracked.get("startedAt"),
        )

    notes = _build_dispatcher_notes(
        location=location,
        severity=severity,
        injuries_reported=injuries_reported,
        trapped_people_reported=trapped_people_reported,
        call_status=call_status or safe_tracked.get("status") or safe_record.get("endReason"),
        caller_name=caller_name,
        analysis_summary=(analysis or {}).get("summary"),
    )
    resolved_call_status = call_status or safe_tracked.get("status") or safe_record.get("endReason")
    call_incomplete = _is_call_incomplete(
        call_status=resolved_call_status,
        dialogue=dialogue,
    )
    callback_reason = _callback_reason(
        call_incomplete=call_incomplete,
        location=location,
        severity=severity,
        dialogue=dialogue,
    )
    callback_recommended = bool(caller_phone and callback_reason)
    callback_priority = "high" if severity == "critical" else "normal"

    payload = {
        "reference_id": reference,
        "agent_id": safe_record.get("agentId") or safe_tracked.get("agentId") or DISASTER_AGENT_ID,
        "call_sid": safe_record.get("callSid") or safe_tracked.get("callSid"),
        "call_status": resolved_call_status,
        "classification_id": classification_id,
        "language": safe_record.get("language") or safe_tracked.get("language"),
        "caller_name": caller_name,
        "caller_phone": caller_phone,
        "anonymous_allowed": True,
        "incident_type": incident_type,
        "severity": severity,
        "life_threatening": severity == "critical",
        "injuries_reported": injuries_reported,
        "trapped_people_reported": trapped_people_reported,
        "people_at_risk_count": people_at_risk_count,
        "location": location,
        "summary_short": summary_short,
        "services_alerted": services_alerted,
        "service_labels": service_labels,
        "dispatcher_notes": notes,
        "sms_required": bool(caller_phone),
        "sms_target": caller_phone,
        "call_incomplete": call_incomplete,
        "callback_recommended": callback_recommended,
        "callback_reason": callback_reason,
        "callback_priority": callback_priority,
        "callback_target": caller_phone,
        "callback_trigger": {
            "recommended": callback_recommended,
            "reason": callback_reason,
            "priority": callback_priority,
            "target_phone": caller_phone,
            "target_available": bool(caller_phone),
        },
        "follow_up_required": _follow_up_required(
            location=location,
            severity=severity,
            call_status=resolved_call_status,
        ),
        "transcript_full": dialogue,
        "transcript_structured": _build_transcript_structured(dialogue=dialogue, services=service_labels),
    }
    return finalize_disaster_dispatch_payload(payload)


def finalize_disaster_dispatch_payload(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(payload or {})
    severity = str(normalized.get("severity") or "routine").strip().lower()
    if severity not in ALLOWED_DISASTER_SEVERITIES:
        severity = "routine"
    normalized["severity"] = severity

    incident_type = str(normalized.get("incident_type") or "general_civic_help").strip()
    if incident_type not in ALLOWED_DISASTER_INCIDENT_TYPES:
        incident_type = "general_civic_help"
    normalized["incident_type"] = incident_type

    call_status = str(normalized.get("call_status") or "").strip().lower() or None
    normalized["call_status"] = call_status

    caller_phone = _normalize_phone_number(
        _first_present(
            normalized.get("caller_phone"),
            normalized.get("sms_target"),
            normalized.get("callback_target"),
        )
    )
    normalized["caller_phone"] = caller_phone
    normalized["sms_required"] = bool(caller_phone)
    normalized["sms_target"] = caller_phone

    normalized["location"] = _normalize_location(normalized.get("location"))
    normalized["services_alerted"] = _normalize_services(normalized.get("services_alerted"))
    normalized["service_labels"] = [
        SERVICE_LABELS[service] for service in normalized["services_alerted"] if service in SERVICE_LABELS
    ]
    normalized["life_threatening"] = severity == "critical"

    dialogue = list(normalized.get("transcript_full") or [])
    location = dict(normalized.get("location") or {})
    call_incomplete = bool(normalized.get("call_incomplete"))
    callback_reason = _callback_reason(
        call_incomplete=call_incomplete,
        location=location,
        severity=severity,
        dialogue=dialogue,
    )
    callback_recommended = bool(caller_phone and callback_reason)
    callback_priority = "high" if severity == "critical" else "normal"
    normalized["callback_reason"] = callback_reason
    normalized["callback_recommended"] = callback_recommended
    normalized["callback_priority"] = callback_priority
    normalized["callback_target"] = caller_phone
    normalized["callback_trigger"] = {
        "recommended": callback_recommended,
        "reason": callback_reason,
        "priority": callback_priority,
        "target_phone": caller_phone,
        "target_available": bool(caller_phone),
    }
    normalized["follow_up_required"] = _follow_up_required(
        location=location,
        severity=severity,
        call_status=call_status,
    )
    normalized["transcript_structured"] = _build_transcript_structured(
        dialogue=dialogue,
        services=list(normalized.get("service_labels") or []),
    )
    return normalized


def _combined_dialogue_text(dialogue: list[dict[str, Any]]) -> str:
    return " ".join(str(turn.get("text") or "") for turn in dialogue).strip().lower()


def _contains_any(text: str, keywords: tuple[str, ...]) -> bool:
    lowered = str(text or "").lower()
    return any(keyword.lower() in lowered for keyword in keywords)


def _score_keywords(text: str, keywords: tuple[str, ...]) -> int:
    lowered = str(text or "").lower()
    return sum(1 for keyword in keywords if keyword.lower() in lowered)


def _normalize_location(value: Any) -> dict[str, Any]:
    location = dict(value or {})
    ward_confidence = str(location.get("ward_confidence") or "low").strip().lower()
    if ward_confidence not in {"low", "medium", "high"}:
        ward_confidence = "low"
    return {
        "full_address": _first_present(location.get("full_address")),
        "landmark": _first_present(location.get("landmark")),
        "locality": _first_present(location.get("locality")),
        "ward": _first_present(location.get("ward")),
        "ward_confidence": ward_confidence,
        "pincode": _first_present(location.get("pincode")),
    }


def _normalize_services(values: Any) -> list[str]:
    requested = list(values or [])
    normalized: list[str] = []
    for service in SERVICE_ORDER:
        if service in requested and service not in normalized:
            normalized.append(service)
    return normalized


def _detect_incident_type(text: str) -> str:
    lowered = str(text or "").lower()

    if any(token in lowered for token in ("building", "बिल्डिंग", "इमारत", "मकान", "structure")) and any(
        token in lowered for token in ("collapse", "collapsed", " गिर", "गिर ", "पड", "પડી", "कोसळ")
    ):
        return "building_collapse"
    if any(token in lowered for token in ("wall", "दीवार", "भिंत", "ભીંત")) and any(
        token in lowered for token in ("collapse", "collapsed", " गिर", "पड", "પડી", "कोसळ")
    ):
        return "wall_collapse"

    best_type = "general_civic_help"
    best_score = 0

    for rule in INCIDENT_RULES:
        score = _score_keywords(lowered, tuple(rule.get("keywords") or ()))
        if score > best_score:
            best_type = str(rule["incident_type"])
            best_score = score

    return best_type


def _resolve_severity(
    *,
    incident_type: str,
    injuries_reported: bool,
    trapped_people_reported: bool,
    combined_text: str,
) -> str:
    if injuries_reported or trapped_people_reported:
        return "critical"
    if any(word in combined_text for word in ("urgent", "immediately", "jaldi", "turant", "बचाओ", "तुरंत", "जल्दी")):
        return "critical"
    if incident_type in CRITICAL_INCIDENT_TYPES:
        return "critical"
    if incident_type == "general_civic_help":
        return "routine"
    return "urgent"


def _resolve_services(
    *,
    incident_type: str,
    severity: str,
    injuries_reported: bool,
    trapped_people_reported: bool,
    police_risk: bool,
) -> list[str]:
    services = {"bmc_1916_control_room"}
    for rule in INCIDENT_RULES:
        if rule["incident_type"] == incident_type:
            services.update(rule.get("services") or ())
            break

    if incident_type in {
        "building_collapse",
        "wall_collapse",
        "tree_fall",
        "flooding",
        "waterlogging",
        "road_blockage",
        "manhole_hazard",
        "general_civic_help",
        "stranded_persons",
    }:
        services.add("ward_control_room")

    if injuries_reported:
        services.add("ambulance_108")
    if trapped_people_reported:
        services.update({"fire_101", "ambulance_108"})
    if police_risk or incident_type in {"major_accident", "public_safety_threat"}:
        services.add("police_112")
    if severity == "critical" and incident_type in {"flooding", "waterlogging", "stranded_persons"}:
        services.add("police_112")

    return [service for service in SERVICE_ORDER if service in services]


def _extract_location(*, customer_context: dict[str, Any], dialogue: list[dict[str, Any]]) -> dict[str, Any]:
    full_address = _first_present(
        customer_context.get("full_address"),
        customer_context.get("fullAddress"),
        customer_context.get("address"),
        customer_context.get("propertyAddress"),
        customer_context.get("location"),
    )
    locality = _first_present(
        customer_context.get("locality"),
        customer_context.get("area"),
        customer_context.get("zone"),
    )
    landmark = _first_present(customer_context.get("landmark"))
    ward = _first_present(customer_context.get("ward"), customer_context.get("wardName"), customer_context.get("ward_name"))

    location_statements = [
        str(turn.get("text") or "").strip()
        for turn in dialogue
        if turn.get("speaker") == "user" and _looks_like_location_turn(str(turn.get("text") or ""))
    ]
    if not full_address and location_statements:
        full_address = location_statements[0]
    if not landmark:
        landmark = _extract_landmark(full_address or "")
    if not locality:
        locality = _extract_locality(full_address or "")
    pincode = _extract_pincode(full_address or "")

    if ward:
        ward_confidence = "medium"
    else:
        ward_confidence = "low"

    return {
        "full_address": full_address or None,
        "landmark": landmark or None,
        "locality": locality or None,
        "ward": ward or None,
        "ward_confidence": ward_confidence,
        "pincode": pincode or None,
    }


def _looks_like_location_turn(text: str) -> bool:
    lowered = f" {str(text or '').strip().lower()} "
    if not lowered.strip():
        return False
    if "," in lowered and len(lowered) > 16:
        return True
    return any(cue in lowered for cue in LOCATION_CUES)


def _extract_landmark(text: str) -> Optional[str]:
    patterns = (
        r"(?:near|opposite|behind|beside|next to)\s+([^,.]+)",
        r"(?:के पास|पास|सामने|पीछे)\s+([^,.]+)",
        r"(?:जवळ|समोर|मागे)\s+([^,.]+)",
        r"(?:પાસે|નજીક|સામે)\s+([^,.]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return None


def _extract_locality(text: str) -> Optional[str]:
    if not text:
        return None
    segments = [segment.strip() for segment in str(text).split(",") if segment.strip()]
    if len(segments) >= 2:
        return segments[-2]
    if segments:
        return segments[0]
    return None


def _extract_pincode(text: str) -> Optional[str]:
    match = re.search(r"\b(\d{6})\b", str(text or ""))
    if match:
        return match.group(1)
    return None


def _extract_people_count(text: str) -> Optional[int]:
    lowered = str(text or "").lower()
    match = re.search(r"\b(\d{1,2})\s+(?:people|persons|person|log|jan|vyakti|जण|માણસ)\b", lowered)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _build_summary(
    *,
    incident_type: str,
    severity: str,
    location: dict[str, Any],
    injuries_reported: bool,
    trapped_people_reported: bool,
    analysis_summary: Optional[str],
) -> str:
    incident_phrase = incident_type.replace("_", " ")
    location_summary = _build_location_summary(location)

    if location_summary:
        summary = f"{incident_phrase.capitalize()} reported at {location_summary}."
    else:
        summary = f"{incident_phrase.capitalize()} reported."

    if trapped_people_reported:
        summary = f"{summary} People may be trapped."
    if injuries_reported:
        summary = f"{summary} Injuries were mentioned."
    if severity == "critical" and not injuries_reported and not trapped_people_reported:
        summary = f"{summary} Situation appears critical."

    summary = " ".join(summary.split())
    if len(summary) < 28 and analysis_summary:
        return str(analysis_summary).strip()
    return summary


def _build_location_summary(location: dict[str, Any]) -> Optional[str]:
    return _first_present(
        location.get("full_address"),
        ", ".join(
            part
            for part in (
                location.get("landmark"),
                location.get("locality"),
                location.get("ward"),
            )
            if part
        ),
    )


def _build_dispatcher_notes(
    *,
    location: dict[str, Any],
    severity: str,
    injuries_reported: bool,
    trapped_people_reported: bool,
    call_status: Optional[str],
    caller_name: Optional[str],
    analysis_summary: Optional[str],
) -> list[str]:
    notes: list[str] = []
    if severity == "critical":
        notes.append("Priority response recommended based on caller report.")
    if injuries_reported:
        notes.append("Caller mentioned injuries or medical distress.")
    if trapped_people_reported:
        notes.append("Caller indicated trapped or stranded people.")
    if not location.get("full_address") and not location.get("locality"):
        notes.append("Location is partial and may need rapid follow-up.")
    if not caller_name:
        notes.append("Caller identity may remain anonymous.")
    if call_status and str(call_status).lower() in {"failed", "busy", "canceled", "no-answer"}:
        notes.append("Call ended before a clean close; dispatch should treat this as partial information.")
    if analysis_summary:
        notes.append(str(analysis_summary).strip())
    return notes


def _follow_up_required(*, location: dict[str, Any], severity: str, call_status: Optional[str]) -> bool:
    status = str(call_status or "").lower()
    if status in INCOMPLETE_CALL_STATUSES:
        return True
    if severity == "critical":
        return True
    return not bool(location.get("full_address") or location.get("locality"))


def _is_call_incomplete(*, call_status: Optional[str], dialogue: list[dict[str, Any]]) -> bool:
    status = str(call_status or "").strip().lower()
    if status in INCOMPLETE_CALL_STATUSES:
        return True
    return not any(
        str(turn.get("speaker") or "").strip().lower() == "user" and str(turn.get("text") or "").strip()
        for turn in dialogue
    )


def _callback_reason(
    *,
    call_incomplete: bool,
    location: dict[str, Any],
    severity: str,
    dialogue: list[dict[str, Any]],
) -> Optional[str]:
    has_location = bool(location.get("full_address") or location.get("locality") or location.get("landmark"))
    user_turns = [
        str(turn.get("text") or "").strip()
        for turn in dialogue
        if str(turn.get("speaker") or "").strip().lower() == "user" and str(turn.get("text") or "").strip()
    ]
    if call_incomplete:
        return "call_not_completed_cleanly"
    if not user_turns:
        return "no_caller_details_captured"
    if severity == "critical" and not has_location:
        return "critical_location_unconfirmed"
    if len(user_turns) <= 2 and not has_location:
        return "location_unconfirmed"
    return None


def _build_transcript_structured(*, dialogue: list[dict[str, Any]], services: list[str]) -> dict[str, Any]:
    caller_turns = [str(turn.get("text") or "").strip() for turn in dialogue if turn.get("speaker") == "user"]
    agent_turns = [str(turn.get("text") or "").strip() for turn in dialogue if turn.get("speaker") == "agent"]
    location_statements = [turn for turn in caller_turns if _looks_like_location_turn(turn)][:5]
    hazard_statements = [
        turn
        for turn in caller_turns
        if any(rule_keyword.lower() in turn.lower() for rule in INCIDENT_RULES for rule_keyword in rule.get("keywords") or ())
    ][:5]
    injury_statements = [turn for turn in caller_turns if _contains_any(turn, INJURY_KEYWORDS)][:4]
    dispatch_commitments = [
        turn
        for turn in agent_turns
        if any(label.lower() in turn.lower() for label in services)
    ][:4]

    return {
        "caller_opening": caller_turns[0] if caller_turns else None,
        "location_statements": location_statements,
        "hazard_statements": hazard_statements,
        "injury_statements": injury_statements,
        "dispatch_commitments_spoken": dispatch_commitments,
    }


def _first_present(*values: Any) -> Optional[str]:
    for value in values:
        if value is None:
            continue
        if isinstance(value, str):
            stripped = value.strip()
            if stripped:
                return stripped
            continue
        return str(value)
    return None


def _normalize_phone_number(value: Optional[str]) -> Optional[str]:
    text = _first_present(value)
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None
    if text.strip().startswith("+"):
        return f"+{digits}"
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
        return f"+91{digits[1:]}"
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return f"+{digits}"
    return digits


def _normalize_caller_name(value: Optional[str]) -> Optional[str]:
    lowered = str(value or "").strip().lower()
    if not lowered or lowered in {"customer", "caller", "unknown", "anonymous", "private", "unavailable"}:
        return None
    return str(value).strip()
