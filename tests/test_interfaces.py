"""End-to-end CLI/worker/MCP tests use fake credentials and temporary files."""

import base64
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from envport import credentials
from envport.jobs import watch, worker
from envport.mcp import invoke, serve
from envport.operations import Operations
from envport.profiles import load
from envport.safety import OpsError, atomic_write, read_private, write_json

CANARY = "test-secret-no-output-9c3a"
ROOT = Path(__file__).resolve().parents[1]


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.profiles = self.root / "profiles"
        self.profile_path = self.profiles / "sample" / "staging.json"
        self.data = self.root / "data"
        self.profile = {
            "ssh": {"host": "server.example.com", "user": "deploy"},
            "remote_root": "/srv/sample", "expected_env": {"APP_ENV": "staging"},
            "github": {"repository": "example/sample", "workflow": "deploy.yml", "ref": "main"},
            "tasks": {"check": {"argv": [sys.executable, "-c",
                "import sys; print('" + CANARY + "'); print('" + CANARY + "', file=sys.stderr)"],
                "cwd": str(self.root), "timeout_seconds": 10}},
        }
        write_json(self.profile_path, self.profile)
        self.ops = Operations(self.profiles, self.data)

    def cli(self, *arguments):
        command = [str(ROOT / "bin/envport"), "--profile-dir", str(self.profiles),
                   "--data-dir", str(self.data), *arguments]
        process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        self.assertFalse(CANARY.encode() in process.stdout + process.stderr)
        self.assertFalse(bool(process.stderr))
        return process, json.loads(process.stdout)

    def test_cli_lists_only_profile_names(self):
        process, receipt = self.cli("profiles", "list")
        self.assertEqual(process.returncode, 0)
        self.assertEqual(receipt, {"ok": True, "profiles": [{"project": "sample", "environment": "staging"}]})

    def test_invalid_cli_argument_is_not_echoed(self):
        process, receipt = self.cli("config", "push", "sample", "staging", "--password", CANARY)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(receipt["code"], "INVALID_ARGUMENTS")

    def test_cli_task_is_detached_and_discards_all_child_output(self):
        process, receipt = self.cli("task", "start", "sample", "staging", "check")
        self.assertEqual(process.returncode, 0)
        final = watch(self.ops, receipt["id"], timeout=10)
        self.assertEqual(final["status"], "succeeded")
        for path in (self.data / "jobs").glob("*.json"):
            self.assertFalse(CANARY.encode() in path.read_bytes())
        self.assertFalse("worker_pid" in final)

    def test_job_timeout_and_failure_are_structured(self):
        for task_name, command, expected in [
            ("failure", "raise RuntimeError('" + CANARY + "')", "failed"),
            ("timeout", "import time; time.sleep(30)", "failed"),
        ]:
            self.profile["tasks"][task_name] = {"argv": [sys.executable, "-c", command],
                                               "cwd": str(self.root), "timeout_seconds": 1}
            write_json(self.profile_path, self.profile, replace=True)
            job = self.ops.start("sample", "staging", "task", task_name)
            final = watch(self.ops, job["id"], 10)
            self.assertEqual(final["status"], expected)
            if task_name == "timeout":
                self.assertEqual(final["code"], "JOB_TIMEOUT")

    def test_timeout_is_reported_when_signalling_an_exited_group_is_refused(self):
        # macOS answers EPERM instead of ESRCH once every group member has exited.
        self.profile["tasks"]["slow"] = {"argv": [sys.executable, "-c", "import time; time.sleep(30)"],
                                        "cwd": str(self.root), "timeout_seconds": 1}
        write_json(self.profile_path, self.profile, replace=True)
        # Write the job receipt directly so no detached worker races this one.
        identifier = "a" * 32
        receipt = self.data / "jobs" / (identifier + ".json")
        write_json(receipt, {"ok": True, "id": identifier, "project": "sample", "environment": "staging",
                             "kind": "task", "task": "slow", "status": "queued",
                             "created_at": "2026-01-01T00:00:00+00:00"})
        job = {"id": identifier}
        real_killpg = os.killpg

        def macos_killpg(pid, sig):
            real_killpg(pid, signal.SIGKILL)
            raise PermissionError()
        with patch("envport.jobs.os.killpg", side_effect=macos_killpg):
            worker(self.ops, job["id"])
        final = json.loads(read_private(self.data / "jobs" / (job["id"] + ".json")))
        self.assertEqual((final["status"], final["code"]), ("failed", "JOB_TIMEOUT"))

    def test_task_with_missing_program_names_the_problem(self):
        self.profile["tasks"]["missing"] = {"argv": ["envport-no-such-program-xyz"], "cwd": str(self.root)}
        write_json(self.profile_path, self.profile, replace=True)
        job = self.ops.start("sample", "staging", "task", "missing")
        final = watch(self.ops, job["id"], 10)
        self.assertEqual((final["status"], final["code"]), ("failed", "COMMAND_NOT_FOUND"))

    def test_unknown_tasks_never_start(self):
        with patch("envport.jobs.start") as start:
            with self.assertRaises(OpsError):
                self.ops.start("sample", "staging", "task", "missing")
            start.assert_not_called()

    def test_profile_refuses_path_traversal_and_ssh_option_injection(self):
        for host in ("-oProxyCommand=bad", "host;echo bad", "host\nmalformed"):
            self.profile["ssh"]["host"] = host
            write_json(self.profile_path, self.profile, replace=True)
            with self.assertRaises(OpsError):
                load(self.profiles, "sample", "staging")
        with self.assertRaises(OpsError):
            load(self.profiles, "../sample", "staging")

    def test_profile_rejects_accidental_plaintext_credential_fields(self):
        self.profile["ssh"]["password"] = CANARY
        write_json(self.profile_path, self.profile, replace=True)
        with self.assertRaises(OpsError) as caught:
            load(self.profiles, "sample", "staging")
        self.assertFalse(CANARY in str(caught.exception))

    def test_non_laravel_environment_identity_is_supported(self):
        self.profile["expected_env"] = {"NODE_ENV": "development"}
        write_json(self.profile_path, self.profile, replace=True)
        result = load(self.profiles, "sample", "staging")
        self.assertEqual(result["expected_env"], {"NODE_ENV": "development"})

    def test_push_defaults_to_preview_and_preserves_secret_values(self):
        source = self.root / "source.env"
        atomic_write(source, ("APP_ENV=staging\nTOKEN=" + CANARY).encode())
        remote = Mock()
        remote.call.return_value = {"ok": True, "data": base64.b64encode(b"APP_ENV=staging\nTOKEN=before").decode(),
                                    "revision": "internal-not-printed"}
        ops = Operations(self.profiles, self.data, transport=lambda profile: remote)
        result = ops.push("sample", "staging", source)
        self.assertIs(result["applied"], False)
        self.assertEqual(result["changes"]["changed"], ["TOKEN"])
        self.assertFalse(CANARY in json.dumps(result))
        remote.call.assert_called_once_with("pull")

    def remote_with(self, data):
        remote = Mock()
        remote.call.side_effect = lambda operation, **_: (
            {"ok": True, "data": base64.b64encode(data).decode(), "revision": "rev-1"} if operation == "pull"
            else {"ok": True, "backup": "/home/deploy/.local/share/envport/backups/x/env-1", "key_count": 3})
        return remote, Operations(self.profiles, self.data, transport=lambda profile: remote)

    def test_config_set_from_secret_previews_without_pushing_or_revealing(self):
        remote, ops = self.remote_with(b"APP_ENV=staging\nTOKEN=before\n")
        with patch("envport.credentials.lookup", return_value=CANARY) as lookup:
            result = ops.set_key("sample", "staging", "TOKEN", from_secret="new-token")
        lookup.assert_called_once_with("new-token")
        self.assertEqual((result["action"], result["applied"], result["value_source"]), ("update", False, "keyring"))
        self.assertEqual(result["changes"]["changed"], ["TOKEN"])
        self.assertFalse(CANARY in json.dumps(result))
        remote.call.assert_called_once_with("pull")

    def test_config_set_apply_pushes_only_the_changed_key_with_revision(self):
        remote, ops = self.remote_with(b"APP_ENV=staging\nKEEP=1\n")
        with patch("envport.credentials.lookup", return_value=CANARY):
            result = ops.set_key("sample", "staging", "TOKEN", from_secret="new-token", apply=True)
        self.assertEqual((result["action"], result["applied"]), ("add", True))
        self.assertFalse(CANARY in json.dumps(result))
        operation, arguments = remote.call.call_args_list[1].args[0], remote.call.call_args_list[1].kwargs
        self.assertEqual((operation, arguments["revision"]), ("push", "rev-1"))
        self.assertTrue(base64.b64decode(arguments["data"]) == ("APP_ENV=staging\nKEEP=1\nTOKEN=" + CANARY + "\n").encode())

    def test_config_set_unchanged_value_never_pushes(self):
        remote, ops = self.remote_with(b"APP_ENV=staging\nDEBUG=false\n")
        result = ops.set_key("sample", "staging", "DEBUG", value="false", apply=True)
        self.assertEqual((result["action"], result["applied"]), ("unchanged", False))
        remote.call.assert_called_once_with("pull")

    def test_config_set_refuses_identity_keys_and_ambiguous_sources(self):
        remote, ops = self.remote_with(b"APP_ENV=staging\n")
        for kwargs, code in (({"value": "production"}, "IDENTITY_KEY"),
                             ({}, "INVALID_ARGUMENTS"),
                             ({"value": "x", "from_secret": "y"}, "INVALID_ARGUMENTS")):
            with self.subTest(code=code):
                with self.assertRaises(OpsError) as caught:
                    ops.set_key("sample", "staging", "APP_ENV", **kwargs)
                self.assertEqual(caught.exception.code, code)
        remote.call.assert_not_called()

    def test_mcp_config_set_routes_to_operations_and_hides_value(self):
        remote, ops = self.remote_with(b"APP_ENV=staging\n")
        with patch("envport.credentials.lookup", return_value=CANARY):
            result = invoke(ops, "config_set", {"project": "sample", "environment": "staging",
                                                "key": "TOKEN", "from_secret": "new-token"})
        self.assertEqual(result["action"], "add")
        self.assertFalse(CANARY in json.dumps(result))
        self.assertEqual(invoke(ops, "config_set", {"project": "sample", "environment": "staging",
                                                    "key": "EMPTY", "value": ""})["action"], "add")
        with self.assertRaises(OpsError):
            invoke(ops, "config_set", {"project": "sample", "environment": "staging", "key": ""})

    def test_cli_config_set_requires_exactly_one_value_source(self):
        process, result = self.cli("config", "set", "sample", "staging", "TOKEN")
        self.assertEqual((process.returncode, result["code"]), (1, "INVALID_ARGUMENTS"))
        process, result = self.cli("config", "set", "sample", "staging", "TOKEN", "--value", "a", "--from-secret", "b")
        self.assertEqual((process.returncode, result["code"]), (1, "INVALID_ARGUMENTS"))

    def test_mcp_initialize_list_and_tool_errors_never_echo_input(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "job_status", "arguments": {"id": CANARY, "password": CANARY}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "environment_status", "arguments": {"project": "sample", "environment": "staging"}}},
        ]
        output = io.StringIO()
        with patch.object(self.ops, "status", return_value={"ok": True, "environment_verified": True}):
            serve(self.ops, io.StringIO("\n".join(json.dumps(m) for m in messages)), output)
        self.assertFalse(CANARY in output.getvalue())
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(responses), 4)
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(len(responses[1]["result"]["tools"]), 11)
        self.assertIs(responses[2]["result"]["isError"], True)
        self.assertTrue(responses[3]["result"]["structuredContent"]["ok"])

    def test_mcp_stdio_real_process_smoke(self):
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"
        process = subprocess.run([str(ROOT / "bin/envport"), "mcp"], input=request.encode(),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(json.loads(process.stdout), {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertFalse(bool(process.stderr))

    def test_mcp_validates_boolean_and_watch_bounds(self):
        for arguments in ({"id": "abc", "timeout": 61}, {"id": "abc", "timeout": True}):
            with self.assertRaises(OpsError):
                invoke(self.ops, "job_watch", arguments)
        with self.assertRaises(OpsError):
            invoke(self.ops, "config_push", {"project": "sample", "environment": "staging", "source": "file", "apply": "false"})

    def test_provider_exception_suppressed_and_no_keyring_plaintext_fallback(self):
        with patch("envport.credentials.backend", side_effect=RuntimeError(CANARY)):
            with self.assertRaises(OpsError) as caught:
                credentials.save("example", CANARY)
            self.assertFalse(CANARY in str(caught.exception))
        fake_keyring = Mock()
        fake_keyring.get_keyring.return_value = object()
        with patch.dict(sys.modules, {"keyring": fake_keyring}):
            with self.assertRaises(OpsError) as caught:
                credentials.backend()
            self.assertEqual(caught.exception.code, "KEYRING_UNAVAILABLE")

    def test_keyring_lookup_uses_only_the_envport_service(self):
        store = Mock()
        store.get_password.return_value = CANARY
        with patch("envport.credentials.backend", return_value=store):
            self.assertTrue(credentials.lookup("sample-key") == CANARY)
        self.assertEqual(store.get_password.call_count, 1)
        self.assertEqual(store.get_password.call_args_list[0].args, ("envport", "sample-key"))

    def test_github_receipt_drops_titles_logs_and_untrusted_urls(self):
        payload = [{"databaseId": 123, "status": "completed", "conclusion": "success", "headSha": "a" * 40,
                    "url": CANARY, "title": CANARY, "logs": CANARY}]
        completed = subprocess.CompletedProcess([], 0, json.dumps(payload).encode())
        with patch("envport.operations.subprocess.run", return_value=completed):
            result = self.ops.deploy_status("sample", "staging")
        self.assertFalse(CANARY in json.dumps(result))
        self.assertEqual(result["runs"][0]["url"], "https://github.com/example/sample/actions/runs/123")

    def test_credential_is_injected_only_into_task_child(self):
        self.profile["tasks"]["check"]["secret_env"] = {"ENVPORT_TEST_KEY": "sample-key"}
        self.profile["tasks"]["check"]["argv"] = [sys.executable, "-c", "import os; assert os.environ['ENVPORT_TEST_KEY'] == '" + CANARY + "'"]
        write_json(self.profile_path, self.profile, replace=True)
        with patch("envport.jobs.subprocess.Popen") as popen, patch("envport.jobs.threading.Thread"):
            popen.return_value.wait.return_value = 0
            from envport.jobs import start
            job = start(self.ops, "sample", "staging", "task", "check")
        with patch("envport.credentials.lookup", return_value=CANARY):
            worker(self.ops, job["id"])
        self.assertEqual(self.ops.job_status(job["id"])["status"], "succeeded")
        self.assertIsNone(os.environ.get("ENVPORT_TEST_KEY"))
        self.assertFalse(CANARY.encode() in read_private(self.data / "jobs" / (job["id"] + ".json")))

    def test_stale_queued_job_is_reported_interrupted(self):
        from envport.jobs import path
        receipt = {"ok": True, "id": "abandoned", "status": "queued", "created_at": "2000-01-01T00:00:00+00:00"}
        write_json(path(self.ops, "abandoned"), receipt)
        result = self.ops.job_status("abandoned")
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["code"], "WORKER_STARTUP_TIMEOUT")

    def test_worker_exit_before_running_is_reconciled(self):
        real_popen = subprocess.Popen
        with patch("envport.jobs.subprocess.Popen", side_effect=lambda *a, **kw: real_popen(
                [sys.executable, "-c", "raise SystemExit(5)"], **kw)):
            job = self.ops.start("sample", "staging", "task", "check")
        result = watch(self.ops, job["id"], 5)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["code"], "WORKER_EXITED")

    def test_mcp_emits_completion_notification_for_started_job(self):
        import threading
        event = threading.Event()

        class Output(io.StringIO):
            def write(self, value):
                count = super().write(value)
                if '"method": "notifications/message"' in value:
                    event.set()
                return count

        def messages():
            yield json.dumps({"jsonrpc": "2.0", "id": 1, "method": "logging/setLevel", "params": {"level": "info"}})
            yield json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "task_start", "arguments": {"project": "sample", "environment": "staging", "task": "check"}}})
            event.wait(10)

        output = Output()
        serve(self.ops, messages(), output)
        self.assertTrue(event.is_set())
        self.assertFalse(CANARY in output.getvalue())
        messages = [json.loads(line) for line in output.getvalue().splitlines()]
        notification = next(m for m in messages if m.get("method") == "notifications/message")
        self.assertEqual(notification["params"]["data"]["status"], "succeeded")

    def test_timeout_kills_descendant_even_when_group_leader_exits(self):
        import signal
        pid_file = self.root / "descendant.pid"
        script = ("import os,signal,time,pathlib; child=os.fork(); "
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN) if child == 0 else None; "
                  "pathlib.Path(" + repr(str(pid_file)) + ").write_text(str(os.getpid())) if child == 0 else None; "
                  "time.sleep(30)")
        self.profile["tasks"]["descendant"] = {"argv": [sys.executable, "-c", script],
                                               "cwd": str(self.root), "timeout_seconds": 1}
        write_json(self.profile_path, self.profile, replace=True)
        job = self.ops.start("sample", "staging", "task", "descendant")
        result = watch(self.ops, job["id"], 10)
        self.assertEqual(result["code"], "JOB_TIMEOUT")
        pid = int(pid_file.read_text())
        stat_file = Path("/proc") / str(pid) / "stat"
        try:
            self.assertTrue(not stat_file.exists() or stat_file.read_text().split()[2] == "Z")
        finally:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


if __name__ == "__main__":
    unittest.main()
