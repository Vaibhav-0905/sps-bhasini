from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .catalog import load_analysis_profiles
from .config import AppSettings
from .schemas import ExternalCallQCResponse, SourceCallSummary


class AnalysisStore:
    def __init__(self, settings: AppSettings):
        self.settings = settings

    def save_audio_bytes(self, call_id: str, filename: str, payload: bytes) -> Path:
        suffix = Path(filename or f"{call_id}.audio").suffix or ".audio"
        target = self.settings.audio_dir / f"{call_id}{suffix}"
        target.write_bytes(payload)
        return target

    def copy_audio_file(self, call_id: str, source_path: Path) -> Path:
        target = self.settings.audio_dir / f"{call_id}{source_path.suffix or '.audio'}"
        shutil.copyfile(source_path, target)
        return target

    def analysis_path(self, call_id: str) -> Path:
        return self.settings.analysis_dir / f"{call_id}.json"

    def save_analysis(self, call_id: str, analysis: ExternalCallQCResponse) -> Path:
        target = self.analysis_path(call_id)
        target.write_text(analysis.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
        return target

    def load_analysis(self, call_id: str) -> ExternalCallQCResponse | None:
        path = self.analysis_path(call_id)
        if not path.exists():
            return None
        return ExternalCallQCResponse.model_validate_json(path.read_text(encoding="utf-8"))

    def list_analyses(self, limit: int = 100, agent_id: str | None = None) -> list[ExternalCallQCResponse]:
        items: list[ExternalCallQCResponse] = []
        for path in self.settings.analysis_dir.glob("*.json"):
            try:
                payload = ExternalCallQCResponse.model_validate_json(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            items.append(payload)
        items.sort(key=lambda item: item.audio_file[0].name if item.audio_file else "", reverse=True)
        return items[:limit]

    def list_analysis_summaries(self, limit: int = 100, agent_id: str | None = None) -> list[dict[str, Any]]:
        return [item.model_dump(by_alias=True) for item in self.list_analyses(limit=limit, agent_id=agent_id)]

    def load_analysis_types(self) -> list[dict[str, Any]]:
        return load_analysis_profiles(
            str(self.settings.analysis_types_path),
            str(self.settings.prd_agents_path),
        )

    def load_source_call(self, call_id: str) -> dict[str, Any] | None:
        path = self.settings.source_calls_dir / f"{call_id}.json"
        if not path.exists():
            return None
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def list_source_calls(self, limit: int = 20) -> list[SourceCallSummary]:
        items: list[SourceCallSummary] = []
        if not self.settings.source_calls_dir.exists():
            return items
        for path in sorted(self.settings.source_calls_dir.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            items.append(
                SourceCallSummary(
                    callId=str(payload.get("callSid") or path.stem),
                    agentId=payload.get("agentId"),
                    agentName=payload.get("agentName"),
                    userId=payload.get("userId"),
                    userName=payload.get("userName"),
                    language=payload.get("language"),
                    startedAt=payload.get("startedAt"),
                    durationSeconds=payload.get("durationSeconds"),
                    recordingReady=bool((self.settings.source_recordings_dir / f"{path.stem}.wav").exists() or payload.get("recordingReady")),
                )
            )
            if len(items) >= limit:
                break
        return items
