from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass(slots=True)
class AppSettings:
    service_root: Path
    data_dir: Path
    audio_dir: Path
    analysis_dir: Path
    static_dir: Path
    source_calls_dir: Path
    source_recordings_dir: Path
    analysis_types_path: Path
    prd_agents_path: Path
    gemini_api_key: str
    gemini_transcription_model: str
    gemini_report_model: str
    transcription_temperature: float
    report_temperature: float
    transcription_max_output_tokens: int
    report_max_output_tokens: int
    upload_poll_timeout_seconds: int
    upload_poll_interval_seconds: float
    cleanup_uploaded_files: bool
    cors_allowed_origins: list[str]

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.analysis_dir.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    service_root = Path(__file__).resolve().parents[1]
    env_candidates = [
        service_root / ".env",
        service_root.parent / "prd-pipecat" / ".env",
        service_root.parent / ".env",
    ]
    for env_file in env_candidates:
        if env_file.exists():
            load_dotenv(env_file, override=False)

    data_dir = Path(os.getenv("ANALYSIS_DATA_DIR", service_root / "data")).resolve()
    audio_dir = Path(os.getenv("ANALYSIS_AUDIO_DIR", data_dir / "audio")).resolve()
    analysis_dir = Path(os.getenv("ANALYSIS_OUTPUT_DIR", data_dir / "analysis")).resolve()
    repo_root = service_root.parent
    default_source_data = repo_root / "backend" / "data"
    default_gemini_model = os.getenv("GEMINI_TRANSCRIPTION_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    default_gemini_report_model = "gemini-3.1-pro-preview"

    settings = AppSettings(
        service_root=service_root,
        data_dir=data_dir,
        audio_dir=audio_dir,
        analysis_dir=analysis_dir,
        static_dir=(service_root / "app" / "static").resolve(),
        source_calls_dir=Path(os.getenv("SOURCE_CALLS_DIR", default_source_data / "calls")).resolve(),
        source_recordings_dir=Path(os.getenv("SOURCE_RECORDINGS_DIR", default_source_data / "recordings")).resolve(),
        analysis_types_path=Path(os.getenv("ANALYSIS_TYPES_PATH", default_source_data / "analysis_types.json")).resolve(),
        prd_agents_path=Path(os.getenv("PRD_AGENTS_PATH", repo_root / "prd-pipecat" / "data" / "agents_prd.json")).resolve(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_transcription_model=default_gemini_model,
        gemini_report_model=os.getenv("GEMINI_REPORT_MODEL", default_gemini_report_model).strip() or default_gemini_report_model,
        transcription_temperature=float(os.getenv("GEMINI_TRANSCRIPTION_TEMPERATURE", "0")),
        report_temperature=float(os.getenv("GEMINI_REPORT_TEMPERATURE", "0.2")),
        transcription_max_output_tokens=int(os.getenv("GEMINI_TRANSCRIPTION_MAX_OUTPUT_TOKENS", "16384")),
        report_max_output_tokens=int(os.getenv("GEMINI_REPORT_MAX_OUTPUT_TOKENS", "8192")),
        upload_poll_timeout_seconds=int(os.getenv("GEMINI_UPLOAD_POLL_TIMEOUT_SECONDS", "180")),
        upload_poll_interval_seconds=float(os.getenv("GEMINI_UPLOAD_POLL_INTERVAL_SECONDS", "2")),
        cleanup_uploaded_files=os.getenv("GEMINI_CLEANUP_UPLOADED_FILES", "true").strip().lower() not in {"0", "false", "no"},
        cors_allowed_origins=_split_csv(os.getenv("CORS_ALLOWED_ORIGINS")) or ["*"],
    )
    settings.ensure_directories()
    return settings
