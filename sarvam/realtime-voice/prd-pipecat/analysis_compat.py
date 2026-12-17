from __future__ import annotations

from typing import Any, Optional

from compat_store import (
    DEFAULT_LANGUAGE,
    get_api_agent,
    get_classification_id,
    list_call_logs,
    load_analysis_types,
    load_saved_analysis,
    read_call_log,
    resolve_recording_path,
    write_saved_analysis,
)

DEFAULT_POSITIVE = [
    "yes",
    "sure",
    "okay",
    "ok",
    "great",
    "good",
    "happy",
    "interested",
    "thanks",
    "thank",
    "appreciate",
    "perfect",
    "wonderful",
    "excellent",
    "absolutely",
    "definitely",
    "of course",
    "please",
    "helpful",
    "love",
    "agree",
    "understood",
    "fine",
    "right",
    "correct",
    "haan",
    "theek",
    "bilkul",
    "shukriya",
    "dhanyawad",
]

DEFAULT_NEGATIVE = [
    "no",
    "not",
    "don't",
    "cant",
    "cannot",
    "won't",
    "never",
    "refuse",
    "angry",
    "upset",
    "frustrated",
    "disappointed",
    "wrong",
    "bad",
    "terrible",
    "stop",
    "quit",
    "leave",
    "problem",
    "issue",
    "complaint",
    "unhappy",
    "nahi",
    "nahin",
    "mat",
    "band",
]

QUESTION_INDICATORS = ["?", "what", "when", "where", "who", "why", "how", "which", "kya", "kab", "kahan", "kyun", "kaise"]

DEFAULT_INTENT_PATTERNS = [
    {"intent": "enrollment_interest", "keywords": ["enroll", "enrolment", "register", "registration", "admission", "apply", "join", "sign up", "daakhila"]},
    {"intent": "payment_inquiry", "keywords": ["pay", "fee", "fees", "price", "cost", "amount", "installment", "emi", "bhaav", "paisa"]},
    {"intent": "information_request", "keywords": ["information", "details", "tell me", "explain", "describe", "what is", "how does", "batao", "jaankari"]},
    {"intent": "objection", "keywords": ["busy", "not interested", "later", "call back", "no time", "abhi nahi", "baad mein"]},
    {"intent": "appointment_scheduling", "keywords": ["schedule", "appointment", "meeting", "time", "date", "available", "milna", "samay"]},
    {"intent": "complaint", "keywords": ["complaint", "problem", "issue", "wrong", "error", "not working", "shikayat", "dikkat"]},
    {"intent": "confirmation", "keywords": ["confirm", "confirmed", "sure", "yes", "done", "okay", "agreed", "pakka"]},
    {"intent": "disconnection_request", "keywords": ["hang up", "end call", "bye", "goodbye", "stop calling", "remove", "bandh karo"]},
]

DEFAULT_OUTCOME_PATTERNS = [
    {"outcome": "converted", "label": "Converted / Agreed", "keywords": ["yes", "sure", "i will", "i am interested", "enroll", "register", "okay i agree", "sign me up", "let's do it"]},
    {"outcome": "callback_requested", "label": "Callback Requested", "keywords": ["call back", "call me later", "try again", "not now", "some other time", "baad mein call"]},
    {"outcome": "not_interested", "label": "Not Interested", "keywords": ["not interested", "no thank you", "remove me", "don't call", "stop calling"]},
    {"outcome": "info_provided", "label": "Information Provided", "keywords": ["i see", "i understand", "got it", "okay thank you", "thanks for the info", "will think"]},
    {"outcome": "voicemail", "label": "Voicemail / No Response", "keywords": []},
    {"outcome": "unknown", "label": "Undetermined", "keywords": []},
]

DEFAULT_TOPIC_MAP = {
    "Education & Courses": ["course", "program", "curriculum", "class", "study", "degree", "certificate", "training", "padhai", "seekhna"],
    "Fees & Payments": ["fee", "fees", "pay", "payment", "cost", "price", "installment", "emi", "paisa", "bhaav"],
    "Enrollment & Registration": ["enroll", "register", "admission", "apply", "join", "daakhila"],
    "Schedule & Timing": ["schedule", "time", "date", "batch", "timing", "start", "kab", "samay"],
    "Location & Mode": ["online", "offline", "location", "center", "campus", "remote", "virtual"],
    "Eligibility & Requirements": ["eligible", "qualification", "requirement", "criteria", "age", "education"],
    "Support & Assistance": ["help", "support", "assist", "doubt", "query", "question", "sahayata"],
}


def get_classification_type(classification_id: str) -> Optional[dict[str, Any]]:
    return next((item for item in load_analysis_types() if item.get("id") == classification_id), None)


def auto_detect_classification(record: dict[str, Any]) -> str:
    agent_id = record.get("agentId")
    if agent_id:
        agent = get_api_agent(agent_id)
        if agent and agent.get("category"):
            mapped = get_classification_id(agent.get("category"))
            if get_classification_type(mapped):
                return mapped

    all_text = " ".join(str(item.get("text") or "") for item in record.get("dialogue") or []).lower()
    if len(all_text.strip()) < 10:
        return "general"

    best_type = "general"
    best_score = 0.0
    for analysis_type in load_analysis_types():
        if analysis_type.get("id") == "general":
            continue
        score = 0.0
        for pattern in analysis_type.get("intentPatterns") or []:
            for keyword in pattern.get("keywords") or []:
                if keyword in all_text:
                    score += 2
        for keywords in (analysis_type.get("topicMap") or {}).values():
            for keyword in keywords:
                if keyword in all_text:
                    score += 1
        for keyword in ((analysis_type.get("keywords") or {}).get("positive") or []):
            if keyword in all_text:
                score += 0.5
        for keyword in ((analysis_type.get("keywords") or {}).get("negative") or []):
            if keyword in all_text:
                score += 0.5
        if score > best_score:
            best_type = str(analysis_type.get("id") or "general")
            best_score = score

    return best_type if best_score >= 3 else "general"


def count_words(text: Any) -> int:
    return len([part for part in str(text or "").split() if part])


def detect_sentiment(text: Any, positive_words: list[str], negative_words: list[str]) -> dict[str, Any]:
    lower = str(text or "").lower()
    pos_score = sum(1 for word in positive_words if word in lower)
    neg_score = sum(1 for word in negative_words if word in lower)
    total = pos_score + neg_score
    if total == 0:
        return {"label": "Neutral", "score": 0, "confidence": "low"}

    score = (pos_score - neg_score) / total
    confidence = "high" if total >= 5 else "medium" if total >= 3 else "low"
    if score > 0.4:
        return {"label": "Positive", "score": round(score, 2), "confidence": confidence}
    if score < -0.4:
        return {"label": "Negative", "score": round(score, 2), "confidence": confidence}
    return {"label": "Mixed", "score": round(score, 2), "confidence": confidence}


def detect_user_intents(dialogue: list[dict[str, Any]], intent_patterns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    lower = " ".join(str(item.get("text") or "") for item in dialogue if item.get("speaker") == "user").lower()
    detected: list[dict[str, Any]] = []
    for pattern in intent_patterns:
        matched = [keyword for keyword in pattern.get("keywords") or [] if keyword in lower]
        if matched:
            strength = "strong" if len(matched) >= 3 else "moderate" if len(matched) >= 2 else "weak"
            detected.append({"intent": pattern.get("intent"), "matchedKeywords": matched, "strength": strength})
    detected.sort(key=lambda item: len(item.get("matchedKeywords") or []), reverse=True)
    return detected


def detect_outcome(dialogue: list[dict[str, Any]], end_reason: Any, outcome_patterns: list[dict[str, Any]]) -> dict[str, Any]:
    if not dialogue:
        return {"outcome": "voicemail", "label": "Voicemail / No Response", "confidence": "high"}

    last_user_turns = " ".join(str(item.get("text") or "") for item in dialogue if item.get("speaker") == "user")[-500:].lower()
    all_user_text = " ".join(str(item.get("text") or "") for item in dialogue if item.get("speaker") == "user").lower()

    for scope in (last_user_turns, all_user_text):
        for pattern in outcome_patterns:
            keywords = pattern.get("keywords") or []
            if not keywords:
                continue
            matched = [keyword for keyword in keywords if keyword in scope]
            if matched:
                confidence = "high" if len(matched) >= 2 else "medium" if scope == last_user_turns else "low"
                return {
                    "outcome": pattern.get("outcome"),
                    "label": pattern.get("label"),
                    "confidence": confidence,
                    "matchedKeywords": matched,
                }

    if str(end_reason or "").lower() in {"no-answer", "busy", "failed"}:
        return {"outcome": "voicemail", "label": "Voicemail / No Response", "confidence": "medium", "matchedKeywords": []}
    return {"outcome": "info_provided", "label": "Information Provided", "confidence": "low", "matchedKeywords": []}


def extract_topics(dialogue: list[dict[str, Any]], topic_map: dict[str, list[str]]) -> list[dict[str, Any]]:
    lower = " ".join(str(item.get("text") or "") for item in dialogue).lower()
    detected: list[dict[str, Any]] = []
    for topic, keywords in topic_map.items():
        matched = [keyword for keyword in keywords if keyword in lower]
        if matched:
            relevance = "high" if len(matched) >= 3 else "medium" if len(matched) >= 2 else "low"
            detected.append({"topic": topic, "matchedKeywords": matched, "relevance": relevance})
    detected.sort(key=lambda item: len(item.get("matchedKeywords") or []), reverse=True)
    return detected


def extract_key_moments(dialogue: list[dict[str, Any]], positive_words: list[str], negative_words: list[str]) -> list[dict[str, Any]]:
    moments: list[dict[str, Any]] = []
    for index, turn in enumerate(dialogue, start=1):
        text = str(turn.get("text") or "")
        lower = text.lower()
        speaker = turn.get("speaker")
        if speaker == "user":
            if "yes" in lower and any(word in lower for word in positive_words):
                moments.append({"turn": index, "type": "User Agreement", "speaker": speaker, "excerpt": text[:120]})
            if any(word in lower for word in negative_words) and ("no" in lower or "not" in lower):
                moments.append({"turn": index, "type": "User Objection", "speaker": speaker, "excerpt": text[:120]})
            if any(marker in lower for marker in QUESTION_INDICATORS):
                moments.append({"turn": index, "type": "User Question", "speaker": speaker, "excerpt": text[:120]})
        if speaker == "agent":
            if index == 1:
                moments.append({"turn": index, "type": "Opening Greeting", "speaker": speaker, "excerpt": text[:120]})
            if any(phrase in lower for phrase in ("goodbye", "thank you", "have a great day", "take care")):
                moments.append({"turn": index, "type": "Closing Statement", "speaker": speaker, "excerpt": text[:120]})
    return moments[:15]


def evaluate_agent_performance(dialogue: list[dict[str, Any]]) -> dict[str, Any]:
    agent_turns = [turn for turn in dialogue if turn.get("speaker") == "agent"]
    user_turns = [turn for turn in dialogue if turn.get("speaker") == "user"]
    avg_agent_words = round(sum(count_words(turn.get("text")) for turn in agent_turns) / len(agent_turns)) if agent_turns else 0
    avg_user_words = round(sum(count_words(turn.get("text")) for turn in user_turns) / len(user_turns)) if user_turns else 0
    engagement_ratio = round(len(user_turns) / len(agent_turns), 2) if agent_turns and user_turns else 0
    opening = str(agent_turns[0].get("text") or "") if agent_turns else ""
    greeted = any(term in opening.lower() for term in ("hello", "hi", "good morning", "good afternoon", "good evening", "namaste"))
    conciseness = "On point" if 10 <= avg_agent_words <= 60 else "Verbose" if avg_agent_words > 60 else "Too brief"
    score = min(
        100,
        round(
            (20 if greeted else 0)
            + (30 if engagement_ratio >= 0.5 else engagement_ratio * 60)
            + (25 if conciseness == "On point" else 10)
            + (25 if len(user_turns) >= 2 else len(user_turns) * 12)
        ),
    )
    return {
        "overallScore": score,
        "grade": "A" if score >= 80 else "B" if score >= 65 else "C" if score >= 50 else "D",
        "metrics": {
            "greeted_properly": greeted,
            "avg_agent_words_per_turn": avg_agent_words,
            "avg_user_words_per_turn": avg_user_words,
            "user_engagement_ratio": engagement_ratio,
            "conciseness": conciseness,
            "total_agent_turns": len(agent_turns),
            "total_user_turns": len(user_turns),
        },
    }


def generate_summary(record: dict[str, Any], outcome: dict[str, Any], sentiment: dict[str, Any], intents: list[dict[str, Any]], topics: list[dict[str, Any]], agent_performance: dict[str, Any]) -> str:
    duration_seconds = int(record.get("durationSeconds") or 0)
    duration = f"{duration_seconds // 60}m {duration_seconds % 60}s" if duration_seconds >= 60 else f"{duration_seconds}s"
    topic_summary = ", ".join(item["topic"] for item in topics[:3]) if topics else "general topics"
    intent_summary = " and ".join(item["intent"].replace("_", " ") for item in intents[:2]) if intents else "general inquiry"
    return (
        f"A {duration} call with {record.get('userName') or 'the customer'} handled by {record.get('agentName') or 'the agent'} "
        f"({record.get('language') or DEFAULT_LANGUAGE}). The conversation covered {topic_summary}. "
        f"User showed {intent_summary} intent with a {sentiment['label'].lower()} overall sentiment. "
        f"Outcome: {outcome['label']}. Agent performance score: {agent_performance['overallScore']}/100 "
        f"(Grade {agent_performance['grade']})."
    )


def analyze_call(record: dict[str, Any], classification_id: Optional[str] = None) -> dict[str, Any]:
    dialogue = list(record.get("dialogue") or [])
    resolved_classification_id = classification_id or auto_detect_classification(record)
    classification_type = get_classification_type(resolved_classification_id)

    positive_words = (classification_type or {}).get("keywords", {}).get("positive") or DEFAULT_POSITIVE
    negative_words = (classification_type or {}).get("keywords", {}).get("negative") or DEFAULT_NEGATIVE
    intent_patterns = (classification_type or {}).get("intentPatterns") or DEFAULT_INTENT_PATTERNS
    outcome_patterns = (classification_type or {}).get("outcomePatterns") or DEFAULT_OUTCOME_PATTERNS
    topic_map = (classification_type or {}).get("topicMap") or DEFAULT_TOPIC_MAP

    user_dialogue = [turn for turn in dialogue if turn.get("speaker") == "user"]
    agent_dialogue = [turn for turn in dialogue if turn.get("speaker") == "agent"]

    user_text = " ".join(str(turn.get("text") or "") for turn in user_dialogue)
    agent_text = " ".join(str(turn.get("text") or "") for turn in agent_dialogue)

    user_sentiment = detect_sentiment(user_text, positive_words, negative_words)
    agent_sentiment = detect_sentiment(agent_text, positive_words, negative_words)
    overall_sentiment = detect_sentiment(f"{user_text} {agent_text}", positive_words, negative_words)

    intents = detect_user_intents(dialogue, intent_patterns)
    outcome = detect_outcome(dialogue, record.get("endReason"), outcome_patterns)
    topics = extract_topics(dialogue, topic_map)
    key_moments = extract_key_moments(dialogue, positive_words, negative_words)
    agent_performance = evaluate_agent_performance(dialogue)

    total_words = sum(count_words(turn.get("text")) for turn in dialogue)
    user_word_count = sum(count_words(turn.get("text")) for turn in user_dialogue)
    agent_word_count = sum(count_words(turn.get("text")) for turn in agent_dialogue)
    talk_ratio_user = round((user_word_count / total_words) * 100) if total_words else 0
    talk_ratio_agent = 100 - talk_ratio_user if total_words else 0

    analysis = {
        "metadata": {
            "callSid": record.get("callSid"),
            "agentId": record.get("agentId"),
            "userId": record.get("userId"),
            "referenceId": record.get("referenceId"),
            "agentName": record.get("agentName"),
            "userName": record.get("userName"),
            "language": record.get("language"),
            "startedAt": record.get("startedAt"),
            "endedAt": record.get("endedAt"),
            "durationSeconds": record.get("durationSeconds") or 0,
            "endReason": record.get("endReason"),
            "recordingReady": bool(record.get("recordingReady")),
            "transcriptionSource": "call_log",
            "recordingUrl": None,
        },
        "classification": (
            {
                "id": classification_type.get("id"),
                "name": classification_type.get("name"),
                "description": classification_type.get("description"),
                "autoDetected": classification_id is None,
            }
            if classification_type
            else {
                "id": "general",
                "name": "General (default)",
                "description": "No specific classification applied",
                "autoDetected": classification_id is None,
            }
        ),
        "summary": generate_summary(record, outcome, overall_sentiment, intents, topics, agent_performance),
        "outcome": outcome,
        "sentiment": {"overall": overall_sentiment, "user": user_sentiment, "agent": agent_sentiment},
        "conversation": {
            "totalTurns": len(dialogue),
            "userTurns": len(user_dialogue),
            "agentTurns": len(agent_dialogue),
            "totalWords": total_words,
            "userWords": user_word_count,
            "agentWords": agent_word_count,
            "talkRatioUserPct": talk_ratio_user,
            "talkRatioAgentPct": talk_ratio_agent,
        },
        "userIntents": intents,
        "topicsDiscussed": topics,
        "keyMoments": key_moments,
        "agentPerformance": agent_performance,
        "transcript": dialogue,
    }

    if record.get("dispatchPayload") is not None:
        analysis["dispatchPayload"] = record.get("dispatchPayload")
    if record.get("sms") is not None:
        analysis["sms"] = record.get("sms")

    if resolve_recording_path(str(record.get("callSid"))).exists():
        analysis["metadata"]["recordingUrl"] = f"/api/twilio/recording/{record.get('callSid')}"

    return analysis


def load_or_generate_analysis(
    call_sid: str,
    classification_id: Optional[str] = None,
    *,
    force_refresh: bool = False,
) -> Optional[dict[str, Any]]:
    record = read_call_log(call_sid)
    if not record:
        return None

    resolved_classification_id = classification_id or auto_detect_classification(record)
    saved = None if force_refresh else load_saved_analysis(call_sid, resolved_classification_id)
    if saved:
        return saved

    analysis = analyze_call(record, classification_id)
    write_saved_analysis(call_sid, analysis["classification"]["id"], analysis)
    return analysis


def _recording_url(server_url: str, call_sid: str) -> Optional[str]:
    if not server_url:
        return None
    route = "/api/twilio/recording" if call_sid.upper().startswith("CA") else "/api/a1routes/recording"
    return f"{server_url.rstrip('/')}{route}/{call_sid}"


def list_call_summaries(agent_id: Optional[str], limit: int, server_url: str) -> dict[str, Any]:
    calls = list_call_logs()
    if agent_id:
        calls = [item for item in calls if item.get("agentId") == agent_id]

    summaries = []
    for call in calls[:limit]:
        call_sid = str(call.get("callSid"))
        recording_ready = resolve_recording_path(call_sid).exists()
        summaries.append(
            {
                "callSid": call.get("callSid"),
                "agentId": call.get("agentId"),
                "agentName": call.get("agentName"),
                "userId": call.get("userId"),
                "userName": call.get("userName"),
                "language": call.get("language"),
                "startedAt": call.get("startedAt"),
                "durationSeconds": call.get("durationSeconds"),
                "turnCount": call.get("turnCount"),
                "endReason": call.get("endReason"),
                "recordingReady": recording_ready,
                "recordingUrl": _recording_url(server_url, call_sid) if recording_ready else None,
            }
        )

    return {"total": len(summaries), "calls": summaries}


def build_overview(agent_id: Optional[str], classification_id: Optional[str]) -> dict[str, Any]:
    calls = list_call_logs()
    if agent_id:
        calls = [item for item in calls if item.get("agentId") == agent_id]
    if not calls:
        return {"totalCalls": 0, "message": "No call data available yet."}

    analyses = [analyze_call(call, classification_id) for call in calls]
    total_calls = len(analyses)
    avg_duration = round(sum(int(item["metadata"].get("durationSeconds") or 0) for item in analyses) / total_calls)
    avg_performance = round(sum(int(item["agentPerformance"].get("overallScore") or 0) for item in analyses) / total_calls)

    outcome_counts: dict[str, int] = {}
    sentiment_counts: dict[str, int] = {}
    intent_counts: dict[str, int] = {}
    topic_counts: dict[str, int] = {}
    grade_counts = {"A": 0, "B": 0, "C": 0, "D": 0}

    for analysis in analyses:
        outcome_label = analysis["outcome"]["label"]
        outcome_counts[outcome_label] = outcome_counts.get(outcome_label, 0) + 1

        sentiment_label = analysis["sentiment"]["overall"]["label"]
        sentiment_counts[sentiment_label] = sentiment_counts.get(sentiment_label, 0) + 1

        for intent in analysis["userIntents"]:
            intent_name = str(intent.get("intent"))
            intent_counts[intent_name] = intent_counts.get(intent_name, 0) + 1

        for topic in analysis["topicsDiscussed"]:
            topic_name = str(topic.get("topic"))
            topic_counts[topic_name] = topic_counts.get(topic_name, 0) + 1

        grade = str(analysis["agentPerformance"]["grade"])
        grade_counts[grade] = grade_counts.get(grade, 0) + 1

    converted_count = sum(1 for analysis in analyses if analysis["outcome"]["outcome"] == "converted")
    recordings_available = sum(1 for call in calls if resolve_recording_path(str(call.get("callSid"))).exists())

    return {
        "totalCalls": total_calls,
        "recordingsAvailable": recordings_available,
        "classification": classification_id or "general",
        "avgDurationSeconds": avg_duration,
        "avgDurationFormatted": f"{avg_duration // 60}m {avg_duration % 60}s" if avg_duration >= 60 else f"{avg_duration}s",
        "conversionRate": f"{round((converted_count / total_calls) * 100)}%",
        "outcomeDistribution": [
            {"label": label, "count": count, "pct": f"{round((count / total_calls) * 100)}%"}
            for label, count in sorted(outcome_counts.items(), key=lambda item: item[1], reverse=True)
        ],
        "sentimentDistribution": [
            {"label": label, "count": count, "pct": f"{round((count / total_calls) * 100)}%"}
            for label, count in sentiment_counts.items()
        ],
        "agentPerformance": {
            "averageScore": avg_performance,
            "averageGrade": "A" if avg_performance >= 80 else "B" if avg_performance >= 65 else "C" if avg_performance >= 50 else "D",
            "gradeDistribution": grade_counts,
        },
        "topIntents": [
            {"intent": intent.replace("_", " "), "count": count}
            for intent, count in sorted(intent_counts.items(), key=lambda item: item[1], reverse=True)[:5]
        ],
        "topTopics": [
            {"topic": topic, "count": count}
            for topic, count in sorted(topic_counts.items(), key=lambda item: item[1], reverse=True)[:5]
        ],
    }
