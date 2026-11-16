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


class AdapterDownloadTests(unittest.TestCase):
    CONTENT = b"adapter weights"
    DIGEST = "sha256:" + __import__("hashlib").sha256(CONTENT).hexdigest()

    def artifact(self, **changes):
        return {"artifact_id": "adapter_1", "kind": "adapter", "checksum": self.DIGEST, "size_bytes": len(self.CONTENT),
                "media_type": "application/octet-stream", "file_name": "adapters.safetensors", "stored": True} | changes

    def test_saves_only_bytes_matching_result_and_header(self):
        import tempfile

        api = Mock()
        api.download.return_value = (self.DIGEST, self.CONTENT)
        output = {"kind": "output", "artifact_id": "out_1"}
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
            target = Path(root) / "adapters"
            self.assertEqual(demo.download_adapters(api, "job_1", [self.artifact(), output], str(target)), 1)
            self.assertEqual((target / "adapters.safetensors").read_bytes(), self.CONTENT)
            api.download.assert_called_once_with("/jobs/job_1/artifacts/adapter_1", len(self.CONTENT))
            with self.assertRaises(demo.DemoError):  # never into a non-empty directory
                demo.download_adapters(api, "job_1", [self.artifact()], str(target))

    def test_rejects_mismatched_unstored_or_unsafe_artifacts(self):
        import tempfile

        cases = [((self.DIGEST, self.CONTENT[:-1] + b"!"), self.artifact()),
                 (("sha256:" + "0" * 64, self.CONTENT), self.artifact()),
                 ((self.DIGEST, self.CONTENT), self.artifact(stored=False)),
                 ((self.DIGEST, self.CONTENT), self.artifact(file_name="../escape"))]
        for reply, artifact in cases:
            api = Mock()
            api.download.return_value = reply
            with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(demo.DemoError):
                    demo.download_adapters(api, "job_1", [artifact], str(Path(root) / "out"))
                self.assertEqual(list((Path(root) / "out").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
