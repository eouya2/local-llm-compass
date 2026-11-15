"""Focused owner-client waiting transitions; no server or model is contacted."""
import contextlib
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

SPEC = importlib.util.spec_from_file_location("compass_demo_flow", Path(__file__).with_name("demo_flow.py"))
demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(demo)


class ChatWaitingTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(host_id="host_1", job_timeout=900, message=[])
        self.pending = {"message_id": "msg_1", "role": "user", "content": "Question", "reply_to": None}
        self.messages_path = "/jobs/job_1/chat/messages"
        self.host_path = "/hosts/host_1"
        self.output = io.StringIO()

    def test_confirmed_offline_exits_before_timeout_without_mutating_queued_job(self):
        api = Mock()
        connections = iter(("online", "offline"))

        def get(path):
            if path == self.messages_path:
                return {"messages": [self.pending]}
            if path == self.host_path:
                return {"connection": next(connections)}
            self.fail(f"Unexpected GET {path}")

        api.get.side_effect = get
        status = Mock(side_effect=("queued", "queued"))
        with contextlib.redirect_stdout(self.output), patch.object(demo.time, "sleep") as sleep:
            with self.assertRaises(demo.DemoError) as raised:
                demo.converse(api, "job_1", status, self.args)
        self.assertIn("server-confirmed offline", str(raised.exception))
        self.assertIn("job job_1 remains queued", str(raised.exception))
        self.assertEqual(status.call_count, 2)
        self.assertEqual(sleep.call_args_list, [call(1.0)])
        self.assertEqual(api.get.call_args_list.count(call(self.host_path)), 2)
        api.post.assert_not_called()
        self.assertNotIn("model>", self.output.getvalue())

    def test_terminal_failure_surfaces_result_and_stops_without_fake_reply_or_cancel(self):
        api = Mock()

        def get(path):
            if path == self.messages_path:
                return {"messages": [self.pending]}
            if path == self.host_path:
                return {"connection": "online"}
            if path == "/jobs/job_1/result":
                return {"failure_code": "RUNNER_START_FAILED"}
            self.fail(f"Unexpected GET {path}")

        api.get.side_effect = get
        status = Mock(side_effect=("queued", "failed"))
        with contextlib.redirect_stdout(self.output), patch.object(demo.time, "sleep"):
            with self.assertRaises(demo.DemoError) as raised:
                demo.converse(api, "job_1", status, self.args)
        self.assertIn("server status failed", str(raised.exception))
        self.assertIn("RUNNER_START_FAILED", str(raised.exception))
        self.assertEqual(status.call_count, 2)
        self.assertEqual(api.get.call_args_list.count(call(self.host_path)), 1)
        api.get.assert_any_call("/jobs/job_1/result")
        api.post.assert_not_called()
        self.assertNotIn("model>", self.output.getvalue())

    def test_host_503_is_not_classified_as_offline_or_retried(self):
        api = Mock()

        def get(path):
            if path == self.messages_path:
                return {"messages": [self.pending]}
            if path == self.host_path:
                raise demo.DemoError("GET /hosts/host_1 -> HTTP 503: UNAVAILABLE")
            self.fail(f"Unexpected GET {path}")

        api.get.side_effect = get
        status = Mock(return_value="queued")
        with contextlib.redirect_stdout(self.output), patch.object(demo.time, "sleep") as sleep:
            with self.assertRaises(demo.DemoError) as raised:
                demo.converse(api, "job_1", status, self.args)
        self.assertNotIn("server-confirmed offline", str(raised.exception))
        self.assertEqual(status.call_count, 1)
        sleep.assert_not_called()
        api.post.assert_not_called()

    def test_online_wait_retains_existing_timeout_bound(self):
        api = Mock()
        api.get.side_effect = lambda path: {"connection": "online"} if path == self.host_path else {"messages": [self.pending]}
        status = Mock(return_value="queued")
        self.args.job_timeout = 1
        with contextlib.redirect_stdout(self.output), patch.object(demo.time, "monotonic", side_effect=(0, 1)), patch.object(demo.time, "sleep") as sleep:
            with self.assertRaises(demo.DemoError) as raised:
                demo.converse(api, "job_1", status, self.args)
        self.assertIn("timed out for the reply", str(raised.exception))
        self.assertEqual(status.call_count, 1)
        sleep.assert_not_called()
        api.post.assert_not_called()

    def test_successful_reply_is_consumed_before_normal_user_session_end(self):
        api = Mock()
        reads = 0
        answer = {"message_id": "msg_2", "role": "assistant", "reply_to": "msg_1", "content": "Actual reply", "status": "answered", "performance": None}

        def get(path):
            nonlocal reads
            if path == self.messages_path:
                reads += 1
                return {"messages": [self.pending, answer] if reads == 3 else [self.pending]}
            if path == self.host_path:
                return {"connection": "online"}
            self.fail(f"Unexpected GET {path}")

        api.get.side_effect = get
        status = Mock(side_effect=("queued", "running"))
        with contextlib.redirect_stdout(self.output), patch.object(demo.time, "sleep"), patch.object(demo.sys.stdin, "isatty", return_value=False):
            demo.converse(api, "job_1", status, self.args)
        self.assertIn("model> Actual reply", self.output.getvalue())
        self.assertEqual(status.call_count, 2)
        self.assertEqual(api.get.call_args_list.count(call(self.host_path)), 1)
        api.post.assert_called_once_with("/jobs/job_1/cancel", {})

    def test_failed_reply_never_prints_as_an_assistant_answer(self):
        api = Mock()
        failed_reply = {"message_id": "msg_2", "role": "assistant", "reply_to": "msg_1", "content": "", "status": "failed"}
        api.get.side_effect = ({"messages": [self.pending]}, {"messages": [self.pending, failed_reply]})
        with contextlib.redirect_stdout(self.output):
            with self.assertRaises(demo.DemoError):
                demo.converse(api, "job_1", Mock(return_value="running"), self.args)
        self.assertNotIn("model>", self.output.getvalue())
        api.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
