"""The server loop hands completed refresh events to the durable queue."""

import importlib.util
import io
import json
import sys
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
            self.assertEqual(kwargs["env"]["ETF_SCREENER_QUEUE_SESSION"], "1")
            self.assertNotIn("ETF_SCREENER_EMIT_TICKER_EVENTS", kwargs["env"])
            commands.append(command)
            return FakeProcess()

        with (
            patch.object(loop.subprocess, "Popen", side_effect=popen),
            patch.object(loop, "enqueue_ticker") as enqueue,
        ):
            self.assertEqual(loop.refresh_once(), 0)
        enqueue.assert_called_once_with("xetra", "GXI.DE", "2026-12-18")
        self.assertEqual(
            commands[0][-4:], ["--sources", "xetra", "sweden", "nasdaq"]
        )


if __name__ == "__main__":
    unittest.main()
