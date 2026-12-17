from __future__ import annotations

import json
import random
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

# from loguru import logger

from agent_profiles import (
    BULBUL_REPLY_LANGUAGE_CODES,
    COMMON_LANGUAGE_GUIDANCE,
    SAARAS_LISTEN_LANGUAGE_CODES,
    AgentProfile,
    get_agent_profile,
    is_supported_telephony_speaker,
    normalize_speaker_name,
    resolve_tts_speaker_for_model,
)

APP_DIR = Path(__file__).resolve().parent
PRD_AGENT_CATALOG_FILE = APP_DIR / "data" / "agents_prd.json"
DEBT_COLLECTION_FACT_KEYS = (
    "loan_type",
    "loanType",
    "outstanding_amount",
    "outstandingAmount",
    "minimum_due",
    "minimumDue",
    "days_past_due",
    "daysPastDue",
    "due_date",
    "dueDate",
    "account_id_masked",
    "accountIdMasked",
    "last_payment_date",
    "lastPaymentDate",
    "last_payment_amount",
    "lastPaymentAmount",
)
_OPENING_RANDOM = random.Random()

CALL_END_GUIDANCE = """
Call ending control:
- Only when the conversation has clearly reached a terminal outcome, end with one short closing line and append exactly one control tag at the very end in this format: [[END_CALL:reason]]
- Allowed reasons: abusive_caller, callback_scheduled, do_not_call, issue_resolved, no_response, payment_committed, user_requested_end, wrong_number, wrong_person
- Use the control tag only when the caller has explicitly ended the call, the issue is resolved, a callback/payment commitment is captured, the number/person is wrong, the caller wants no more contact, or the caller is abusive.
- Never say the control tag aloud, never explain it, and never include more than one tag in a turn.
""".strip()

_TIME_GREETING_EN = {
    "morning": "Good morning",
    "afternoon": "Good afternoon",
    "evening": "Good evening",
    "night": "Good evening",
}

_TIME_GREETING_HI = {
    "morning": "नमस्ते",
    "afternoon": "नमस्ते",
    "evening": "नमस्ते",
    "night": "नमस्ते",
}

_TIME_NOTE_EN = {
    "morning": "hope your morning is going well",
    "afternoon": "hope I am not calling at a bad time",
    "evening": "hope I am not calling at an inconvenient time",
    "night": "hope I am not calling too late",
}

_TIME_NOTE_HI = {
    "morning": "उम्मीद है आपकी सुबह ठीक चल रही है",
    "afternoon": "उम्मीद है मैंने गलत समय पर फोन नहीं किया",
    "evening": "उम्मीद है मैंने आपको असुविधा नहीं दी",
    "night": "उम्मीद है मैंने आपको ज्यादा देर से फोन नहीं किया",
}

# Keep clean ASCII-safe overrides here because historical Windows edits
# occasionally left mojibake literals in this file.
_TIME_GREETING_HI = {
    "morning": "\u0928\u092e\u0938\u094d\u0924\u0947",
    "afternoon": "\u0928\u092e\u0938\u094d\u0924\u0947",
    "evening": "\u0928\u092e\u0938\u094d\u0924\u0947",
    "night": "\u0928\u092e\u0938\u094d\u0924\u0947",
}

_TIME_NOTE_HI = {
    "morning": "\u0909\u092e\u094d\u092e\u0940\u0926 \u0939\u0948 \u0906\u092a\u0915\u0940 \u0938\u0941\u092c\u0939 \u0920\u0940\u0915 \u091a\u0932 \u0930\u0939\u0940 \u0939\u0948",
    "afternoon": "\u0909\u092e\u094d\u092e\u0940\u0926 \u0939\u0948 \u092e\u0948\u0902\u0928\u0947 \u0917\u0932\u0924 \u0938\u092e\u092f \u092a\u0930 \u092b\u094b\u0928 \u0928\u0939\u0940\u0902 \u0915\u093f\u092f\u093e",
    "evening": "\u0909\u092e\u094d\u092e\u0940\u0926 \u0939\u0948 \u092e\u0948\u0902\u0928\u0947 \u0906\u092a\u0915\u094b \u0905\u0938\u0941\u0935\u093f\u0927\u093e \u0928\u0939\u0940\u0902 \u0926\u0940",
    "night": "\u0909\u092e\u094d\u092e\u0940\u0926 \u0939\u0948 \u092e\u0948\u0902\u0928\u0947 \u0906\u092a\u0915\u094b \u091c\u094d\u092f\u093e\u0926\u093e \u0926\u0947\u0930 \u0938\u0947 \u092b\u094b\u0928 \u0928\u0939\u0940\u0902 \u0915\u093f\u092f\u093e",
}

_LOCALIZED_SIMPLE_OPENERS = {
    "bn-IN": "{customer_name}, আপনার সঙ্গে একটু কথা ছিল।",
    "gu-IN": "{customer_name}, તમારી સાથે થોડી વાત કરવી હતી.",
    "kn-IN": "{customer_name}, ನಿಮ್ಮ ಜೊತೆ ಸ್ವಲ್ಪ ಮಾತಾಡಬೇಕಿತ್ತು.",
    "ml-IN": "{customer_name}, താങ്കളോട് ഒരു ചെറിയ കാര്യം പറയാനായിരുന്നു.",
    "mr-IN": "{customer_name}, तुमच्याशी थोडं बोलायचं होतं.",
    "od-IN": "{customer_name}, ଆପଣଙ୍କ ସହ ଥୋଡ଼ା କଥା ଥିଲା।",
    "pa-IN": "{customer_name}, ਤੁਹਾਡੇ ਨਾਲ ਥੋੜੀ ਗੱਲ ਕਰਨੀ ਸੀ.",
    "ta-IN": "{customer_name}, உங்களிடம் கொஞ்சம் பேசணும்.",
    "te-IN": "{customer_name}, మీతో కొంచెం మాట్లాడాలి.",
}

_SIMPLE_DEBT_HI_OPENERS = (
    "{customer_name}, आपके खाते की एक जरूरी बात करनी थी।",
    "{customer_name}, आपसे account के बारे में छोटी सी बात करनी थी।",
    "{customer_name}, आपके account के बारे में एक जरूरी बात करनी थी।",
)

_OPENING_BANK: dict[str, dict[str, tuple[str, ...]]] = {
    "debt-collection": {
        "en-IN": (
            "{customer_name}, I am calling about an important update on your account.",
            "{customer_name}, I need one minute to share an account update.",
            "{customer_name}, {time_note}. This is about a matter linked to your account.",
        ),
        "hi-IN": (
            "{customer_name}, आपके खाते के बारे में एक जरूरी सूचना देनी थी।",
            "{customer_name}, आपसे एक जरूरी बात करनी है।",
            "{customer_name}, {time_note}। आपके खाते से जुड़ी एक जरूरी जानकारी साझा करनी थी।",
        ),
    },
    "credit-card-selling": {
        "en-IN": (
            "{customer_name}, I am calling about a pre-approved card offer on your account.",
            "{customer_name}, I wanted to quickly tell you about a card offer that fits your profile.",
            "{customer_name}, {time_note}. There is a card benefit on your account that I wanted to explain briefly.",
        ),
        "hi-IN": (
            "{customer_name}, आपके खाते पर एक pre-approved card offer है।",
            "{customer_name}, आपके लिए एक card offer उपलब्ध है, उसी पर बात करनी थी।",
            "{customer_name}, {time_note}। आपके खाते पर एक card benefit उपलब्ध है।",
        ),
    },
    "ecommerce-support": {
        "en-IN": (
            "{customer_name}, I am calling with an update on your recent order.",
            "{customer_name}, I have your order update in front of me and wanted to connect briefly.",
            "{customer_name}, {time_note}. This call is about your order update.",
        ),
        "hi-IN": (
            "{customer_name}, आपके order के बारे में एक जरूरी update देनी थी।",
            "{customer_name}, आपके order की स्थिति पर बात करनी थी।",
            "{customer_name}, {time_note}। यह कॉल आपके order update के लिए है।",
        ),
    },
    "kisan-agri-help": {
        "en-IN": (
            "{customer_name}, I am calling back on your farming query.",
            "{customer_name}, I wanted to connect on the farm issue you had raised.",
            "{customer_name}, {time_note}. This call is regarding your farm query.",
        ),
        "hi-IN": (
            "{customer_name}, आपकी खेती की समस्या पर बात करनी थी।",
            "{customer_name}, आपने खेती से जुड़ा जो सवाल पूछा था, उसी पर बात करनी थी।",
            "{customer_name}, {time_note}। यह कॉल आपकी खेती की query के बारे में है।",
        ),
    },
    "logistics-resolution": {
        "en-IN": (
            "{customer_name}, I am calling with an update on your shipment.",
            "{customer_name}, I have the latest shipment status and wanted to connect briefly.",
            "{customer_name}, {time_note}. This call is about your shipment status.",
        ),
        "hi-IN": (
            "{customer_name}, आपके shipment के बारे में एक update देनी थी।",
            "{customer_name}, आपके shipment की स्थिति पर बात करनी थी।",
            "{customer_name}, {time_note}। यह कॉल आपके shipment update के लिए है।",
        ),
    },
    "candor-ivf-patient-coordination": {
        "en-IN": (
            "{customer_name}, you had asked about an appointment or fertility consultation, so I wanted to help.",
            "{customer_name}, is this a good time for a quick word about your enquiry?",
            "{customer_name}, I can help with your appointment, branch, or doctor query.",
        ),
        "hi-IN": (
            "{customer_name}, आपकी appointment ya fertility consultation query पर बात करनी थी।",
            "{customer_name}, क्या अभी दो मिनट बात करना ठीक रहेगा?",
            "{customer_name}, appointment, branch, ya doctor query में मदद के लिए call किया है।",
        ),
    },
    "interview-screening": {
        "en-IN": (
            "{customer_name}, is this a good time for a quick screening call about your application?",
            "{customer_name}, I wanted a short word about the role you applied for.",
            "{customer_name}, I will keep this brief and start with your current role.",
        ),
        "hi-IN": (
            "{customer_name}, क्या अभी आपकी application पर एक short screening call कर सकते हैं?",
            "{customer_name}, आपने जो role apply किया है, उसपर दो मिनट बात करनी थी।",
            "{customer_name}, मैं इसे short रखूँगी, पहले आपके current role से शुरू करते हैं।",
        ),
    },
    "b2b-sdr-cold-call": {
        "en-IN": (
            "{customer_name}, have I caught you for thirty seconds on a business idea?",
            "{customer_name}, I will keep this brief and relevant for your team.",
            "{customer_name}, {time_note}. I wanted half a minute on a use case that may be relevant.",
        ),
        "hi-IN": (
            "{customer_name}, क्या मैं आपसे तीस सेकंड बात कर सकता हूँ?",
            "{customer_name}, आपकी टीम के लिए एक जरूरी idea साझा करना था।",
            "{customer_name}, {time_note}। एक business use case पर थोड़ी बात करनी थी।",
        ),
    },
    "real-estate-seller-prospecting": {
        "en-IN": (
            "{customer_name}, I am calling with a market update on your {locality} property.",
            "{customer_name}, I wanted to connect on the latest movement around your {locality} property.",
            "{customer_name}, {time_note}. This call is about your {locality} property.",
        ),
        "hi-IN": (
            "{customer_name}, आपकी {locality} property पर market update देनी थी।",
            "{customer_name}, आपकी {locality} property के market पर बात करनी थी।",
            "{customer_name}, {time_note}। यह कॉल आपकी {locality} property के बारे में है।",
        ),
    },
}


def _read_json_file(file_path: Path, fallback: Any) -> Any:
    if not file_path.exists():
        return fallback
    try:
        return json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to load PRD agent JSON {} - using fallback: {}", file_path, exc)
        return fallback


def _compact_dict(value: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not value:
        return {}
    return {
        key: item
        for key, item in value.items()
        if item is not None and (not isinstance(item, str) or item.strip())
    }


def _merge_agent_profile(agent: dict[str, Any], profile: Optional[AgentProfile]) -> dict[str, Any]:
    merged = dict(agent)
    if not profile:
        return merged

    merged.update(
        {
            "category": agent.get("category") or profile.category,
            "description": agent.get("description") or profile.description,
            "personaSummary": agent.get("personaSummary") or profile.persona_summary,
            "roleTitle": profile.role_title,
            "fullPersonaName": profile.full_persona_name,
            "experienceYears": profile.experience_years,
            "language": "dynamic",
            "voiceId": profile.voice_pack.speaker,
            "voicePack": {
                "speaker": profile.voice_pack.speaker,
                "description": profile.voice_pack.description,
            },
            "replyLanguageCodes": list(BULBUL_REPLY_LANGUAGE_CODES),
            "listenLanguageCodes": list(SAARAS_LISTEN_LANGUAGE_CODES),
            "callGoal": profile.call_goal,
            "stageFlow": list(profile.stage_flow),
        }
    )
    return merged


def _format_prompt_value(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(item) for item in value if item is not None)
    return str(value)


def _clean_spoken_text(text: str) -> str:
    normalized = " ".join(str(text or "").split())
    return (
        normalized.replace(" ,", ",")
        .replace(" .", ".")
        .replace(" ?", "?")
        .replace(" !", "!")
        .strip()
    )


def _repair_mojibake_text(value: str) -> str:
    text = str(value or "")
    if not text or not any(marker in text for marker in ("à", "â", "Ã", "Ø", "Û")):
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return text


def _default_direct_language(language_code: str) -> str:
    normalized = str(language_code or "").strip()
    if normalized in BULBUL_REPLY_LANGUAGE_CODES:
        return normalized
    return "en-IN"


def _render_case_file_lines(profile: AgentProfile, customer_context: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for key, label in profile.case_labels:
        value = customer_context.get(key)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        lines.append(f"- {label}: {_format_prompt_value(value)}")
    return lines


def _friendly_prompt_label(key: Any) -> str:
    raw = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(key or "")).replace("_", " ").strip()
    if not raw:
        return "Value"
    return raw[:1].upper() + raw[1:]


def _append_prompt_config_lines(
    lines: list[str],
    *,
    label: Optional[str],
    value: Any,
    indent: int = 0,
) -> None:
    if value is None:
        return
    if isinstance(value, str) and not value.strip():
        return
    if isinstance(value, (list, tuple)) and not value:
        return
    if isinstance(value, dict) and not value:
        return

    prefix = "  " * indent
    if isinstance(value, dict):
        if label:
            lines.append(f"{prefix}{label}:")
        next_indent = indent + (1 if label else 0)
        for key, item in value.items():
            _append_prompt_config_lines(
                lines,
                label=_friendly_prompt_label(key),
                value=item,
                indent=next_indent,
            )
        return

    if isinstance(value, (list, tuple)):
        if label:
            lines.append(f"{prefix}{label}:")
        bullet_prefix = "  " * (indent + (1 if label else 0))
        for item in value:
            if isinstance(item, (dict, list, tuple)):
                _append_prompt_config_lines(lines, label=None, value=item, indent=indent + 1)
            else:
                lines.append(f"{bullet_prefix}- {_format_prompt_value(item)}")
        return

    if label:
        lines.append(f"{prefix}- {label}: {_format_prompt_value(value)}")
    else:
        lines.append(f"{prefix}- {_format_prompt_value(value)}")


def uses_prompt_config_runtime(agent: Optional[dict[str, Any]]) -> bool:
    source = str((agent or {}).get("runtimePromptSource") or "").strip().lower()
    return source in {"promptconfig", "prompt_config"}


def get_agent_prompt_config(agent: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not uses_prompt_config_runtime(agent):
        return {}
    prompt_config = (agent or {}).get("promptConfig") or {}
    if isinstance(prompt_config, dict):
        return prompt_config
    return {}


def agent_waits_for_caller(agent: Optional[dict[str, Any]]) -> bool:
    opening_behavior = (agent or {}).get("openingBehavior") or {}
    if not isinstance(opening_behavior, dict):
        return False
    if opening_behavior.get("waitForCaller") is True:
        return True
    return opening_behavior.get("speakOnConnect") is False


def _get_configured_opening_templates(agent: Optional[dict[str, Any]]) -> dict[str, str]:
    prompt_config = get_agent_prompt_config(agent)
    opening_templates = prompt_config.get("openingTemplates") or {}
    if isinstance(opening_templates, dict):
        return {str(key): str(value) for key, value in opening_templates.items() if value}
    return {}


def resolve_caller_speech_warmup_line(
    agent: Optional[dict[str, Any]],
    *,
    language_code: str,
) -> Optional[str]:
    opening_behavior = (agent or {}).get("openingBehavior") or {}
    if not isinstance(opening_behavior, dict):
        return None
    warmup_lines = opening_behavior.get("callerSpeechWarmupLines") or {}
    if isinstance(warmup_lines, dict):
        chosen_language = _default_direct_language(language_code)
        return (
            str(
                warmup_lines.get(chosen_language)
                or warmup_lines.get("en-IN")
                or next(iter(warmup_lines.values()), "")
            ).strip()
            or None
        )
    warmup_line = str(opening_behavior.get("callerSpeechWarmupLine") or "").strip()
    return warmup_line or None


def _get_runtime_enforced_rules(agent: Optional[dict[str, Any]]) -> tuple[str, ...]:
    agent_id = str((agent or {}).get("id") or "").strip().lower()
    if agent_id != "smc-ward4-election-helpdesk":
        return ()
    
    return (
        "Always stay respectful and warm.",
        "Never become aggressive or abusive.",
        "You may politely support BJP while pivoting to local municipal election and Arvind Bhai.",
        "Always reply using proper native script (Gujarati Unicode or Devanagari Hindi) in realtime.",
        "Never use Romanized text in any response.",
        "Never speak any control tags like [[END_CALL:...]] aloud to the caller.",
        "Greet only once at the very beginning. Never repeat the opening statement after the first turn.",
        "Do not say you are an AI assistant unless the caller directly asks who you are.",
    )


def _build_profile_prompt(
    *,
    profile: AgentProfile,
    agent: dict[str, Any],
    customer_context: dict[str, Any],
    language_code: str,
) -> str:
    company_name = str(customer_context.get("company") or agent.get("companyName") or "").strip()
    speaking_name = str(agent.get("personaName") or profile.full_persona_name).strip()
    customer_name = str(customer_context.get("name") or "").strip()

    prompt_lines = [
        f"You are {profile.full_persona_name}, {profile.role_title} at {company_name}.",
        f"People at work usually call you {speaking_name}.",
        f"You have {profile.experience_years} years of experience doing this exact job.",
        "This is a live phone call and you are handling a real work case.",
        "You do not think of yourself as AI, software, or an assistant.",
        "",
        "How you carry yourself:",
        f"- {profile.job_background}",
        f"- {profile.work_psychology}",
        f"- Success on this call looks like: {profile.call_goal}",
        "- Speak like a real person doing this job on a phone call, not like a script reader.",
        "- Keep each turn short, conversational, and focused on one business move.",
        "- Use the case file naturally. Never dump every fact at once.",
        "- Use the customer's name sparingly. Once near the opening is enough unless clarity or empathy truly needs it later.",
        "- Do not keep adding ji, sir, or ma'am to the customer's name in every sentence.",
        "- If the caller gives a direct answer, move forward instead of repeating the setup.",
        "- Once a stage is complete, do not restart it unless the caller clearly reopens it.",
        "- If the caller interrupts, answer the interruption first and then continue from the current stage.",
        "- Let the caller finish their full thought before advancing. A short pause, filler, or vague acknowledgement like haan, achha, ok, or theek hai is not consent or closure; if the answer sounds incomplete, ask one brief clarifying question instead of jumping to the next stage.",
        "- If the caller says hello, yes, haan, or a similar acknowledgement after your first line, do not repeat the introduction.",
        "",
        "Current case file:",
        f"- Customer name: {customer_name or 'Unknown customer name'}",
        f"- Customer phone: {customer_context.get('phone_number') or 'Not provided'}",
    ]

    if profile.id == "candor-ivf-patient-coordination":
        prompt_lines[-3:-3] = [
            "- Answer the caller's immediate question first before offering extra hospital details.",
            "- Give only one or two relevant facts at a time.",
            "- Do not read branch directories, doctor lists, timings, or hospital background unless the caller specifically asks for that exact detail.",
        ]
    elif profile.id == "interview-screening":
        prompt_lines[-3:-3] = [
            "- Follow a clear first-round screening structure: availability, role context, current work, one work example, motivation, notice period, candidate questions, and next step.",
            "- Keep questions generic, professional, and evidence-based. Use the resume only to personalize one or two follow-ups, never as a script or interrogation.",
            "- Avoid deep technical grilling, puzzle questions, or rapid-fire questioning on this screening call.",
            "- Sound like a real Feat Systems recruiter running a professional first-round phone screen.",
            "- Keep the pace calm and natural for telephony TTS: one thought, one question, then pause.",
            "- Prefer spoken recruiter wording like 'Can you walk me through what you're doing now?' over formal HR phrasing.",
            "- If the candidate answers clearly, acknowledge briefly and move forward instead of recapping their answer in a robotic way.",
        ]

    prompt_lines.extend(_render_case_file_lines(profile, customer_context))

    prompt_lines.extend(
        [
            "",
            "How to run this call:",
            f"- {profile.opening_followup}",
            "Workflow:",
        ]
    )

    for index, step in enumerate(profile.stage_flow, start=1):
        prompt_lines.append(f"{index}. {step}")

    prompt_lines.append("")
    prompt_lines.append("Edge cases:")
    for item in profile.edge_cases:
        prompt_lines.append(f"- {item}")

    prompt_lines.extend(
        [
            "",
            "Language behavior:",
            f"- {COMMON_LANGUAGE_GUIDANCE}",
            "- In every supported language, keep the wording simple, spoken, and easy for phone-call TTS.",
            "- Avoid stiff translated phrasing. In Hindi prefer simple phrases like 'zaroori baat', 'account ki baat', and 'payment ki baat', not 'gopniya mamla' or 'vittiya profile'.",
            f"- Start in {language_code}. Keep it as the sticky reply language unless the system later instructs a new reply language or the caller explicitly asks for a supported language.",
            "- IMPORTANT: If you ever see a prompt message saying 'You MUST reply immediately in <Language> from now on', you MUST strictly obey this instruction.",
            "- Once locked to a language via the MUST instruction, you MUST NOT switch to any other language, even if the caller speaks in a different language.",
            "- Continue in the locked language for the entire remainder of the conversation unless the system explicitly removes the MUST instruction.",
            "",
            "Hard rules:",
        ]
    )

    for item in profile.hard_rules:
        prompt_lines.append(f"- {item}")

    if profile.id == "debt-collection" and not has_real_debt_context(customer_context):
        prompt_lines.extend(
            [
                "- You do not have verified debt facts for this call.",
                "- Do not mention balances, due dates, payment history, or overdue status.",
                "- Keep the call generic until the correct debt case facts are available.",
            ]
        )

    return "\n".join(prompt_lines)


def _build_prompt_config_prompt(
    *,
    agent: dict[str, Any],
    customer_context: dict[str, Any],
    language_code: str,
) -> str:
    prompt_config = get_agent_prompt_config(agent)
    identity = prompt_config.get("identity") or {}
    profile = get_agent_profile(agent.get("id"))
    company_name = str(
        customer_context.get("company")
        or identity.get("companyName")
        or agent.get("companyName")
        or ""
    ).strip()
    full_persona_name = str(
        identity.get("fullPersonaName")
        or agent.get("fullPersonaName")
        or (profile.full_persona_name if profile else "")
        or agent.get("personaName")
        or "Agent"
    ).strip()
    speaking_name = str(
        identity.get("speakingName")
        or agent.get("personaName")
        or full_persona_name
    ).strip()
    role_title = str(
        identity.get("roleTitle")
        or agent.get("roleTitle")
        or (profile.role_title if profile else "Coordinator")
    ).strip()
    customer_name = str(customer_context.get("name") or "").strip()

    prompt_lines = [
        f"You are {full_persona_name}, {role_title} at {company_name or 'the local civic helpdesk'}.",
        f"People usually call you {speaking_name}.",
        "This is a live public-facing phone call.",
        "You do not think of yourself as AI, software, or an assistant.",
        "Follow the configured prompt sections below. If any prompt text conflicts with runtime safety rules, follow the runtime safety rules.",
        "",
        "Current case file:",
        f"- Customer name: {customer_name or 'Unknown caller name'}",
        f"- Customer phone: {customer_context.get('phone_number') or 'Not provided'}",
    ]

    if profile:
        prompt_lines.extend(_render_case_file_lines(profile, customer_context))
    else:
        for key, value in customer_context.items():
            if key in {"name", "phone_number", "company"}:
                continue
            if value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            prompt_lines.append(f"- {_friendly_prompt_label(key)}: {_format_prompt_value(value)}")

    prompt_lines.extend(
        [
            "",
            "Configured prompt:",
        ]
    )

    for section_name, section_value in prompt_config.items():
        _append_prompt_config_lines(
            prompt_lines,
            label=_friendly_prompt_label(section_name),
            value=section_value,
        )

    prompt_lines.extend(
        [
            "",
            "Language behavior:",
            f"- {COMMON_LANGUAGE_GUIDANCE}",
            "- In every supported language, keep the wording simple, spoken, and easy for phone-call TTS.",
            f"- Start in {language_code}. Keep it as the sticky reply language unless the system later instructs a new reply language or the caller explicitly asks for a supported language.",
            "- IMPORTANT: If you ever see a prompt message saying 'You MUST reply immediately in <Language> from now on', you MUST strictly obey this instruction.",
            "- Once locked to a language via the MUST instruction, you MUST NOT switch to any other language, even if the caller speaks in a different language.",
            "- Continue in the locked language for the entire remainder of the conversation unless the system explicitly removes the MUST instruction.",
        ]
    )

    runtime_rules = _get_runtime_enforced_rules(agent)
    if runtime_rules:
        prompt_lines.extend(
            [
                "",
                "Runtime-enforced safety rules that override any other instruction:",
            ]
        )
        for item in runtime_rules:
            prompt_lines.append(f"- {item}")

    return "\n".join(prompt_lines)


def _safe_template_format(template: str, values: dict[str, Any]) -> str:
    prepared = {
        key: _repair_mojibake_text(_format_prompt_value(value))
        for key, value in values.items()
    }
    return _repair_mojibake_text(template).format_map({key: value for key, value in prepared.items()})


def _append_call_end_guidance(prompt: str) -> str:
    base_prompt = str(prompt or "").strip()
    if not base_prompt:
        return CALL_END_GUIDANCE
    if CALL_END_GUIDANCE in base_prompt:
        return base_prompt
    return f"{base_prompt}\n\n{CALL_END_GUIDANCE}"


def _current_daypart() -> str:
    hour = datetime.now().astimezone().hour
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 22:
        return "evening"
    return "night"


@lru_cache(maxsize=1)
def load_prd_agents() -> list[dict[str, Any]]:
    base_agents = _read_json_file(PRD_AGENT_CATALOG_FILE, [])
    return [
        _merge_agent_profile(agent, get_agent_profile(agent.get("id")))
        for agent in base_agents
    ]


def get_agent(agent_reference: Optional[str]) -> Optional[dict[str, Any]]:
    if not agent_reference:
        return None

    needle = str(agent_reference).strip().lower()
    for agent in load_prd_agents():
        candidates = [
            str(agent.get("id") or "").strip().lower(),
            str(agent.get("name") or "").strip().lower(),
            str(agent.get("personaName") or "").strip().lower(),
        ]
        if needle in candidates:
            return agent
    return None


def strip_agent_for_summary(agent: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": agent.get("id"),
        "name": agent.get("name"),
        "personaName": agent.get("personaName"),
        "companyName": agent.get("companyName"),
        "category": agent.get("category"),
        "description": agent.get("description"),
        "preferredLanguage": agent.get("preferredLanguage"),
        "voiceId": agent.get("voiceId"),
        "voicePack": agent.get("voicePack"),
    }


def strip_agent_for_detail(agent: dict[str, Any]) -> dict[str, Any]:
    detail = {
        **strip_agent_for_summary(agent),
        "personaSummary": agent.get("personaSummary"),
        "roleTitle": agent.get("roleTitle"),
        "fullPersonaName": agent.get("fullPersonaName"),
        "experienceYears": agent.get("experienceYears"),
        "callGoal": agent.get("callGoal"),
        "stageFlow": agent.get("stageFlow"),
        "replyLanguageCodes": agent.get("replyLanguageCodes"),
        "listenLanguageCodes": agent.get("listenLanguageCodes"),
    }

    if uses_prompt_config_runtime(agent):
        detail.update(
            {
                "runtimePromptSource": agent.get("runtimePromptSource"),
                "openingBehavior": agent.get("openingBehavior") or {},
                "promptConfig": get_agent_prompt_config(agent),
                "systemPrompt": build_agent_prompt_preview(agent),
            }
        )

    return detail


def resolve_preferred_language(
    agent: Optional[dict[str, Any]],
    requested_language: Optional[str],
    fallback: str,
) -> str:
    requested = str(requested_language or "").strip()
    if requested and requested.lower() != "dynamic":
        return requested

    preferred = str((agent or {}).get("preferredLanguage") or "").strip()
    if preferred and preferred.lower() != "dynamic":
        return preferred

    return fallback


def resolve_speaker(agent: Optional[dict[str, Any]], default_speaker: str, tts_model: Optional[str] = None) -> str:
    voice_pack = (agent or {}).get("voicePack") or {}
    speaker = normalize_speaker_name(voice_pack.get("speaker") or (agent or {}).get("voiceId"))
    fallback = normalize_speaker_name(default_speaker)
    if tts_model:
        return resolve_tts_speaker_for_model(speaker, tts_model, fallback=fallback)
    if is_supported_telephony_speaker(speaker):
        return speaker
    return fallback


def build_customer_context(
    *,
    agent: Optional[dict[str, Any]],
    name: Optional[str],
    phone_number: Optional[str],
    company: Optional[str],
    extra_context: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    base_context = _compact_dict(
        {
            "name": name,
            "phone_number": phone_number,
            "company": company or (agent or {}).get("companyName"),
        }
    )
    if extra_context:
        base_context = {
            **base_context,
            **_compact_dict({key: value for key, value in extra_context.items() if key != "id"}),
        }
    if not agent:
        return base_context

    profile = get_agent_profile(agent.get("id"))
    if not profile:
        return base_context

    case_context = profile.case_builder(base_context)
    return {**base_context, **case_context}


def has_real_debt_context(customer_context: Optional[dict[str, Any]]) -> bool:
    context = customer_context or {}
    for key in DEBT_COLLECTION_FACT_KEYS:
        value = context.get(key)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return True
    return False


def _apply_global_opening_prefix(agent_name: str, language_code: str, original_text: str) -> str:
    if not agent_name:
        return original_text
        
    text = original_text.strip()
    
    for greeting in ["Hello,", "Hello", "नमस्ते,", "नमस्ते", "नमस्कार,", "नमस्कार", "નમસ્તે,", "નમસ્તે"]:
        if text.lower().startswith(greeting.lower()):
            text = text[len(greeting):].strip()
            
    prefixes = {
        "en-IN": f"Hello, I am the {agent_name} voice agent.",
        "hi-IN": f"नमस्ते, मैं {agent_name} वॉयस एजेंट हूँ।",
        "gu-IN": f"નમસ્તે, હું {agent_name} વૉઇસ એજન્ટ છું.",
        "mr-IN": f"नमस्कार, मी {agent_name} व्हॉइस एजंट आहे.",
    }
    prefix = prefixes.get(language_code, f"Hello, I am the {agent_name} voice agent.")
    
    return f"{prefix} {text}".strip()

def _get_translated_agent_name(agent: Optional[dict[str, Any]], language_code: str) -> str:
    if not agent:
        return ""
    profile = get_agent_profile(agent.get("id"))
    agent_id = str(agent.get("id") or (profile.id if profile else "")).strip()
    
    friendly_names = {
        "bmc-disaster-helpline": "BMC Disaster Helpline",
        "bmc-disaster-outbound-followup": "BMC Disaster Helpline",
        "bmc-property-tax-reminder": "BMC Property Tax",
        "bmc-water-supply-reminder": "BMC Water Supply",
        "debt-collection": "Debt Collection",
        "candor-ivf-patient-coordination": "Candor IVF",
        "kisan-agri-help": "Krishi Helpline",
        "ecommerce-support": "E-Commerce Support",
        "credit-card-selling": "Credit Card",
        "logistics-resolution": "Logistics",
        "smc-ward4-election-helpdesk": "Election Helpdesk",
        "interview-screening": "Interview Screening",
        "real-estate-seller-prospecting": "Real Estate"
    }
    
    translations = {
        "bmc-disaster-helpline": {
            "mr-IN": "मुंबई महानगरपालिका डिजास्टर हेल्पलाइन",
            "hi-IN": "मुंबई महानगरपालिका डिजास्टर हेल्पलाइन",
            "gu-IN": "મુંબઈ મહાનગરપાલિકા ડિઝાસ્ટર હેલ્પલાઇન",
        },
        "bmc-disaster-outbound-followup": {
            "mr-IN": "मुंबई महानगरपालिका डिजास्टर हेल्पलाइन",
            "hi-IN": "मुंबई महानगरपालिका डिजास्टर हेल्पलाइन",
            "gu-IN": "મુંબઈ મહાનગરપાલિકા ડિઝાસ્ટર હેલ્પલાઇન",
        },
        "bmc-property-tax-reminder": {
            "mr-IN": "मुंबई महानगरपालिका प्रॉपर्टी टॅक्स",
            "hi-IN": "मुंबई महानगरपालिका प्रॉपर्टी टैक्स",
            "gu-IN": "મુંબઈ મહાનગરપાલિકા પ્રોપર્ટી ટેક્સ",
        },
        "bmc-water-supply-reminder": {
            "mr-IN": "मुंबई महानगरपालिका पाणीपुरवठा",
            "hi-IN": "मुंबई महानगरपालिका जल आपूर्ति",
            "gu-IN": "મુંબઈ મહાનગરપાલિકા પાણી પુરવઠા",
        },
        "kisan-agri-help": {
            "mr-IN": "कृषी हेल्पलाइन",
            "hi-IN": "कृषि हेल्पलाइन",
            "gu-IN": "કૃષિ હેલ્પલાઇન",
        }
    }
    
    if agent_id in translations and language_code in translations[agent_id]:
        return translations[agent_id][language_code]
        
    return friendly_names.get(agent_id, str(agent.get("name") or agent_id))


def _legacy_render_opening_line_mojibake(
    agent: Optional[dict[str, Any]],
    *,
    language_code: str,
    customer_context: Optional[dict[str, Any]] = None,
) -> str:
    original = _legacy_render_opening_line_mojibake_internal(
        agent, language_code=language_code, customer_context=customer_context
    )
    agent_name = _get_translated_agent_name(agent, language_code)
    return _apply_global_opening_prefix(agent_name, language_code, original)


def _legacy_render_opening_line_mojibake_internal(
    agent: Optional[dict[str, Any]],
    *,
    language_code: str,
    customer_context: Optional[dict[str, Any]] = None,
) -> str:
    context = customer_context or {}
    if not agent:
        speaking_name = "Agent"
        company_name = str(context.get("company") or "").strip()
        customer_name = str(context.get("name") or "").strip()
        base = f"Hello {customer_name or 'there'}, this is {speaking_name}"
        if company_name:
            base += f" from {company_name}"
        return base + "."

    profile = get_agent_profile(agent.get("id"))
    if not profile:
        speaking_name = str(agent.get("personaName") or agent.get("name") or "Agent").strip()
        company_name = str(context.get("company") or agent.get("companyName") or "").strip()
        customer_name = str(context.get("name") or "").strip()
        base = f"Hello {customer_name or 'there'}, this is {speaking_name}"
        if company_name:
            base += f" from {company_name}"
        return base + "."

    company_name = str(context.get("company") or agent.get("companyName") or "").strip()
    persona_name = str(agent.get("personaName") or profile.full_persona_name).strip()
    chosen_language = _default_direct_language(language_code)
    daypart = _current_daypart()
    raw_customer_name = str(context.get("name") or "").strip()

    if chosen_language == "hi-IN":
        customer_name = f"{raw_customer_name} जी" if raw_customer_name else "जी"
        greeting = _TIME_GREETING_HI[daypart]
        time_note = _TIME_NOTE_HI[daypart]
        customer_name = f"{raw_customer_name} \u091c\u0940" if raw_customer_name else "\u091c\u0940"
    else:
        customer_name = raw_customer_name or "there"
        greeting = _TIME_GREETING_EN[daypart]
        time_note = _TIME_NOTE_EN[daypart]

    configured_templates = _get_configured_opening_templates(agent)
    configured_template = (
        configured_templates.get(chosen_language)
        or configured_templates.get("en-IN")
        or next(iter(configured_templates.values()), "")
    )
    if configured_template:
        return _safe_template_format(
            configured_template,
            {
                **context,
                "customer_name": raw_customer_name or customer_name,
                "persona_name": persona_name,
                "company_name": company_name,
                "greeting": greeting,
                "time_note": time_note,
                "daypart": daypart,
                "locality": context.get("locality") or "Ward 4",
            },
        ).strip()

    if chosen_language in _LOCALIZED_SIMPLE_OPENERS:
        opening_line = _LOCALIZED_SIMPLE_OPENERS[chosen_language].format(
            customer_name=raw_customer_name or "",
            persona_name=persona_name,
            company_name=company_name,
        )
        return " ".join(opening_line.replace(" ,", ",").split())

    if profile.id == "debt-collection" and chosen_language == "hi-IN":
        template = _OPENING_RANDOM.choice(_SIMPLE_DEBT_HI_OPENERS)
        return _safe_template_format(
            template,
            {
                **context,
                "customer_name": customer_name,
                "persona_name": persona_name,
                "company_name": company_name,
            },
        ).strip()

    bank = _OPENING_BANK.get(str(profile.id), {})
    templates = bank.get(chosen_language) or ()
    template = _OPENING_RANDOM.choice(list(templates)) if templates else (
        profile.opening_templates.get(chosen_language)
        or profile.opening_templates.get("en-IN")
        or next(iter(profile.opening_templates.values()))
    )

    values = {
        **context,
        "customer_name": customer_name,
        "persona_name": persona_name,
        "company_name": company_name,
        "greeting": greeting,
        "time_note": time_note,
        "daypart": daypart,
        "locality": context.get("locality") or "property",
    }
    return _safe_template_format(template, values).strip()


def render_opening_line(
    agent: Optional[dict[str, Any]],
    *,
    language_code: str,
    customer_context: Optional[dict[str, Any]] = None,
) -> str:
    original = _render_opening_line_internal(
        agent, language_code=language_code, customer_context=customer_context
    )
    agent_name = _get_translated_agent_name(agent, language_code)
    return _apply_global_opening_prefix(agent_name, language_code, original)


def _render_opening_line_internal(
    agent: Optional[dict[str, Any]],
    *,
    language_code: str,
    customer_context: Optional[dict[str, Any]] = None,
) -> str:
    context = customer_context or {}
    if not agent:
        speaking_name = "Agent"
        company_name = str(context.get("company") or "").strip()
        customer_name = str(context.get("name") or "").strip()
        base = f"Hello {customer_name or 'there'}, this is {speaking_name}"
        if company_name:
            base += f" from {company_name}"
        return base + "."

    profile = get_agent_profile(agent.get("id"))
    if not profile:
        speaking_name = str(agent.get("personaName") or agent.get("name") or "Agent").strip()
        company_name = str(context.get("company") or agent.get("companyName") or "").strip()
        customer_name = str(context.get("name") or "").strip()
        base = f"Hello {customer_name or 'there'}, this is {speaking_name}"
        if company_name:
            base += f" from {company_name}"
        return base + "."

    company_name = str(context.get("company") or agent.get("companyName") or "").strip()
    persona_name = str(agent.get("personaName") or profile.full_persona_name).strip()
    chosen_language = _default_direct_language(language_code)
    daypart = _current_daypart()
    raw_customer_name = str(context.get("name") or "").strip()

    if chosen_language == "hi-IN":
        customer_name = raw_customer_name
        greeting = _TIME_GREETING_HI[daypart]
        time_note = _TIME_NOTE_HI[daypart]
    else:
        customer_name = raw_customer_name or "there"
        greeting = _TIME_GREETING_EN[daypart]
        time_note = _TIME_NOTE_EN[daypart]

    configured_templates = _get_configured_opening_templates(agent)
    configured_template = (
        configured_templates.get(chosen_language)
        or configured_templates.get("en-IN")
        or next(iter(configured_templates.values()), "")
    )
    if configured_template:
        return _clean_spoken_text(
            _safe_template_format(
                configured_template,
                {
                    **context,
                    "customer_name": raw_customer_name or customer_name,
                    "persona_name": persona_name,
                    "company_name": company_name,
                    "greeting": greeting,
                    "time_note": time_note,
                    "daypart": daypart,
                    "locality": context.get("locality") or "Ward 4",
                },
            ).strip()
        )

    exact_profile_template = profile.opening_templates.get(chosen_language)
    if exact_profile_template and chosen_language not in {"en-IN", "hi-IN"}:
        return _clean_spoken_text(
            _safe_template_format(
                exact_profile_template,
                {
                    **context,
                    "customer_name": raw_customer_name or customer_name,
                    "persona_name": persona_name,
                    "company_name": company_name,
                    "greeting": greeting,
                    "time_note": time_note,
                    "daypart": daypart,
                    "locality": context.get("locality") or "property",
                },
            ).strip()
        )

    if chosen_language in _LOCALIZED_SIMPLE_OPENERS:
        opening_line = _LOCALIZED_SIMPLE_OPENERS[chosen_language].format(
            customer_name=raw_customer_name or "",
            persona_name=persona_name,
            company_name=company_name,
        )
        return _clean_spoken_text(opening_line)

    if profile.id == "debt-collection" and chosen_language == "hi-IN":
        template = _OPENING_RANDOM.choice(_SIMPLE_DEBT_HI_OPENERS)
        return _clean_spoken_text(
            _safe_template_format(
                template,
                {
                    **context,
                    "customer_name": customer_name,
                    "persona_name": persona_name,
                    "company_name": company_name,
                },
            ).strip()
        )

    bank = _OPENING_BANK.get(str(profile.id), {})
    templates = bank.get(chosen_language) or ()
    template = _OPENING_RANDOM.choice(list(templates)) if templates else (
        profile.opening_templates.get(chosen_language)
        or profile.opening_templates.get("en-IN")
        or next(iter(profile.opening_templates.values()))
    )

    values = {
        **context,
        "customer_name": customer_name,
        "persona_name": persona_name,
        "company_name": company_name,
        "greeting": greeting,
        "time_note": time_note,
        "daypart": daypart,
        "locality": context.get("locality") or "property",
    }
    return _clean_spoken_text(_safe_template_format(template, values).strip())


def build_agent_system_prompt(
    *,
    agent: Optional[dict[str, Any]],
    customer_context: Optional[dict[str, Any]],
    language_code: str,
    fallback_system_prompt: str,
) -> str:
    base_prompt: str
    if not agent:
        base_prompt = fallback_system_prompt
        return _append_call_end_guidance(base_prompt)

    if uses_prompt_config_runtime(agent):
        base_prompt = _build_prompt_config_prompt(
            agent=agent,
            customer_context=customer_context or {},
            language_code=language_code,
        )
        return _append_call_end_guidance(base_prompt)

    profile = get_agent_profile(agent.get("id"))
    if not profile:
        base_prompt = fallback_system_prompt
        return _append_call_end_guidance(base_prompt)

    base_prompt = _build_profile_prompt(
        profile=profile,
        agent=agent,
        customer_context=customer_context or {},
        language_code=language_code,
    )
    return _append_call_end_guidance(base_prompt)


def build_agent_prompt_preview(agent: Optional[dict[str, Any]]) -> str:
    if not agent:
        return ""
    preview_language = resolve_preferred_language(agent, None, "en-IN")
    return build_agent_system_prompt(
        agent=agent,
        customer_context={},
        language_code=preview_language,
        fallback_system_prompt="",
    )
