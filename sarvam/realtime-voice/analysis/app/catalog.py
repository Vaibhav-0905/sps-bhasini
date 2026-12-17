from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .schemas import ClassificationInfo

GENERIC_POSITIVE = [
    "yes",
    "sure",
    "okay",
    "great",
    "good",
    "interested",
    "thanks",
    "thank",
    "appreciate",
    "perfect",
    "absolutely",
    "please",
    "helpful",
    "agree",
    "understood",
    "fine",
    "haan",
    "theek",
    "bilkul",
    "shukriya",
]

GENERIC_NEGATIVE = [
    "no",
    "not",
    "don't",
    "cannot",
    "won't",
    "angry",
    "upset",
    "frustrated",
    "wrong",
    "bad",
    "stop",
    "problem",
    "issue",
    "complaint",
    "nahi",
    "nahin",
]

GENERIC_CLASSIFICATION_TERMS = {
    "appointment",
    "available",
    "call",
    "callback",
    "customer",
    "date",
    "details",
    "follow up",
    "follow-up",
    "help",
    "information",
    "later",
    "meeting",
    "phone",
    "question",
    "schedule",
    "slot",
    "support",
    "talk",
    "time",
    "today",
    "tomorrow",
}

AGENT_PROFILE_HINTS: dict[str, dict[str, Any]] = {
    "credit-card-selling": {
        "keywords": ["credit card", "pre-approved", "annual fee", "fee waiver", "cashback", "reward points", "welcome bonus"],
        "qa_focus": ["permission", "benefits", "fee clarity", "next step"],
        "emotions": ["interested", "curious", "skeptical", "busy", "neutral"],
        "score_weights": {"greeting": 0.10, "discovery": 0.20, "empathy": 0.10, "compliance": 0.15, "clarity": 0.15, "objectionHandling": 0.15, "close": 0.15},
    },
    "debt-collection": {
        "keywords": ["overdue", "outstanding", "minimum due", "past due", "loan", "emi", "payment", "settlement", "hardship"],
        "qa_focus": ["privacy", "tone control", "resolution path", "commitment"],
        "emotions": ["tense", "defensive", "frustrated", "neutral", "cooperative"],
        "score_weights": {"greeting": 0.10, "discovery": 0.10, "empathy": 0.15, "compliance": 0.25, "clarity": 0.10, "objectionHandling": 0.20, "close": 0.10},
    },
    "ecommerce-support": {
        "keywords": ["order", "refund", "return", "replacement", "damaged", "wrong item", "delivery issue", "pickup"],
        "qa_focus": ["ownership", "resolution clarity", "sla", "expectation setting"],
        "emotions": ["frustrated", "annoyed", "relieved", "neutral", "satisfied"],
        "score_weights": {"greeting": 0.10, "discovery": 0.10, "empathy": 0.15, "compliance": 0.10, "clarity": 0.20, "objectionHandling": 0.15, "close": 0.20},
    },
    "kisan-agri-help": {
        "keywords": ["crop", "farmer", "pest", "fertilizer", "livestock", "irrigation", "mandi", "weather", "disease"],
        "qa_focus": ["practical guidance", "safety", "question discipline", "escalation"],
        "emotions": ["worried", "confused", "urgent", "neutral", "relieved"],
        "score_weights": {"greeting": 0.10, "discovery": 0.20, "empathy": 0.15, "compliance": 0.10, "clarity": 0.15, "objectionHandling": 0.10, "close": 0.20},
    },
    "logistics-resolution": {
        "keywords": ["shipment", "delivery attempt", "ndr", "awb", "pod", "consignee", "address correction", "trace"],
        "qa_focus": ["operational precision", "eta realism", "exception handling", "next step"],
        "emotions": ["frustrated", "impatient", "neutral", "relieved"],
        "score_weights": {"greeting": 0.10, "discovery": 0.15, "empathy": 0.10, "compliance": 0.10, "clarity": 0.20, "objectionHandling": 0.15, "close": 0.20},
    },
    "candor-ivf-patient-coordination": {
        "keywords": ["candor ivf", "ivf", "fertility", "surrogacy", "reproductive medicine", "laparoscopic", "gynecology", "maternity", "pediatric", "branch", "doctor", "emi"],
        "qa_focus": ["privacy", "routing accuracy", "clinical caution", "next-step clarity"],
        "emotions": ["anxious", "hopeful", "sensitive", "urgent", "neutral", "reassured"],
        "score_weights": {"greeting": 0.10, "discovery": 0.20, "empathy": 0.15, "compliance": 0.15, "clarity": 0.20, "objectionHandling": 0.10, "close": 0.10},
    },
    "b2b-sdr-cold-call": {
        "keywords": ["crm", "salesforce", "enterprise crm", "pipeline", "prospect", "demo", "meeting", "follow-up", "use case"],
        "qa_focus": ["permission", "relevance", "discovery", "next-step precision"],
        "emotions": ["busy", "neutral", "receptive", "skeptical", "interested", "polite"],
        "score_weights": {"greeting": 0.10, "discovery": 0.25, "empathy": 0.10, "compliance": 0.10, "clarity": 0.15, "objectionHandling": 0.15, "close": 0.15},
    },
    "real-estate-seller-prospecting": {
        "keywords": ["property", "seller", "listing", "valuation", "market update", "owner", "locality", "site visit"],
        "qa_focus": ["local relevance", "motivation discovery", "pressure control", "appointment quality"],
        "emotions": ["curious", "guarded", "busy", "neutral", "interested"],
        "score_weights": {"greeting": 0.10, "discovery": 0.25, "empathy": 0.10, "compliance": 0.10, "clarity": 0.15, "objectionHandling": 0.15, "close": 0.15},
    },
}


def _read_json_file(file_path: Path, fallback: Any) -> Any:
    if not file_path.exists():
        return fallback
    try:
        return json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def _compact_list(items: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in items:
        value = str(item or "").strip()
        if not value:
            continue
        lowered = value.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        cleaned.append(value)
    return cleaned


def _normalize_phrase(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _tokenize_text(value: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9&.+/-]*", str(value or "").lower())


def _keyword_candidates(*values: Any) -> list[str]:
    phrases: list[str] = []
    for value in values:
        if isinstance(value, str):
            text = value.strip()
            if text:
                phrases.append(text)
            phrases.extend(token for token in _tokenize_text(text) if len(token) >= 4)
        elif isinstance(value, list):
            phrases.extend(_keyword_candidates(*value))
        elif isinstance(value, dict):
            for item in value.values():
                phrases.extend(_keyword_candidates(item))
    return _compact_list(phrases)


def _default_weights() -> dict[str, float]:
    return {
        "greeting": 0.10,
        "discovery": 0.15,
        "empathy": 0.15,
        "compliance": 0.15,
        "clarity": 0.15,
        "objectionHandling": 0.15,
        "close": 0.15,
    }


def _default_legacy_profile(item: dict[str, Any]) -> dict[str, Any]:
    name = str(item.get("name") or item.get("id") or "General Call Analysis")
    description = str(item.get("description") or "")
    domain_keywords = _keyword_candidates(
        name,
        description,
        item.get("intentPatterns") or [],
        item.get("topicMap") or {},
        item.get("outcomePatterns") or [],
    )
    return {
        **item,
        "id": str(item.get("id") or "general"),
        "name": name,
        "description": description,
        "source": "legacy_type",
        "category": str(item.get("category") or ""),
        "keywords": {
            "positive": list((item.get("keywords") or {}).get("positive") or GENERIC_POSITIVE),
            "negative": list((item.get("keywords") or {}).get("negative") or GENERIC_NEGATIVE),
            "domain": domain_keywords,
        },
        "analysisGuidance": {
            "qaFocus": ["grounded summary", "outcome accuracy", "balanced scoring"],
            "emotionLabels": ["neutral", "positive", "negative", "mixed"],
            "scoreWeights": _default_weights(),
        },
    }


def _agent_profile_from_json(agent: dict[str, Any]) -> dict[str, Any]:
    agent_id = str(agent.get("id") or "").strip()
    if not agent_id:
        return {}

    hints = AGENT_PROFILE_HINTS.get(agent_id, {})
    description = str(agent.get("description") or "")
    persona_summary = str(agent.get("personaSummary") or "")
    category = str(agent.get("category") or "")

    names = [
        str(agent.get("name") or ""),
        str(agent.get("personaName") or ""),
        str(agent.get("companyName") or ""),
        category,
        description,
        persona_summary,
    ]
    domain_keywords = _compact_list(list(hints.get("keywords") or []) + _keyword_candidates(*names))

    return {
        "id": agent_id,
        "name": str(agent.get("name") or agent_id),
        "description": description,
        "source": "prd_agent",
        "category": category,
        "matchedAgentId": agent_id,
        "matchedAgentName": str(agent.get("name") or agent.get("personaName") or agent_id),
        "companyName": str(agent.get("companyName") or ""),
        "personaName": str(agent.get("personaName") or ""),
        "preferredLanguage": str(agent.get("preferredLanguage") or ""),
        "keywords": {
            "positive": list(GENERIC_POSITIVE),
            "negative": list(GENERIC_NEGATIVE),
            "domain": domain_keywords,
        },
        "analysisGuidance": {
            "companyName": str(agent.get("companyName") or ""),
            "personaName": str(agent.get("personaName") or ""),
            "personaSummary": persona_summary,
            "category": category,
            "qaFocus": list(hints.get("qa_focus") or []),
            "emotionLabels": list(hints.get("emotions") or ["neutral", "busy", "interested", "frustrated"]),
            "scoreWeights": dict(hints.get("score_weights") or _default_weights()),
        },
    }


@lru_cache(maxsize=8)
def load_analysis_profiles(legacy_types_path: str, prd_agents_path: str) -> list[dict[str, Any]]:
    legacy_payload = _read_json_file(Path(legacy_types_path), [])
    legacy_profiles = [_default_legacy_profile(item) for item in legacy_payload if isinstance(item, dict)]

    prd_agents = _read_json_file(Path(prd_agents_path), [])
    agent_profiles = [_agent_profile_from_json(item) for item in prd_agents if isinstance(item, dict)]
    agent_profiles = [item for item in agent_profiles if item]

    seen_ids = {str(item.get("id")) for item in agent_profiles}
    merged = list(agent_profiles)
    for item in legacy_profiles:
        if str(item.get("id")) in seen_ids:
            continue
        merged.append(item)
    return merged


def _find_agent_profile(
    profiles: list[dict[str, Any]],
    *,
    agent_id: str | None = None,
    agent_name: str | None = None,
) -> dict[str, Any] | None:
    needles = {_normalize_phrase(agent_id or ""), _normalize_phrase(agent_name or "")}
    needles.discard("")
    if not needles:
        return None

    for item in profiles:
        if item.get("source") != "prd_agent":
            continue
        candidates = {
            _normalize_phrase(item.get("id") or ""),
            _normalize_phrase(item.get("name") or ""),
            _normalize_phrase(item.get("matchedAgentName") or ""),
            _normalize_phrase(item.get("personaName") or ""),
            _normalize_phrase(item.get("companyName") or ""),
        }
        if needles & candidates:
            return item
    return None


def _keyword_weight(keyword: str) -> float:
    normalized = _normalize_phrase(keyword)
    if not normalized:
        return 0.0
    if normalized in GENERIC_CLASSIFICATION_TERMS:
        return 0.15
    if len(normalized) <= 3:
        return 0.1
    if len(normalized.split()) >= 2:
        return 2.0
    return 1.0


def _score_profile(profile: dict[str, Any], transcript_text: str) -> float:
    lowered = _normalize_phrase(transcript_text)
    if not lowered:
        return 0.0

    score = 0.0
    direct_names = [
        profile.get("id"),
        profile.get("name"),
        profile.get("matchedAgentName"),
        profile.get("personaName"),
        profile.get("companyName"),
    ]
    for phrase in _compact_list([str(item or "") for item in direct_names]):
        normalized = _normalize_phrase(phrase)
        if normalized and normalized in lowered:
            score += 5.0

    for keyword in ((profile.get("keywords") or {}).get("domain") or []):
        normalized = _normalize_phrase(keyword)
        if normalized and normalized in lowered:
            score += _keyword_weight(normalized) * 2.0

    return round(score, 2)


def _profile_info(profile: dict[str, Any], *, auto_detected: bool, score: float) -> ClassificationInfo:
    return ClassificationInfo(
        id=str(profile.get("id") or "general"),
        name=str(profile.get("name") or "General Call Analysis"),
        description=str(profile.get("description") or "Default broad analysis for any phone call."),
        autoDetected=auto_detected,
        detectionScore=round(score, 2),
        source=str(profile.get("source") or "legacy_type"),
        category=str(profile.get("category") or ""),
        matchedAgentId=profile.get("matchedAgentId"),
        matchedAgentName=profile.get("matchedAgentName"),
    )


def resolve_classification(
    requested_id: str | None,
    transcript_text: str,
    profiles: list[dict[str, Any]],
    *,
    agent_id: str | None = None,
    agent_name: str | None = None,
) -> tuple[ClassificationInfo, dict[str, Any]]:
    by_id = {str(item.get("id")): item for item in profiles}
    general = by_id.get("general") or _default_legacy_profile(
        {
            "id": "general",
            "name": "General Call Analysis",
            "description": "Default broad analysis for any phone call.",
        }
    )

    exact_agent = _find_agent_profile(profiles, agent_id=agent_id, agent_name=agent_name)
    if exact_agent:
        return _profile_info(exact_agent, auto_detected=False, score=100.0), exact_agent

    if requested_id and requested_id in by_id:
        profile = by_id[requested_id]
        return _profile_info(profile, auto_detected=False, score=100.0), profile

    best_item = general
    best_score = 0.0
    best_agent_item: dict[str, Any] | None = None
    best_agent_score = 0.0
    cleaned = transcript_text.strip()
    if cleaned:
        for item in profiles:
            if str(item.get("id")) == "general":
                continue
            score = _score_profile(item, cleaned)
            if score > best_score:
                best_score = score
                best_item = item
            if item.get("source") == "prd_agent" and score > best_agent_score:
                best_agent_score = score
                best_agent_item = item

    if (
        best_item.get("source") != "prd_agent"
        and best_agent_item is not None
        and best_agent_score >= 4.0
        and best_agent_score >= best_score * 0.5
    ):
        best_item = best_agent_item
        best_score = best_agent_score

    minimum_score = 4.0 if best_item.get("source") == "prd_agent" else 3.0
    if best_score < minimum_score:
        best_item = general

    return _profile_info(best_item, auto_detected=True, score=best_score), best_item
