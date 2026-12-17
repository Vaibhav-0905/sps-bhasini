# Actionabl Call Analysis API

## Overview

This API is the Actionabl integration endpoint for call QA analysis.

It accepts a single audio file upload and can also accept a transcript object array alongside the audio. It returns the final QA JSON response in the format required by the current Actionabl workflow.

## Base URL

Example local base URL:

```text
http://127.0.0.1:8000
```

## Endpoint

```http
POST /api/v1/analysis/analyze
```

## Request

Content type:

```text
multipart/form-data
```

Required form field:

- `audio_file`: WAV audio file

Optional form field:

- `transcript`: JSON array of transcript entry objects

Notes:

- No additional form fields are required beyond `audio_file`.
- The file should be sent as an audio file, such as `.wav`, `.mp3`, `.m4a`, `.ogg`, or `.flac`.
- When `transcript` is supplied, it must be valid JSON and should be sent as a plain multipart text field.
- If the transcript comes from frontend JavaScript, send `JSON.stringify(p.transcript)` rather than a raw object/console dump.
- Each transcript entry may contain:
  - `speaker` (string) such as `agent`, `user`, `customer`, or `caller`
  - `text` (string)
  - `language` (string) such as `en-IN`
  - `source` (string) such as `realtime_stt`
  - `atMs` (number) timestamp in milliseconds
- Actionabl upload payloads are also accepted with:
  - `Speker` (string) such as `SPEAKER_01` or `SPEAKER_00`
  - `Text` (string)
  - `voice_start_time` (number, optional, seconds)
  - `voice_end_time` (number, optional, seconds)
- `voice_start_time` and `voice_end_time` are optional. If they are missing, the analysis still uses `Speker` and `Text`.
- `SPEAKER_01` is treated as `agent` and `SPEAKER_00` is treated as `user` to match the existing Actionabl export contract.

### cURL Example

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/analysis/analyze" \
  -H "accept: application/json" \
  -F "audio_file=@sample.mp3;type=audio/mpeg" \
  -F 'transcript=[{"speaker":"agent","text":"Hello, I am calling from support.","language":"en-IN","source":"realtime_stt","atMs":0},{"speaker":"user","text":"Yes, please continue.","language":"en-IN","source":"realtime_stt","atMs":1850}]'
```

### PowerShell Example

```powershell
curl.exe -X POST "http://127.0.0.1:8000/api/v1/analysis/analyze" `
  -H "accept: application/json" `
  -F "audio_file=@C:\path\to\sample.m4a;type=audio/mp4" `
  -F "transcript=[{\"speaker\":\"agent\",\"text\":\"Hello, I am calling from support.\",\"language\":\"en-IN\",\"source\":\"realtime_stt\",\"atMs\":0},{\"speaker\":\"user\",\"text\":\"Yes, please continue.\",\"language\":\"en-IN\",\"source\":\"realtime_stt\",\"atMs\":1850}]"
```

### Frontend Example

```javascript
const formData = new FormData();
formData.append("audio_file", file);
formData.append("transcript", JSON.stringify(p.transcript));
```

Example accepted Actionabl transcript payload:

```json
[
  {
    "Speker": "SPEAKER_01",
    "voice_start_time": 0,
    "voice_end_time": 3.45,
    "Text": "Good morning, [inaudible] here from [inaudible]..."
  },
  {
    "Speker": "SPEAKER_00",
    "Text": "Okay, what?"
  }
]
```

## Response

The API returns a single JSON object with this top-level structure:

```json
{
  "audio_file": [],
  "detectedlanguage": "hi",
  "transcript": "",
  "translation": "",
  "api_response": {
    "transcription": [],
    "pauses": {
      "segments": [],
      "total_duration": 0.0
    },
    "sentiment": "Neutral",
    "summary": "",
    "scorecard": {
      "detailed_scores": {
        "call_management": {},
        "communication_skills": {},
        "compliance_security": {},
        "problem_resolution": {},
        "process_adherence": {}
      },
      "missing_parameters": [],
      "total_qa_score": 0.0,
      "scoring_scale": "1-5, 5 being highest"
    }
  },
  "audio_sentiment": "Neutral",
  "transciptions": [],
  "call_management": {},
  "summary": "",
  "communication_skills_details": {},
  "compliance_security": {},
  "problem_resolution": {},
  "process_adherence": {},
  "scoring_scale": "1-5, 5 being highest",
  "total_qa_score": 0.0,
  "qc_hitl_check_qc_review": true,
  "training_recommendations": 1,
  "ai_feedback": {
    "overall_feedback": "",
    "bot_feedback": "",
    "customer_experience_feedback": ""
  },
  "transcript_input_review": {
    "provided": true,
    "used_as_hint": true,
    "source_of_truth": "audio",
    "accuracy": "partially_accurate",
    "match_score": 0.82,
    "input_turns": 5,
    "final_turns": 5,
    "accepted_turns": 3,
    "modified_turns": 2,
    "added_turns": 0,
    "removed_turns": 0,
    "summary": "The provided transcript was useful as a supporting hint, but the final transcript was corrected against the audio."
  }
}
```

## Response Notes

- `audio_file` contains uploaded file metadata.
- `detectedlanguage` is the detected primary language code.
- `transcript` contains the original transcript text.
- `translation` contains the English transcript.
- `api_response.transcription` contains timestamped utterances.
- `api_response.pauses` contains detected silence gaps.
- `ai_feedback.overall_feedback` contains a professional AI-written overall assessment of the call.
- `ai_feedback.bot_feedback` contains professional feedback focused on bot or agent performance.
- `ai_feedback.customer_experience_feedback` contains professional feedback focused on the customer experience.
- `transcript_input_review` explains whether the supplied transcript matched the audio, how much was accepted or corrected, and confirms that audio remains the source of truth when both are provided.
- `api_response.scorecard` contains QA scoring details.
- `transciptions` is intentionally spelled as shown because it matches the required downstream contract.

## Error Handling

Possible responses:

- `400 Bad Request`: invalid or empty upload
- `404 Not Found`: source asset not found during import flows
- `503 Service Unavailable`: upstream processing or model dependency error

## Operational Requirements

Required environment variable:

- `GEMINI_API_KEY`

## Swagger

Swagger UI is available at:

```text
/docs
```

The upload field accepts direct audio file selection from the browser.

## Integration Summary

Actionabl only needs to:

1. Send an audio file in `audio_file`
2. Optionally send the transcript object array in `transcript`
3. Read the returned JSON
4. Use the returned fields exactly as provided
