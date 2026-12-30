"""The server loop hands completed refresh events to the durable queue."""

import importlib.util
import io
import json
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SPEC = importlib.util.spec_from_file_location(
    "server_refresh_loop", SCRIPTS / "server-refresh-loop.py"
)
assert SPEC is not None and SPEC.loader is not None
sys.path.insert(0, str(SCRIPTS))
loop = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(loop)


class RefreshLoopTests(unittest.TestCase):
    def test_exports_retry_on_the_next_interval_after_a_failed_publish(self):
        stop = threading.Event()
        results = [
            subprocess.CompletedProcess(args=[], returncode=1),
            subprocess.CompletedProcess(args=[], returncode=0),
        ]

        def publish(*args, **kwargs):
            result = results.pop(0)
            if not results:
                stop.set()
            return result

        with (
            patch.object(loop.subprocess, "run", side_effect=publish) as run,
            patch.object(stop, "wait") as wait,
        ):
            loop.publish_exports_loop(stop)

        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0], [str(loop.PYTHON), "-B", str(loop.PUBLISH_EXPORTS)])
        self.assertEqual(run.call_args.kwargs["env"]["PYTHONPATH"], str(loop.ROOT / "src"))
        wait.assert_called_with(60)

    def test_completed_ticker_event_is_queued_for_all_market_refreshes(self):
        event = {
            "source": "xetra", "ticker": "GXI.DE", "session": "2026-12-18",
        }
        output = (
            "REFRESH_TICKER " + json.dumps(event) + "\n"
            + json.dumps({"source": "xetra", "completed": True}) + "\n"
        )
        commands = []

        class FakeProcess:
            stdout = io.StringIO(output)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def wait(self):
                return 0

        def popen(command, **kwargs):
            self.assertEqual(kwargs["env"]["STOCK_SCREENER_QUEUE_SESSION"], "1")
            self.assertNotIn("STOCK_SCREENER_EMIT_TICKER_EVENTS", kwargs["env"])
            commands.append(command)
            return FakeProcess()

        with (
            patch.object(loop.subprocess, "Popen", side_effect=popen),
            patch.object(loop, "enqueue_ticker") as enqueue,
        ):
            self.assertEqual(loop.refresh_once(), 0)
        enqueue.assert_called_once_with("xetra", "GXI.DE", "2026-12-18")
        self.assertIn("--stream-dslx", commands[0])
        self.assertIn("--discover-listings", commands[0])
        self.assertEqual(
            commands[0][-6:], ["--sources", "xetra", "sweden", "nasdaq", "norway", "denmark"]
        )


if __name__ == "__main__":
    unittest.main()
