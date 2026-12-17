const express = require('express');
const fs = require('fs');
const path = require('path');
const { speechToText } = require('../services/voiceAgent');
const { resolvePreferredTranscriptionLanguage } = require('../services/callLanguage');
const { readAgentsMerged } = require('../services/agentCatalog');

const router = express.Router();
const CALLS_DIR = path.join(__dirname, '..', 'data', 'calls');
const RECORDINGS_DIR = path.join(__dirname, '..', 'data', 'recordings');
const ANALYSIS_DIR = path.join(__dirname, '..', 'data', 'analysis');
const TYPES_FILE = path.join(__dirname, '..', 'data', 'analysis_types.json');
const MAX_SYNC_RETRANSCRIBE_SECONDS = Number(process.env.ANALYSIS_MAX_SYNC_RETRANSCRIBE_SECONDS || 55);

// Ensure analysis output directory exists
if (!fs.existsSync(ANALYSIS_DIR)) fs.mkdirSync(ANALYSIS_DIR, { recursive: true });

// ─── Helpers ──────────────────────────────────────────────────────────────────

function readCallLog(callSid) {
    const filePath = path.join(CALLS_DIR, `${callSid}.json`);
    if (!fs.existsSync(filePath)) return null;
    return JSON.parse(fs.readFileSync(filePath, 'utf-8'));
}

function listCallLogs() {
    if (!fs.existsSync(CALLS_DIR)) return [];
    return fs.readdirSync(CALLS_DIR)
        .filter(f => f.endsWith('.json') && !f.startsWith('_'))
        .map(f => {
            try {
                return JSON.parse(fs.readFileSync(path.join(CALLS_DIR, f), 'utf-8'));
            } catch { return null; }
        })
        .filter(record => record && record.callSid)
        .sort((a, b) => new Date(b.startedAt) - new Date(a.startedAt));
}

function shouldAttemptRecordingRetranscription(record) {
    const durationSeconds = Number(record?.durationSeconds || 0);
    return !Number.isFinite(durationSeconds) || durationSeconds <= MAX_SYNC_RETRANSCRIBE_SECONDS;
}

// ─── Classification Types ─────────────────────────────────────────────────────

function loadAnalysisTypes() {
    if (!fs.existsSync(TYPES_FILE)) return [];
    return JSON.parse(fs.readFileSync(TYPES_FILE, 'utf-8'));
}

function getClassificationType(classificationId) {
    const types = loadAnalysisTypes();
    return types.find(t => t.id === classificationId) || null;
}

// ─── Auto-Detection Engine ────────────────────────────────────────────────────
// Maps agent category (from agents.json) → classification type id
const CATEGORY_TO_TYPE = {
    'sales': 'sales',
    'finance': 'debt_collection',
    'retail': 'ecommerce',
    'it': 'general',
    'healthcare': 'healthcare',
    'real estate': 'real_estate',
    'insurance': 'insurance',
    'hospitality': 'general',
    'education': 'education',
    'banking': 'banking',
};

/**
 * Auto-detect the best classification type for a call.
 * Priority:
 *   1. Agent category mapping (from agents.json)
 *   2. Transcript keyword scoring (count matches across all types)
 *   3. Fallback to 'general'
 */
function autoDetectClassification(record) {
    const types = loadAnalysisTypes();
    if (types.length === 0) return 'general';

    // 1. Try agent category mapping
    if (record.agentId) {
        const agents = readAgentsMerged();
        const agent = agents.find(a => a.id === record.agentId);
        if (agent && agent.category) {
            const mapped = CATEGORY_TO_TYPE[agent.category.toLowerCase()];
            if (mapped && types.find(t => t.id === mapped)) {
                console.log(`[Analysis] Auto-detected type "${mapped}" from agent category "${agent.category}"`);
                return mapped;
            }
        }
    }

    // 2. Keyword scoring: count how many domain keywords match in the transcript
    const allText = (record.dialogue || []).map(d => d.text).join(' ').toLowerCase();
    if (!allText || allText.length < 10) return 'general';

    let bestType = 'general';
    let bestScore = 0;

    for (const type of types) {
        if (type.id === 'general') continue; // skip general — it's the fallback
        let score = 0;
        // Score intent keywords
        (type.intentPatterns || []).forEach(p => {
            p.keywords.forEach(k => { if (allText.includes(k)) score += 2; });
        });
        // Score topic keywords
        Object.values(type.topicMap || {}).forEach(keywords => {
            keywords.forEach(k => { if (allText.includes(k)) score += 1; });
        });
        // Score sentiment keywords
        (type.keywords?.positive || []).forEach(k => { if (allText.includes(k)) score += 0.5; });
        (type.keywords?.negative || []).forEach(k => { if (allText.includes(k)) score += 0.5; });

        if (score > bestScore) {
            bestScore = score;
            bestType = type.id;
        }
    }

    // Only use detected type if score is meaningful (at least 3 keyword matches)
    if (bestScore >= 3) {
        console.log(`[Analysis] Auto-detected type "${bestType}" from transcript (score: ${bestScore})`);
        return bestType;
    }

    console.log(`[Analysis] No strong match — using "general" (best was "${bestType}" with score ${bestScore})`);
    return 'general';
}

// ─── Fallback Constants (used when no classification is specified) ─────────────

const DEFAULT_POSITIVE = [
    'yes', 'sure', 'okay', 'ok', 'great', 'good', 'happy', 'interested',
    'thanks', 'thank', 'appreciate', 'perfect', 'wonderful', 'excellent',
    'absolutely', 'definitely', 'of course', 'please', 'helpful', 'love',
    'agree', 'understood', 'fine', 'right', 'correct', 'beautiful',
    'haan', 'theek', 'bilkul', 'shukriya', 'dhanyawad',
];

const DEFAULT_NEGATIVE = [
    'no', 'not', 'don\'t', 'cant', 'cannot', 'won\'t', 'never', 'refuse',
    'angry', 'upset', 'frustrated', 'disappointed', 'wrong', 'bad', 'terrible',
    'stop', 'quit', 'leave', 'problem', 'issue', 'complaint', 'unhappy',
    'nahi', 'nahin', 'mat', 'rukiye', 'band',
];

const QUESTION_INDICATORS = ['?', 'what', 'when', 'where', 'who', 'why', 'how', 'which', 'kya', 'kab', 'kahan', 'kyun', 'kaise'];

const DEFAULT_INTENT_PATTERNS = [
    { intent: 'enrollment_interest', keywords: ['enroll', 'enrolment', 'register', 'registration', 'admission', 'apply', 'join', 'sign up', 'daakhila'] },
    { intent: 'payment_inquiry', keywords: ['pay', 'fee', 'fees', 'price', 'cost', 'amount', 'installment', 'emi', 'bhaav', 'paisa'] },
    { intent: 'information_request', keywords: ['information', 'details', 'tell me', 'explain', 'describe', 'what is', 'how does', 'batao', 'jaankari'] },
    { intent: 'objection', keywords: ['busy', 'not interested', 'later', 'call back', 'no time', 'abhi nahi', 'baad mein'] },
    { intent: 'appointment_scheduling', keywords: ['schedule', 'appointment', 'meeting', 'time', 'date', 'available', 'milna', 'samay'] },
    { intent: 'complaint', keywords: ['complaint', 'problem', 'issue', 'wrong', 'error', 'not working', 'shikayat', 'dikkat'] },
    { intent: 'confirmation', keywords: ['confirm', 'confirmed', 'sure', 'yes', 'done', 'okay', 'agreed', 'pakka'] },
    { intent: 'disconnection_request', keywords: ['hang up', 'end call', 'bye', 'goodbye', 'stop calling', 'remove', 'bandh karo'] },
];

const DEFAULT_OUTCOME_PATTERNS = [
    { outcome: 'converted', label: 'Converted / Agreed', keywords: ['yes', 'sure', 'i will', 'i am interested', 'enroll', 'register', 'okay i agree', 'sign me up', 'let\'s do it'] },
    { outcome: 'callback_requested', label: 'Callback Requested', keywords: ['call back', 'call me later', 'try again', 'not now', 'some other time', 'baad mein call'] },
    { outcome: 'not_interested', label: 'Not Interested', keywords: ['not interested', 'no thank you', 'remove me', 'don\'t call', 'stop calling'] },
    { outcome: 'info_provided', label: 'Information Provided', keywords: ['i see', 'i understand', 'got it', 'okay thank you', 'thanks for the info', 'will think'] },
    { outcome: 'voicemail', label: 'Voicemail / No Response', keywords: [] },
    { outcome: 'unknown', label: 'Undetermined', keywords: [] },
];

const DEFAULT_TOPIC_MAP = {
    'Education & Courses': ['course', 'program', 'curriculum', 'class', 'study', 'degree', 'certificate', 'training', 'padhai', 'seekhna'],
    'Fees & Payments': ['fee', 'fees', 'pay', 'payment', 'cost', 'price', 'installment', 'emi', 'paisa', 'bhaav'],
    'Enrollment & Registration': ['enroll', 'register', 'admission', 'apply', 'join', 'daakhila'],
    'Schedule & Timing': ['schedule', 'time', 'date', 'batch', 'timing', 'start', 'kab', 'samay'],
    'Location & Mode': ['online', 'offline', 'location', 'center', 'campus', 'remote', 'virtual'],
    'Eligibility & Requirements': ['eligible', 'qualification', 'requirement', 'criteria', 'age', 'education'],
    'Support & Assistance': ['help', 'support', 'assist', 'doubt', 'query', 'question', 'sahayata'],
};

// ─── Analysis Engine ──────────────────────────────────────────────────────────

function countWords(text) {
    return String(text || '').split(/\s+/).filter(Boolean).length;
}

function normalizeAnalysisText(text) {
    return String(text || '')
        .toLowerCase()
        .replace(/[^\p{L}\p{N}\s]+/gu, ' ')
        .replace(/\s+/g, ' ')
        .trim();
}

function tokenOverlapRatio(left, right) {
    const leftTokens = new Set(normalizeAnalysisText(left).split(/\s+/).filter(token => token.length > 1));
    const rightTokens = new Set(normalizeAnalysisText(right).split(/\s+/).filter(token => token.length > 1));
    if (!leftTokens.size || !rightTokens.size) return 0;
    let overlap = 0;
    for (const token of leftTokens) {
        if (rightTokens.has(token)) overlap += 1;
    }
    return overlap / Math.min(leftTokens.size, rightTokens.size);
}

function countRepeatedAgentTurns(agentTurns) {
    let repeats = 0;
    for (let i = 1; i < agentTurns.length; i++) {
        const current = agentTurns[i]?.text || '';
        const previous = agentTurns[i - 1]?.text || '';
        if (tokenOverlapRatio(current, previous) >= 0.72) {
            repeats += 1;
        }
    }
    return repeats;
}

function hasStyleComplaint(userTurns) {
    const pattern = /\b(?:formal|simple|simpler|casual|normal|natural|easy|plain|hinglish|too much hindi)\b/iu;
    const hindiPattern = /(?:इतनी\s+हिंदी|ज्यादा\s+हिंदी|फॉर्मल|औपचारिक|हिंग्लिश|आसान भाषा|सरल भाषा)/u;
    return userTurns.some((turn) => {
        const text = String(turn?.text || '');
        return pattern.test(text) || hindiPattern.test(text);
    });
}

function detectSentiment(text, positiveWords, negativeWords) {
    const lower = String(text || '').toLowerCase();
    let posScore = 0;
    let negScore = 0;
    positiveWords.forEach(w => { if (lower.includes(w)) posScore++; });
    negativeWords.forEach(w => { if (lower.includes(w)) negScore++; });
    const total = posScore + negScore;
    if (total === 0) return { label: 'Neutral', score: 0, confidence: 'low' };
    const score = (posScore - negScore) / total;
    const confidence = total >= 5 ? 'high' : total >= 3 ? 'medium' : 'low';
    if (score > 0.4) return { label: 'Positive', score: parseFloat(score.toFixed(2)), confidence };
    if (score < -0.4) return { label: 'Negative', score: parseFloat(score.toFixed(2)), confidence };
    return { label: 'Mixed', score: parseFloat(score.toFixed(2)), confidence };
}

function detectUserIntents(dialogue, intentPatterns) {
    const userText = dialogue.filter(d => d.speaker === 'user').map(d => d.text).join(' ');
    const lower = userText.toLowerCase();
    const detected = [];
    intentPatterns.forEach(({ intent, keywords }) => {
        const matchedKeywords = keywords.filter(k => lower.includes(k));
        if (matchedKeywords.length > 0) {
            detected.push({ intent, matchedKeywords, strength: matchedKeywords.length >= 3 ? 'strong' : matchedKeywords.length >= 2 ? 'moderate' : 'weak' });
        }
    });
    return detected.sort((a, b) => b.matchedKeywords.length - a.matchedKeywords.length);
}

function detectOutcome(dialogue, endReason, outcomePatterns) {
    if (!dialogue || dialogue.length === 0) {
        return { outcome: 'voicemail', label: 'Voicemail / No Response', confidence: 'high' };
    }
    const lastUserTurns = dialogue.filter(d => d.speaker === 'user').slice(-3).map(d => d.text).join(' ').toLowerCase();
    const allUserText = dialogue.filter(d => d.speaker === 'user').map(d => d.text).join(' ').toLowerCase();

    // Check last turns first (higher relevance)
    for (const p of outcomePatterns) {
        if (p.keywords.length > 0) {
            const matches = p.keywords.filter(k => lastUserTurns.includes(k));
            if (matches.length > 0) {
                return { outcome: p.outcome, label: p.label, confidence: matches.length >= 2 ? 'high' : 'medium', matchedKeywords: matches };
            }
        }
    }
    // Fallback: overall text
    for (const p of outcomePatterns) {
        if (p.keywords.length > 0) {
            const matches = p.keywords.filter(k => allUserText.includes(k));
            if (matches.length > 0) {
                return { outcome: p.outcome, label: p.label, confidence: 'low', matchedKeywords: matches };
            }
        }
    }
    return { outcome: 'info_provided', label: 'Information Provided', confidence: 'low', matchedKeywords: [] };
}

function extractTopics(dialogue, topicMap) {
    const allText = dialogue.map(d => d.text).join(' ').toLowerCase();
    const detected = [];
    Object.entries(topicMap).forEach(([topic, keywords]) => {
        const matched = keywords.filter(k => allText.includes(k));
        if (matched.length > 0) {
            detected.push({ topic, matchedKeywords: matched, relevance: matched.length >= 3 ? 'high' : matched.length >= 2 ? 'medium' : 'low' });
        }
    });
    return detected.sort((a, b) => b.matchedKeywords.length - a.matchedKeywords.length);
}

function extractKeyMoments(dialogue, positiveWords, negativeWords) {
    const moments = [];
    dialogue.forEach((turn, idx) => {
        const lower = (turn.text || '').toLowerCase();
        if (turn.speaker === 'user') {
            if (positiveWords.some(w => lower.includes(w)) && lower.includes('yes')) {
                moments.push({ turn: idx + 1, type: 'User Agreement', speaker: 'user', excerpt: turn.text.slice(0, 120) });
            }
            if (negativeWords.some(w => lower.includes(w)) && (lower.includes('no') || lower.includes('not'))) {
                moments.push({ turn: idx + 1, type: 'User Objection', speaker: 'user', excerpt: turn.text.slice(0, 120) });
            }
            if (QUESTION_INDICATORS.some(q => lower.includes(q))) {
                moments.push({ turn: idx + 1, type: 'User Question', speaker: 'user', excerpt: turn.text.slice(0, 120) });
            }
        }
        if (turn.speaker === 'agent') {
            if (idx === 0) moments.push({ turn: idx + 1, type: 'Opening Greeting', speaker: 'agent', excerpt: turn.text.slice(0, 120) });
            if (lower.includes('goodbye') || lower.includes('thank you') || lower.includes('have a great day') || lower.includes('take care')) {
                moments.push({ turn: idx + 1, type: 'Closing Statement', speaker: 'agent', excerpt: turn.text.slice(0, 120) });
            }
        }
    });
    return moments.slice(0, 15);
}

function evaluateAgentPerformance(dialogue) {
    const agentTurns = dialogue.filter(d => d.speaker === 'agent');
    const userTurns = dialogue.filter(d => d.speaker === 'user');

    const avgAgentWords = agentTurns.length
        ? Math.round(agentTurns.reduce((s, t) => s + countWords(t.text), 0) / agentTurns.length)
        : 0;

    const avgUserWords = userTurns.length
        ? Math.round(userTurns.reduce((s, t) => s + countWords(t.text), 0) / userTurns.length)
        : 0;

    const engagementRatio = agentTurns.length && userTurns.length
        ? parseFloat((userTurns.length / agentTurns.length).toFixed(2))
        : 0;

    const agentWordCount = agentTurns.reduce((sum, turn) => sum + countWords(turn.text), 0);
    const userWordCount = userTurns.reduce((sum, turn) => sum + countWords(turn.text), 0);
    const totalWords = agentWordCount + userWordCount;
    const talkRatioUser = totalWords ? userWordCount / totalWords : 0;
    const talkRatioAgent = totalWords ? agentWordCount / totalWords : 0;
    const repeatedAgentTurns = countRepeatedAgentTurns(agentTurns);

    const opening = agentTurns[0]?.text || '';
    const hasProperGreeting = /hello|hi|good morning|good afternoon|good evening|namaste/i.test(opening);

    const conciseness = avgAgentWords >= 10 && avgAgentWords <= 60 ? 'On point' : avgAgentWords > 60 ? 'Verbose' : 'Too brief';

    const baseScore = Math.min(100, Math.round(
        (hasProperGreeting ? 20 : 0) +
        (engagementRatio >= 0.5 ? 30 : engagementRatio * 60) +
        (conciseness === 'On point' ? 25 : 10) +
        (userTurns.length >= 2 ? 25 : userTurns.length * 12)
    ));
    const dominancePenalty =
        talkRatioUser < 0.15 ? 30 :
        talkRatioUser < 0.25 ? 18 :
        talkRatioUser < 0.35 ? 8 :
        0;
    const repetitionPenalty = repeatedAgentTurns * 12;
    const score = Math.max(0, Math.min(100, baseScore - dominancePenalty - repetitionPenalty));

    return {
        overallScore: score,
        grade: score >= 80 ? 'A' : score >= 65 ? 'B' : score >= 50 ? 'C' : 'D',
        metrics: {
            greeted_properly: hasProperGreeting,
            avg_agent_words_per_turn: avgAgentWords,
            avg_user_words_per_turn: avgUserWords,
            user_engagement_ratio: engagementRatio,
            conciseness,
            total_agent_turns: agentTurns.length,
            total_user_turns: userTurns.length,
            repeated_agent_turns: repeatedAgentTurns,
            talk_ratio_user: parseFloat((talkRatioUser * 100).toFixed(1)),
            talk_ratio_agent: parseFloat((talkRatioAgent * 100).toFixed(1)),
        },
    };
}

function generateSummary(record, outcome, sentiment, intents, topics, agentPerf) {
    const duration = record.durationSeconds >= 60
        ? `${Math.floor(record.durationSeconds / 60)}m ${record.durationSeconds % 60}s`
        : `${record.durationSeconds}s`;

    const topicStr = topics.length ? topics.slice(0, 3).map(t => t.topic).join(', ') : 'general topics';
    const intentStr = intents.length ? intents.map(i => i.intent.replace(/_/g, ' ')).slice(0, 2).join(' and ') : 'general inquiry';

    return `A ${duration} call with ${record.userName || 'the customer'} handled by ${record.agentName || 'the agent'} (${record.language}). ` +
        `The conversation covered ${topicStr}. ` +
        `User showed ${intentStr} intent with a ${sentiment.label.toLowerCase()} overall sentiment. ` +
        `Outcome: ${outcome.label}. ` +
        `Agent performance score: ${agentPerf.overallScore}/100 (Grade ${agentPerf.grade}).`;
}

// ─── Core Analysis Function ──────────────────────────────────────────────────

function analyzeCall(record, classificationId = null) {
    const { dialogue = [], durationSeconds, turnCount, endReason, language, agentName, userName, callSid, agentId, userId, startedAt, endedAt, recordingPath, recordingReady } = record;

    // Resolve classification type — auto-detect if not specified
    const resolvedClassificationId = classificationId || autoDetectClassification(record);
    let classificationType = null;
    let positiveWords = DEFAULT_POSITIVE;
    let negativeWords = DEFAULT_NEGATIVE;
    let intentPatterns = DEFAULT_INTENT_PATTERNS;
    let outcomePatterns = DEFAULT_OUTCOME_PATTERNS;
    let topicMap = DEFAULT_TOPIC_MAP;

    classificationType = getClassificationType(resolvedClassificationId);
    if (classificationType) {
        positiveWords = classificationType.keywords?.positive || DEFAULT_POSITIVE;
        negativeWords = classificationType.keywords?.negative || DEFAULT_NEGATIVE;
        intentPatterns = classificationType.intentPatterns || DEFAULT_INTENT_PATTERNS;
        outcomePatterns = classificationType.outcomePatterns || DEFAULT_OUTCOME_PATTERNS;
        topicMap = classificationType.topicMap || DEFAULT_TOPIC_MAP;
    }

    const userDialogue = dialogue.filter(d => d.speaker === 'user');
    const agentDialogue = dialogue.filter(d => d.speaker === 'agent');

    const allUserText = userDialogue.map(d => d.text).join(' ');
    const allAgentText = agentDialogue.map(d => d.text).join(' ');

    const userSentiment = detectSentiment(allUserText, positiveWords, negativeWords);
    const agentSentiment = detectSentiment(allAgentText, positiveWords, negativeWords);
    const overallSentiment = detectSentiment(allUserText + ' ' + allAgentText, positiveWords, negativeWords);

    const intents = detectUserIntents(dialogue, intentPatterns);
    const outcome = detectOutcome(dialogue, endReason, outcomePatterns);
    const topics = extractTopics(dialogue, topicMap);
    const keyMoments = extractKeyMoments(dialogue, positiveWords, negativeWords);
    const agentPerformance = evaluateAgentPerformance(dialogue);

    const totalWords = dialogue.reduce((s, t) => s + countWords(t.text), 0);
    const userWordCount = userDialogue.reduce((s, t) => s + countWords(t.text), 0);
    const agentWordCount = agentDialogue.reduce((s, t) => s + countWords(t.text), 0);

    const talkRatioUser = totalWords ? Math.round((userWordCount / totalWords) * 100) : 0;
    const talkRatioAgent = totalWords ? 100 - talkRatioUser : 0;

    const summary = generateSummary(record, outcome, overallSentiment, intents, topics, agentPerformance);

    const result = {
        metadata: {
            callSid,
            agentId,
            userId,
            agentName,
            userName,
            language,
            startedAt,
            endedAt,
            durationSeconds,
            endReason,
            recordingReady: recordingReady || false,
        },
        classification: classificationType ? {
            id: classificationType.id,
            name: classificationType.name,
            description: classificationType.description,
            autoDetected: !classificationId,
        } : { id: 'general', name: 'General (default)', description: 'No specific classification applied', autoDetected: !classificationId },
        summary,
        outcome: {
            result: outcome.outcome,
            label: outcome.label,
            confidence: outcome.confidence,
            matchedKeywords: outcome.matchedKeywords || [],
        },
        sentiment: {
            overall: overallSentiment,
            user: userSentiment,
            agent: agentSentiment,
        },
        conversation: {
            totalTurns: dialogue.length,
            userTurns: userDialogue.length,
            agentTurns: agentDialogue.length,
            totalWords,
            userWordCount,
            agentWordCount,
            talkRatio: {
                user: `${talkRatioUser}%`,
                agent: `${talkRatioAgent}%`,
            },
        },
        userIntents: intents,
        topicsDiscussed: topics,
        keyMoments,
        agentPerformance,
        transcript: dialogue,
    };

    return result;
}

// ─── Routes ───────────────────────────────────────────────────────────────────

/**
 * @openapi
 * /api/analysis/types:
 *   get:
 *     summary: List available classification types
 *     description: |
 *       Returns all available analysis classification types. Each type represents an industry or domain
 *       (e.g., banking, insurance, sales) with domain-specific keywords, intents, outcomes, and topics.
 *       Use the `id` field when calling the analyze endpoint.
 *     tags:
 *       - Call Analysis
 *     responses:
 *       200:
 *         description: List of classification types
 *         content:
 *           application/json:
 *             schema:
 *               type: object
 *               properties:
 *                 total:
 *                   type: integer
 *                 types:
 *                   type: array
 *                   items:
 *                     type: object
 *                     properties:
 *                       id:
 *                         type: string
 *                       name:
 *                         type: string
 *                       description:
 *                         type: string
 */
router.get('/types', (req, res) => {
    const types = loadAnalysisTypes();
    res.json({
        total: types.length,
        types: types.map(t => ({
            id: t.id,
            name: t.name,
            description: t.description,
        })),
    });
});

/**
 * @openapi
 * /api/analysis/analyze:
 *   post:
 *     summary: Run classified analysis on a call
 *     description: |
 *       Runs domain-specific analysis on a completed call recording.
 *       This is auto-triggered by the server when a call ends, but can also be called on-demand
 *       to re-analyze a call with a different classification type.
 *
 *       **How it works:**
 *       1. Takes the `callSid` of a completed call
 *       2. Finds the stored WAV recording on the server
 *       3. Re-transcribes the full recording via Google STT for higher accuracy
 *       4. Runs domain-specific analysis using the classification type
 *       5. Returns full analysis (sentiment, intent, outcome, agent score, transcript)
 *
 *       The classification type can be:
 *       - **Auto-detected** (recommended): Omit `classificationId` — the system detects
 *         the best domain from the agent's category (e.g., Sales agent → sales analysis)
 *       - **Explicit**: Pass a `classificationId` to force a specific domain analysis
 *
 *       **Available classification types:** banking, insurance, debt_collection, sales,
 *       healthcare, ecommerce, education, real_estate, general
 *     tags:
 *       - Call Analysis
 *     requestBody:
 *       required: true
 *       content:
 *         application/json:
 *           schema:
 *             type: object
 *             required:
 *               - callSid
 *             properties:
 *               callSid:
 *                 type: string
 *                 description: The CallSid of the completed call
 *                 example: "CA1234567890abcdef"
 *               classificationId:
 *                 type: string
 *                 description: Optional — classification type. If omitted, auto-detected from agent category.
 *                 example: "banking"
 *                 enum: [general, banking, insurance, debt_collection, sales, healthcare, ecommerce, education, real_estate]
 *     responses:
 *       200:
 *         description: Full classified analysis result
 *         content:
 *           application/json:
 *             schema:
 *               type: object
 *               properties:
 *                 metadata:
 *                   type: object
 *                 classification:
 *                   type: object
 *                 summary:
 *                   type: string
 *                 outcome:
 *                   type: object
 *                 sentiment:
 *                   type: object
 *                 conversation:
 *                   type: object
 *                 userIntents:
 *                   type: array
 *                 topicsDiscussed:
 *                   type: array
 *                 keyMoments:
 *                   type: array
 *                 agentPerformance:
 *                   type: object
 *                 transcript:
 *                   type: array
 *       400:
 *         description: Missing callSid or invalid classification type
 *       404:
 *         description: Call log not found
 */
router.post('/analyze', async (req, res) => {
    const { callSid, classificationId } = req.body || {};

    if (!callSid) {
        return res.status(400).json({ error: 'callSid is required' });
    }

    // Validate classification type if explicitly provided
    if (classificationId) {
        const classificationType = getClassificationType(classificationId);
        if (!classificationType) {
            const available = loadAnalysisTypes().map(t => t.id);
            return res.status(400).json({
                error: `Invalid classificationId: "${classificationId}"`,
                availableTypes: available,
            });
        }
    }

    // Load call log (needed for metadata even if we re-transcribe)
    const record = readCallLog(callSid);
    if (!record) {
        return res.status(404).json({ error: 'Call log not found', callSid });
    }

    // ── Re-transcribe WAV recording for higher accuracy ──
    const recordingFile = path.join(RECORDINGS_DIR, `${callSid}.wav`);
    let transcriptionSource = 'call_log'; // default: use existing transcript

    if (fs.existsSync(recordingFile) && shouldAttemptRecordingRetranscription(record)) {
        try {
            /*
            console.log(`[Analysis] ðŸŽ™ï¸ Re-transcribing recording: ${recordingFile}`);
            const wavBuffer = fs.readFileSync(recordingFile);
                // Legacy provider branch removed.

                console.log(`[Analysis] 🎙️ Re-transcribing recording: ${recordingFile}`);

            const language = resolvePreferredTranscriptionLanguage(record, record.language || 'en-IN');
            const fullTranscript = await speechToText(wavBuffer, language);



                if (fullTranscript && fullTranscript.trim().length > 0) {
                    // Replace dialogue with re-transcribed version
                    // We keep the speaker structure from original but use the more accurate text
                    const originalDialogue = record.dialogue || [];
                    const originalAgentTexts = originalDialogue.filter(d => d.speaker === 'agent').map(d => d.text);

                    // Build enhanced dialogue: keep original agent turns (they're deterministic TTS),
                    // but use the full re-transcription as a single enriched record
                    // Since the WAV is mixed audio, the re-transcription captures everything
                    record.reTranscribedText = fullTranscript;

                    // Create a combined dialogue that merges original structure with re-transcribed content
                    // The original dialogue has correct speaker attribution; we enrich it
                    // by appending the full re-transcription as additional context for analysis
                    if (originalDialogue.length > 0) {
                        // Keep original speaker-attributed dialogue for structure
                        // But add re-transcribed text to improve keyword matching accuracy
                        record._fullTranscript = fullTranscript;
                    } else {
                        // No original dialogue — use re-transcription as single block
                        record.dialogue = [
                            { speaker: 'agent', text: originalAgentTexts.join(' ') || '' },
                            { speaker: 'user', text: fullTranscript },
                        ];
                    }

                    transcriptionSource = 'recording_retranscribed';
                    console.log(`[Analysis] ✅ Re-transcription successful (${fullTranscript.length} chars)`);
                } else {
                    console.warn('[Analysis] Re-transcription returned empty — falling back to call log transcript');
                }
            }
            */
            console.log(`[Analysis] Re-transcribing recording: ${recordingFile}`);
            const wavBuffer = fs.readFileSync(recordingFile);
            const language = resolvePreferredTranscriptionLanguage(record, record.language || 'en-IN');
            const fullTranscript = await speechToText(wavBuffer, language);

            if (fullTranscript && fullTranscript.trim().length > 0) {
                const originalDialogue = record.dialogue || [];
                const originalAgentTexts = originalDialogue.filter(d => d.speaker === 'agent').map(d => d.text);

                record.reTranscribedText = fullTranscript;

                if (originalDialogue.length > 0) {
                    record._fullTranscript = fullTranscript;
                } else {
                    record.dialogue = [
                        { speaker: 'agent', text: originalAgentTexts.join(' ') || '' },
                        { speaker: 'user', text: fullTranscript },
                    ];
                }

                transcriptionSource = 'recording_retranscribed';
                console.log(`[Analysis] Re-transcription successful (${fullTranscript.length} chars)`);
            } else {
                console.warn('[Analysis] Re-transcription returned empty - falling back to call log transcript');
            }
        } catch (err) {
            console.error('[Analysis] Re-transcription failed:', err.message, '— falling back to call log transcript');
        }
    } else {
        console.log(`[Analysis] No recording found for ${callSid} — using call log transcript`);
    }

    if (fs.existsSync(recordingFile) && !shouldAttemptRecordingRetranscription(record)) {
        console.log(
            `[Analysis] Sync re-transcription skipped for ${callSid} ` +
            `(duration ${record.durationSeconds || 0}s exceeds ${MAX_SYNC_RETRANSCRIBE_SECONDS}s)`
        );
        transcriptionSource = 'call_log_skipped_long_recording';
    }

    // Run classified analysis (auto-detects if classificationId not provided)
    const analysis = analyzeCall(record, classificationId || null);

    // If we have a full re-transcription, enhance the analysis with it
    if (record._fullTranscript) {
        // Run additional keyword matching on the full re-transcribed text
        // This catches words that the real-time STT might have missed
        const resolvedClassificationId = classificationId || autoDetectClassification(record);
        const classificationType = getClassificationType(resolvedClassificationId);
        const positiveWords = classificationType?.keywords?.positive || DEFAULT_POSITIVE;
        const negativeWords = classificationType?.keywords?.negative || DEFAULT_NEGATIVE;
        const intentPatterns = classificationType?.intentPatterns || DEFAULT_INTENT_PATTERNS;
        const topicMap = classificationType?.topicMap || DEFAULT_TOPIC_MAP;

        // Enhance sentiment with full transcript
        const fullSentiment = detectSentiment(record._fullTranscript, positiveWords, negativeWords);
        if (fullSentiment.confidence !== 'low') {
            analysis.sentiment.reTranscribed = fullSentiment;
        }

        // Enhance intents — merge any new intents found from re-transcription
        const fullDialogue = [{ speaker: 'user', text: record._fullTranscript }];
        const extraIntents = detectUserIntents(fullDialogue, intentPatterns);
        const existingIntentNames = analysis.userIntents.map(i => i.intent);
        extraIntents.forEach(ei => {
            if (!existingIntentNames.includes(ei.intent)) {
                analysis.userIntents.push({ ...ei, source: 'retranscription' });
            }
        });

        // Enhance topics
        const extraTopics = extractTopics(fullDialogue, topicMap);
        const existingTopicNames = analysis.topicsDiscussed.map(t => t.topic);
        extraTopics.forEach(et => {
            if (!existingTopicNames.includes(et.topic)) {
                analysis.topicsDiscussed.push({ ...et, source: 'retranscription' });
            }
        });
    }

    // Add metadata
    analysis.metadata.transcriptionSource = transcriptionSource;
    analysis.metadata.recordingUrl = fs.existsSync(recordingFile)
        ? `${process.env.SERVER_URL || ''}/api/twilio/recording/${callSid}`
        : null;

    // Save analysis result (separate file per classification)
    const resolvedType = analysis.classification?.id || 'general';
    const analysisFile = path.join(ANALYSIS_DIR, `${callSid}_${resolvedType}.json`);
    fs.writeFileSync(analysisFile, JSON.stringify(analysis, null, 2));
    console.log(`[Analysis] 📊 Saved classified analysis: ${analysisFile} (type: ${resolvedType}, source: ${transcriptionSource})`);

    res.json(analysis);
});

/**
 * @openapi
 * /api/analysis/calls:
 *   get:
 *     summary: List all recorded calls
 *     description: |
 *       Returns a summary list of all call logs available for analysis, ordered by most recent first.
 *       Each entry includes recording availability status.
 *     tags:
 *       - Call Analysis
 *     parameters:
 *       - in: query
 *         name: agentId
 *         schema:
 *           type: string
 *         description: Filter by agent ID
 *       - in: query
 *         name: limit
 *         schema:
 *           type: integer
 *           default: 50
 *         description: Maximum number of results
 *     responses:
 *       200:
 *         description: List of call summaries
 */
router.get('/calls', (req, res) => {
    const { agentId, limit = 50 } = req.query;
    let calls = listCallLogs();

    if (agentId) {
        calls = calls.filter(c => c.agentId === agentId);
    }

    const summaries = calls.slice(0, Number(limit)).map(c => {
        const recordingFile = path.join(RECORDINGS_DIR, `${c.callSid}.wav`);
        const recordingReady = fs.existsSync(recordingFile);
        return {
            callSid: c.callSid,
            agentId: c.agentId,
            agentName: c.agentName,
            userId: c.userId,
            userName: c.userName,
            language: c.language,
            startedAt: c.startedAt,
            durationSeconds: c.durationSeconds,
            turnCount: c.turnCount,
            endReason: c.endReason,
            recordingReady,
            recordingUrl: recordingReady ? `${process.env.SERVER_URL || ''}/api/twilio/recording/${c.callSid}` : null,
        };
    });

    res.json({ total: summaries.length, calls: summaries });
});

/**
 * @openapi
 * /api/analysis/calls/{callSid}:
 *   get:
 *     summary: Full analysis of a specific call
 *     description: |
 *       Returns a detailed analysis of a single call. Optionally pass a `classificationId`
 *       query parameter to apply domain-specific analysis (e.g., banking, insurance, sales).
 *       Without a classification, the general analysis engine is used.
 *     tags:
 *       - Call Analysis
 *     parameters:
 *       - in: path
 *         name: callSid
 *         required: true
 *         schema:
 *           type: string
 *         description: The Twilio CallSid
 *       - in: query
 *         name: classificationId
 *         schema:
 *           type: string
 *         description: Optional classification type for domain-specific analysis
 *         example: "banking"
 *     responses:
 *       200:
 *         description: Full call analysis
 *         content:
 *           application/json:
 *             schema:
 *               type: object
 *               properties:
 *                 metadata:
 *                   type: object
 *                 classification:
 *                   type: object
 *                 summary:
 *                   type: string
 *                 outcome:
 *                   type: object
 *                 sentiment:
 *                   type: object
 *                 conversation:
 *                   type: object
 *                 userIntents:
 *                   type: array
 *                 topicsDiscussed:
 *                   type: array
 *                 keyMoments:
 *                   type: array
 *                 agentPerformance:
 *                   type: object
 *                 transcript:
 *                   type: array
 *       404:
 *         description: Call log not found
 */
router.get('/calls/:callSid', (req, res) => {
    const { classificationId } = req.query;
    const record = readCallLog(req.params.callSid);
    if (!record) {
        return res.status(404).json({ error: 'Call log not found', callSid: req.params.callSid });
    }

    // Validate classification if provided
    if (classificationId) {
        const classificationType = getClassificationType(classificationId);
        if (!classificationType) {
            const available = loadAnalysisTypes().map(t => t.id);
            return res.status(400).json({
                error: `Invalid classificationId: "${classificationId}"`,
                availableTypes: available,
            });
        }
    }

    const analysis = analyzeCall(record, classificationId || null);

    // Add recording URL if available
    const recordingFile = path.join(RECORDINGS_DIR, `${req.params.callSid}.wav`);
    if (fs.existsSync(recordingFile)) {
        analysis.metadata.recordingUrl = `${process.env.SERVER_URL || ''}/api/twilio/recording/${req.params.callSid}`;
    }

    res.json(analysis);
});

/**
 * @openapi
 * /api/analysis/overview:
 *   get:
 *     summary: Aggregate overview across all calls
 *     description: |
 *       Returns aggregate statistics across all recorded calls — total calls, average duration,
 *       outcome distribution, top intents, top topics, and average agent performance score.
 *       Optionally apply a classification type for domain-specific aggregate analysis.
 *     tags:
 *       - Call Analysis
 *     parameters:
 *       - in: query
 *         name: agentId
 *         schema:
 *           type: string
 *         description: Filter by agent ID
 *       - in: query
 *         name: classificationId
 *         schema:
 *           type: string
 *         description: Optional classification type for domain-specific analysis
 *     responses:
 *       200:
 *         description: Aggregate call analysis
 */
router.get('/overview', (req, res) => {
    const { agentId, classificationId } = req.query;
    let calls = listCallLogs();
    if (agentId) calls = calls.filter(c => c.agentId === agentId);

    if (calls.length === 0) {
        return res.json({ totalCalls: 0, message: 'No call data available yet.' });
    }

    const analyses = calls.map(c => analyzeCall(c, classificationId || null));

    // Aggregate metrics
    const totalCalls = analyses.length;
    const avgDuration = Math.round(analyses.reduce((s, a) => s + a.metadata.durationSeconds, 0) / totalCalls);
    const avgPerformance = Math.round(analyses.reduce((s, a) => s + a.agentPerformance.overallScore, 0) / totalCalls);

    // Outcome distribution
    const outcomeCounts = {};
    analyses.forEach(a => {
        const key = a.outcome.label;
        outcomeCounts[key] = (outcomeCounts[key] || 0) + 1;
    });
    const outcomeDistribution = Object.entries(outcomeCounts)
        .map(([label, count]) => ({ label, count, pct: `${Math.round((count / totalCalls) * 100)}%` }))
        .sort((a, b) => b.count - a.count);

    // Conversion rate
    const convertedCount = analyses.filter(a => a.outcome.result === 'converted').length;
    const conversionRate = `${Math.round((convertedCount / totalCalls) * 100)}%`;

    // Sentiment distribution
    const sentimentCounts = {};
    analyses.forEach(a => {
        const key = a.sentiment.overall.label;
        sentimentCounts[key] = (sentimentCounts[key] || 0) + 1;
    });

    // Top intents
    const intentCounts = {};
    analyses.forEach(a => a.userIntents.forEach(i => { intentCounts[i.intent] = (intentCounts[i.intent] || 0) + 1; }));
    const topIntents = Object.entries(intentCounts)
        .sort((a, b) => b[1] - a[1])
        .slice(0, 5)
        .map(([intent, count]) => ({ intent: intent.replace(/_/g, ' '), count }));

    // Top topics
    const topicCounts = {};
    analyses.forEach(a => a.topicsDiscussed.forEach(t => { topicCounts[t.topic] = (topicCounts[t.topic] || 0) + 1; }));
    const topTopics = Object.entries(topicCounts)
        .sort((a, b) => b[1] - a[1])
        .slice(0, 5)
        .map(([topic, count]) => ({ topic, count }));

    // Grade distribution
    const gradeCounts = { A: 0, B: 0, C: 0, D: 0 };
    analyses.forEach(a => { gradeCounts[a.agentPerformance.grade] = (gradeCounts[a.agentPerformance.grade] || 0) + 1; });

    // Recording stats
    const recordingsAvailable = calls.filter(c => {
        const recordingFile = path.join(RECORDINGS_DIR, `${c.callSid}.wav`);
        return fs.existsSync(recordingFile);
    }).length;

    res.json({
        totalCalls,
        recordingsAvailable,
        classification: classificationId || 'general',
        avgDurationSeconds: avgDuration,
        avgDurationFormatted: avgDuration >= 60 ? `${Math.floor(avgDuration / 60)}m ${avgDuration % 60}s` : `${avgDuration}s`,
        conversionRate,
        outcomeDistribution,
        sentimentDistribution: Object.entries(sentimentCounts).map(([label, count]) => ({ label, count, pct: `${Math.round((count / totalCalls) * 100)}%` })),
        agentPerformance: {
            averageScore: avgPerformance,
            averageGrade: avgPerformance >= 80 ? 'A' : avgPerformance >= 65 ? 'B' : avgPerformance >= 50 ? 'C' : 'D',
            gradeDistribution: gradeCounts,
        },
        topIntents,
        topTopics,
    });
});

router.__test__ = {
    evaluateAgentPerformance,
    shouldAttemptRecordingRetranscription,
};

module.exports = router;
