# Actionabl Call Analysis Agent

This folder contains a standalone Python analysis service for multilingual call recordings.

It is designed for the Actionabl deployment use case:

- start from a raw WAV file or an existing saved call
- transcribe the call with Gemini
- translate every segment into English
- generate a structured professional report
- include an AI-written professional overall call feedback field
- store the result for retrieval and dashboard analytics
- expose API responses that Actionabl can render inside their own platform

Detailed Actionabl integration documentation is available in `ACTIONABL_API_DOCUMENTATION.md`.

## Endpoints

- `POST /api/v1/analysis/analyze`
- `POST /api/v1/analysis/import/{call_id}`
- `GET /api/v1/analysis/calls`
- `GET /api/v1/analysis/calls/{call_id}`
- `GET /api/v1/analysis/overview`
- `GET /api/v1/source/calls`

`POST /api/v1/analysis/analyze` accepts direct audio file uploads such as `.wav`, `.mp3`, `.m4a`, `.ogg`, and other audio formats. It can also accept an optional `transcript` multipart field containing a JSON array of transcript objects, including the Actionabl upload shape with `Speker`, `Text`, and optional `voice_start_time` / `voice_end_time`.

The response now includes `transcript_input_review`, which tells you whether the supplied transcript matched the audio, how much was accepted or corrected, and whether audio was treated as the source of truth.

## Setup

```powershell
cd C:\Users\FeatSystems\Downloads\sps-bhasini\sarvam\realtime-voice\analysis
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Fill `.env` with your paid `GEMINI_API_KEY`.

## Run

```powershell
cd C:\Users\FeatSystems\Downloads\sps-bhasini\sarvam\realtime-voice\analysis
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8001
```

Open:

- Swagger UI: `http://localhost:8001/docs`
- OpenAPI schema: `http://localhost:8001/openapi.json`

## Swagger Test

Open `http://localhost:8001/docs`.

- choose the audio file in `audio_file`
- optionally paste the transcript JSON array into `transcript`
- click `Execute`
- Swagger will show the JSON analysis response

You can also import an existing saved repo call without uploading:

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8001/api/v1/analysis/import/CA14c28d8870cb572c0b3fccdc1e2e30d2
```

## Notes

- The default configuration reads source calls from `../backend/data/calls` and recordings from `../backend/data/recordings`.
- Uploaded audio is written to `analysis/data/audio`.
- Final reports are written to `analysis/data/analysis`.
- The report is always written in English, even when the call language is not English.
