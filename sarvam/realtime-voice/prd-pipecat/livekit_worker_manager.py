from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

from loguru import logger


class LiveKitWorkerManager:
    """Owns the embedded LiveKit worker process used by the FastAPI app."""

    def __init__(self, *, repo_dir: Path, script_name: str = "livekit_agent.py") -> None:
        self._repo_dir = repo_dir
        self._script_name = script_name
        self._procs: list[subprocess.Popen] = []

    @property
    def process(self) -> Optional[subprocess.Popen]:
        return self._procs[0] if self._procs else None

    @property
    def processes(self) -> list[subprocess.Popen]:
        return list(self._procs)

    @staticmethod
    def _worker_count() -> int:
        try:
            return max(1, int(os.getenv("LIVEKIT_WORKER_COUNT", "1")))
        except ValueError:
            return 1

    async def start(self) -> None:
        self._procs = [proc for proc in self._procs if proc.poll() is None]
        worker_count = self._worker_count()
        if len(self._procs) >= worker_count:
            logger.info(
                "LiveKit agent workers already running pids={}",
                [proc.pid for proc in self._procs],
            )
            return

        if not all([os.getenv("LIVEKIT_URL"), os.getenv("LIVEKIT_API_KEY"), os.getenv("LIVEKIT_API_SECRET")]):
            logger.warning("LiveKit worker NOT started: missing LIVEKIT_URL, LIVEKIT_API_KEY, or LIVEKIT_API_SECRET")
            return

        agent_script = str(self._repo_dir / self._script_name)
        base_port = int(os.getenv("LIVEKIT_AGENT_HTTP_PORT", "8081"))
        logger.info(
            "Starting LiveKit agent workers count={} base_port={}",
            worker_count,
            base_port,
        )
        while len(self._procs) < worker_count:
            index = len(self._procs)
            env = os.environ.copy()
            env["LIVEKIT_AGENT_HTTP_PORT"] = str(base_port + index)
            env["PRD_DOTENV_OVERRIDE"] = "false"
            proc = subprocess.Popen(
                [sys.executable, agent_script, "start"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=str(self._repo_dir),
                env=env,
            )
            self._procs.append(proc)
            logger.info(
                "LiveKit agent worker started as subprocess pid={} index={} port={}",
                proc.pid,
                index,
                base_port + index,
            )
            threading.Thread(
                target=self._stream_output,
                args=(proc, index),
                name=f"livekit-worker-output-{index}",
                daemon=True,
            ).start()

    async def stop(self) -> None:
        for proc in self._procs:
            if proc.poll() is not None:
                continue
            logger.info("Stopping LiveKit agent worker pid={}", proc.pid)
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            logger.info("LiveKit agent worker stopped pid={}", proc.pid)
        self._procs = []

    def _stream_output(self, proc: Optional[subprocess.Popen] = None, index: int = 0) -> None:
        proc = proc or self.process
        if not proc or not proc.stdout:
            return

        for raw_line in proc.stdout:
            text = raw_line.decode("utf-8", errors="replace").rstrip()
            if text:
                logger.info("[livekit-worker:{}] {}", index, text)

        code = proc.wait()
        if code != 0:
            logger.error("LiveKit agent worker exited with code {}", code)
        else:
            logger.info("LiveKit agent worker exited cleanly")
