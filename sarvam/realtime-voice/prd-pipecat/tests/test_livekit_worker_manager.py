import asyncio
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from livekit_worker_manager import LiveKitWorkerManager


class LiveKitWorkerManagerTests(unittest.TestCase):
    def test_start_skips_worker_when_livekit_credentials_are_missing(self):
        repo_dir = Path("C:/repo")
        manager = LiveKitWorkerManager(repo_dir=repo_dir)

        with patch.dict(os.environ, {}, clear=True), patch("livekit_worker_manager.subprocess.Popen") as popen:
            asyncio.run(manager.start())

        popen.assert_not_called()
        self.assertIsNone(manager.process)

    def test_start_launches_worker_with_existing_livekit_credentials(self):
        repo_dir = Path("C:/repo")
        manager = LiveKitWorkerManager(repo_dir=repo_dir)
        proc = Mock()
        proc.pid = 1234
        proc.poll.return_value = None
        proc.stdout = None

        env = {
            "LIVEKIT_URL": "wss://example.livekit.cloud",
            "LIVEKIT_API_KEY": "key",
            "LIVEKIT_API_SECRET": "secret",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("livekit_worker_manager.subprocess.Popen", return_value=proc) as popen,
            patch("livekit_worker_manager.threading.Thread") as thread,
        ):
            asyncio.run(manager.start())

        popen.assert_called_once()
        args, kwargs = popen.call_args
        self.assertEqual(args[0], [sys.executable, str(repo_dir / "livekit_agent.py"), "start"])
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
        self.assertEqual(kwargs["cwd"], str(repo_dir))
        self.assertEqual(kwargs["env"]["LIVEKIT_AGENT_HTTP_PORT"], "8081")
        self.assertEqual(kwargs["env"]["PRD_DOTENV_OVERRIDE"], "false")
        thread.assert_called_once()
        thread.return_value.start.assert_called_once_with()
        self.assertIs(manager.process, proc)

    def test_start_launches_configured_worker_count_on_sequential_ports(self):
        repo_dir = Path("C:/repo")
        manager = LiveKitWorkerManager(repo_dir=repo_dir)
        procs = []
        for pid in (1234, 1235, 1236):
            proc = Mock()
            proc.pid = pid
            proc.poll.return_value = None
            proc.stdout = None
            procs.append(proc)

        env = {
            "LIVEKIT_URL": "wss://example.livekit.cloud",
            "LIVEKIT_API_KEY": "key",
            "LIVEKIT_API_SECRET": "secret",
            "LIVEKIT_WORKER_COUNT": "3",
            "LIVEKIT_AGENT_HTTP_PORT": "3003",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("livekit_worker_manager.subprocess.Popen", side_effect=procs) as popen,
            patch("livekit_worker_manager.threading.Thread"),
        ):
            asyncio.run(manager.start())

        self.assertEqual(popen.call_count, 3)
        ports = [call.kwargs["env"]["LIVEKIT_AGENT_HTTP_PORT"] for call in popen.call_args_list]
        self.assertEqual(ports, ["3003", "3004", "3005"])
        self.assertTrue(all(call.kwargs["env"]["PRD_DOTENV_OVERRIDE"] == "false" for call in popen.call_args_list))
        self.assertEqual(manager.processes, procs)

    def test_start_is_idempotent_when_worker_is_already_running(self):
        manager = LiveKitWorkerManager(repo_dir=Path("C:/repo"))
        proc = Mock()
        proc.pid = 1234
        proc.poll.return_value = None
        manager._procs = [proc]

        with patch("livekit_worker_manager.subprocess.Popen") as popen:
            asyncio.run(manager.start())

        popen.assert_not_called()

    def test_stop_terminates_running_worker(self):
        manager = LiveKitWorkerManager(repo_dir=Path("C:/repo"))
        proc = Mock()
        proc.pid = 1234
        proc.poll.return_value = None
        manager._procs = [proc]

        asyncio.run(manager.stop())

        proc.terminate.assert_called_once_with()
        proc.wait.assert_called_once_with(timeout=5)
        proc.kill.assert_not_called()
        self.assertIsNone(manager.process)

    def test_stop_kills_worker_after_timeout(self):
        manager = LiveKitWorkerManager(repo_dir=Path("C:/repo"))
        proc = Mock()
        proc.pid = 1234
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired(cmd="livekit_agent.py", timeout=5)
        manager._procs = [proc]

        asyncio.run(manager.stop())

        proc.terminate.assert_called_once_with()
        proc.kill.assert_called_once_with()
        self.assertIsNone(manager.process)

    def test_stream_output_drains_worker_stdout_until_exit(self):
        manager = LiveKitWorkerManager(repo_dir=Path("C:/repo"))
        proc = Mock()
        proc.stdout = [b"first line\n", b"second line\n"]
        proc.wait.return_value = 0
        manager._procs = [proc]

        manager._stream_output()

        proc.wait.assert_called_once_with()

    def test_stream_output_handles_missing_stdout(self):
        manager = LiveKitWorkerManager(repo_dir=Path("C:/repo"))
        proc = Mock()
        proc.stdout = None
        proc.poll.return_value = 1
        manager._procs = [proc]

        manager._stream_output()

        proc.poll.assert_not_called()

    def test_stream_output_logs_nonzero_exit(self):
        manager = LiveKitWorkerManager(repo_dir=Path("C:/repo"))
        proc = Mock()
        proc.stdout = [b"failure\n"]
        proc.wait.return_value = 1
        manager._procs = [proc]

        manager._stream_output()

        proc.wait.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
