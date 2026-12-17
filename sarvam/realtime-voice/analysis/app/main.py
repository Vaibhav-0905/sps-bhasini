from __future__ import annotations

import ast
import json
import mimetypes
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
from fastapi.openapi.utils import get_openapi
from google.genai.errors import APIError
from pydantic import ValidationError
from starlette.responses import HTMLResponse
from starlette.staticfiles import StaticFiles
import swagger_ui_bundle

from .config import get_settings
from .engine import AnalysisEngine
from .schemas import AnalysisRequest, DialogueTurnInput, ExternalCallQCResponse
from .storage import AnalysisStore


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    store = AnalysisStore(settings)
    engine = AnalysisEngine(settings, store)
    app.state.settings = settings
    app.state.store = store
    app.state.engine = engine
    yield


app = FastAPI(
    title="Actionabl Call Analysis Agent",
    version="1.0.0",
    summary="Gemini-powered multilingual call transcription, English normalization, reporting, and dashboard analytics.",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)
# Keep the generated schema on OpenAPI 3.0.x so it remains compatible
# with the older Swagger UI bundle served by this app.
app.openapi_version = "3.0.3"

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allowed_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount(
    "/_static/swagger",
    StaticFiles(directory=swagger_ui_bundle.swagger_ui_path),
    name="swagger_static",
)


def _engine(request: Request) -> AnalysisEngine:
    return request.app.state.engine


def _resolve_upload_filename(audio_file: UploadFile) -> str:
    filename = (audio_file.filename or "").strip()
    if filename:
        return filename

    content_type = str(audio_file.content_type or "").strip().lower()
    guessed_extension = mimetypes.guess_extension(content_type) if content_type.startswith("audio/") else None
    return f"call{guessed_extension or '.audio'}"


def _parse_transcript_form_field(transcript: str | None) -> list[DialogueTurnInput]:
    raw_value = str(transcript or "").strip()
    if not raw_value:
        return []

    console_objects = _extract_console_style_objects(raw_value)
    if console_objects:
        parsed_items: list[DialogueTurnInput] = []
        for index, item in enumerate(console_objects):
            try:
                parsed_items.append(DialogueTurnInput.model_validate(item))
            except ValidationError as exc:
                raise ValueError(f"`transcript[{index}]` is invalid: {exc.errors()[0]['msg']}") from exc
        return parsed_items

    try:
        payload = json.loads(raw_value)
    except json.JSONDecodeError as exc:
        payload = _parse_javascript_like_array(raw_value)
        if payload is None:
            raise ValueError("`transcript` must be valid JSON representing an array of transcript objects.") from exc

    if not isinstance(payload, list):
        raise ValueError("`transcript` must be a JSON array of transcript objects.")

    parsed_items: list[DialogueTurnInput] = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            raise ValueError(f"`transcript[{index}]` must be an object.")
        try:
            parsed_items.append(DialogueTurnInput.model_validate(item))
        except ValidationError as exc:
            raise ValueError(f"`transcript[{index}]` is invalid: {exc.errors()[0]['msg']}") from exc
    return parsed_items


def _extract_console_style_objects(raw_value: str) -> list[dict]:
    objects: list[dict] = []
    for line in raw_value.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("length:") or stripped.startswith("[[Prototype]]"):
            continue
        match = re.match(r"^\d+:\s*(\{.*\})$", stripped)
        if not match:
            continue
        parsed = _parse_javascript_like_object(match.group(1))
        if isinstance(parsed, dict):
            objects.append(parsed)
    return objects


def _parse_javascript_like_array(raw_value: str) -> list[dict] | None:
    candidate = raw_value.strip()
    start = candidate.find("[")
    end = candidate.rfind("]")
    if start == -1 or end <= start:
        return None

    extracted = candidate[start : end + 1]
    parsed = _parse_python_literal_candidate(extracted)
    return parsed if isinstance(parsed, list) else None


def _parse_javascript_like_object(raw_value: str) -> dict | None:
    parsed = _parse_python_literal_candidate(raw_value.strip())
    return parsed if isinstance(parsed, dict) else None


def _parse_python_literal_candidate(raw_value: str):
    candidate = re.sub(r"([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)", r'\1"\2"\3', raw_value)
    candidate = re.sub(r"\btrue\b", "True", candidate, flags=re.IGNORECASE)
    candidate = re.sub(r"\bfalse\b", "False", candidate, flags=re.IGNORECASE)
    candidate = re.sub(r"\bnull\b", "None", candidate, flags=re.IGNORECASE)
    try:
        return ast.literal_eval(candidate)
    except (SyntaxError, ValueError):
        return None


def _downgrade_file_schemas_for_swagger(schema: object) -> None:
    if isinstance(schema, dict):
        if schema.get("type") == "string" and "contentMediaType" in schema:
            schema.pop("contentMediaType", None)
            schema["format"] = "binary"
        for value in schema.values():
            _downgrade_file_schemas_for_swagger(value)
    elif isinstance(schema, list):
        for item in schema:
            _downgrade_file_schemas_for_swagger(item)


def custom_openapi() -> dict:
    if app.openapi_schema:
        return app.openapi_schema

    schema = get_openapi(
        title=app.title,
        version=app.version,
        summary=app.summary,
        description=app.description,
        routes=app.routes,
    )
    schema["openapi"] = "3.0.3"
    _downgrade_file_schemas_for_swagger(schema)
    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = custom_openapi


@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui_html() -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=f"{app.title} - Swagger UI",
        oauth2_redirect_url=app.swagger_ui_oauth2_redirect_url,
        swagger_js_url="/_static/swagger/swagger-ui-bundle.js",
        swagger_css_url="/_static/swagger/swagger-ui.css",
        swagger_favicon_url="/_static/swagger/favicon-32x32.png",
    )


@app.get(app.swagger_ui_oauth2_redirect_url, include_in_schema=False)
async def swagger_ui_redirect() -> HTMLResponse:
    return get_swagger_ui_oauth2_redirect_html()


@app.post("/api/v1/analysis/analyze", response_model=ExternalCallQCResponse)
async def analyze_upload(
    request: Request,
    audio_file: UploadFile = File(..., description="Audio recording to analyze"),
    transcript: str | None = Form(
        default=None,
        description=(
            "Optional JSON array of transcript objects. "
            "Each object can include speaker/text or Actionabl-style Speker/Text fields, "
            "plus optional language, source, atMs, voice_start_time, and voice_end_time."
        ),
    ),
) -> ExternalCallQCResponse:
    try:
        audio_bytes = await audio_file.read()
        if not audio_bytes:
            raise ValueError("Uploaded audio file is empty.")
        if audio_file.content_type and not str(audio_file.content_type).lower().startswith("audio/"):
            raise ValueError("Uploaded file must be an audio file.")

        payload = AnalysisRequest(
            source="uploaded_audio",
            persist=True,
            dialogue=_parse_transcript_form_field(transcript),
        )
        return await _engine(request).analyze_request(
            payload,
            audio_bytes=audio_bytes,
            audio_filename=_resolve_upload_filename(audio_file),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except APIError as exc:
        raise HTTPException(status_code=502, detail=f"Gemini API request failed: {exc}") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
