"""Execute the actual embedded program locally, with no SSH or credentials."""
import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from envport.remote import PROGRAM, SSH
from envport.safety import OpsError


CANARY = b"fake-remote-canary-a94f"
ORIGINAL = b"APP_ENV=staging\r\nTOKEN=" + CANARY + b"\r\n"
INCOMING = b"APP_ENV=staging\nTOKEN=fake-incoming-canary-629c\n"


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve() / "app"
        self.root.mkdir()
        self.home = self.root.parent / "home"
        self.home.mkdir()
        self.env = self.root / ".env"
        self.env.write_bytes(ORIGINAL)
        self.env.chmod(0o600)

    def request(self, operation="status", **overrides):
        request = {"root": str(self.root), "expected": {"APP_ENV": "staging"},
                   "operation": operation}
        request.update(overrides)
        process = subprocess.run([sys.executable, "-c", PROGRAM],
                                 input=json.dumps(request).encode(),
                                 env={**os.environ, "HOME": str(self.home)},
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        self.assertEqual(process.returncode, 0)
        # Boolean assertions prevent unittest from echoing a leaked fixture.
        for channel in (process.stdout, process.stderr):
            self.assertFalse(CANARY in channel)
            self.assertFalse(b"fake-incoming-canary-629c" in channel)
        self.assertFalse(bool(process.stderr))
        try:
            result = json.loads(process.stdout)
        except (ValueError, UnicodeError):
            self.fail("Embedded program did not return a JSON receipt")
        self.assertIsInstance(result, dict)
        return result

    def push(self, **overrides):
        arguments = {"revision": hashlib.sha256(ORIGINAL).hexdigest(),
                     "data": base64.b64encode(INCOMING).decode("ascii")}
        arguments.update(overrides)
        return self.request("push", **arguments)

    def assert_failure(self, result, code):
        self.assertIs(result.get("ok"), False)
        self.assertTrue(result.get("code") == code)
        self.assertLessEqual(set(result), {"ok", "code", "details"})
        # Parse errors may name a line or a duplicate key; never anything else.
        self.assertLessEqual(set(result.get("details", {})), {"line", "duplicate_key"})
        if "line" in result.get("details", {}):
            self.assertIsInstance(result["details"]["line"], int)

    def test_status_verifies_identity_without_exposing_values(self):
        result = self.request()
        self.assertEqual(result, {"ok": True, "environment_verified": True, "key_count": 2})

    def test_remote_failure_suppresses_exception_and_canary(self):
        self.env.write_bytes(b'TOKEN="' + CANARY)
        self.assert_failure(self.request(), "REMOTE_OPERATION_FAILED")

    def test_wrong_identity_blocks_all_operations(self):
        for operation in ("status", "pull", "push"):
            with self.subTest(operation=operation):
                result = self.request(operation, expected={"APP_ENV": CANARY.decode()})
                self.assert_failure(result, "ENVIRONMENT_MISMATCH")
        self.assertTrue(self.env.read_bytes() == ORIGINAL)
        self.assertFalse((self.home / ".local").exists())

    def test_env_symlink_is_rejected(self):
        target = self.root / "actual.env"
        self.env.rename(target)
        self.env.symlink_to(target)
        self.assert_failure(self.request(), "REMOTE_UNSAFE_FILE")
        self.assertTrue(target.read_bytes() == ORIGINAL)

    def test_root_symlink_is_rejected(self):
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.assert_failure(self.request(root=str(alias)), "REMOTE_PATH_MISMATCH")

    def test_hardlinked_env_is_rejected(self):
        import os
        os.link(self.env, self.root / "hardlink.env")
        self.assert_failure(self.request(), "REMOTE_UNSAFE_FILE")

    def test_fifo_env_is_rejected_without_waiting_for_a_writer(self):
        self.env.unlink()
        os.mkfifo(self.env, 0o600)
        self.assert_failure(self.request(), "REMOTE_UNSAFE_FILE")

    def test_backup_stays_outside_application_git_checkout(self):
        subprocess.run(["git", "init", "--quiet", str(self.root)], check=True)
        result = self.push()
        self.assertTrue(result["ok"])
        self.assertFalse(Path(result["backup"]).is_relative_to(self.root))
        self.assertFalse(any(path.name.startswith("env-") for path in self.root.rglob("*")))

    def test_backup_refuses_home_inside_a_git_checkout(self):
        subprocess.run(["git", "init", "--quiet", str(self.home)], check=True)
        self.assert_failure(self.push(), "REMOTE_UNSAFE_FILE")
        self.assertTrue(self.env.read_bytes() == ORIGINAL)

    def test_push_atomically_replaces_env_and_keeps_private_exact_backup(self):
        with self.env.open("rb") as prior_handle:
            result = self.push()
            self.assertIs(result.get("ok"), True)
            self.assertTrue(prior_handle.read() == ORIGINAL)
        self.assertTrue(self.env.read_bytes() == INCOMING)
        backup = Path(result["backup"])
        self.assertTrue(backup.is_relative_to(self.home))
        self.assertFalse(backup.is_relative_to(self.root))
        self.assertTrue(backup.read_bytes() == ORIGINAL)
        self.assertEqual(stat.S_IMODE(backup.parent.stat().st_mode), 0o700)
        for path in (self.env, backup):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(path.stat().st_nlink, 1)
        self.assertFalse(any(path.is_file() for path in self.root.rglob(".envport-*")))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".env"])
        self.assertEqual(len(list(backup.parent.iterdir())), 1)

    def test_push_preserves_original_mode_and_group(self):
        # Web servers commonly read .env through group permissions (e.g. 0640 www-data).
        groups = [g for g in os.getgroups() if g != os.getegid()]
        group = groups[0] if groups else os.getegid()
        os.chown(self.env, -1, group)
        self.env.chmod(0o640)
        result = self.push()
        self.assertIs(result.get("ok"), True)
        self.assertTrue(self.env.read_bytes() == INCOMING)
        self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o640)
        self.assertEqual(self.env.stat().st_gid, group)
        backup = Path(result["backup"])
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)

    def test_push_waits_for_the_application_directory_lock(self):
        import fcntl
        request = {"root": str(self.root), "expected": {"APP_ENV": "staging"}, "operation": "push",
                   "revision": hashlib.sha256(ORIGINAL).hexdigest(),
                   "data": base64.b64encode(INCOMING).decode("ascii")}
        holder = os.open(self.root, os.O_RDONLY)
        try:
            fcntl.flock(holder, fcntl.LOCK_EX)
            process = subprocess.Popen([sys.executable, "-c", PROGRAM], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       env={**os.environ, "HOME": str(self.home)})
            process.stdin.write(json.dumps(request).encode())
            process.stdin.close()
            with self.assertRaises(subprocess.TimeoutExpired):
                process.wait(timeout=1)
            self.assertTrue(self.env.read_bytes() == ORIGINAL)
        finally:
            os.close(holder)
        process.wait(timeout=10)
        with process.stdout:
            self.assertIs(json.loads(process.stdout.read()).get("ok"), True)
        self.assertTrue(self.env.read_bytes() == INCOMING)

    def test_backup_git_check_fails_closed_on_unexpected_git_error(self):
        fake_bin = self.root.parent / "bin"
        fake_bin.mkdir()
        fake_git = fake_bin / "git"
        fake_git.write_text("#!/bin/sh\necho 'fatal: detected dubious ownership' >&2\nexit 128\n")
        fake_git.chmod(0o700)
        request = {"root": str(self.root), "expected": {"APP_ENV": "staging"}, "operation": "push",
                   "revision": hashlib.sha256(ORIGINAL).hexdigest(),
                   "data": base64.b64encode(INCOMING).decode("ascii")}
        process = subprocess.run([sys.executable, "-c", PROGRAM], input=json.dumps(request).encode(),
                                 env={**os.environ, "HOME": str(self.home),
                                      "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]},
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        self.assert_failure(json.loads(process.stdout), "REMOTE_GIT_CHECK_FAILED")
        self.assertTrue(self.env.read_bytes() == ORIGINAL)

    def test_stale_revision_preserves_current_env_without_backup(self):
        changed = ORIGINAL + b"NEW_KEY=present\n"
        self.env.write_bytes(changed)
        self.assert_failure(self.push(), "REMOTE_CHANGED")
        self.assertTrue(self.env.read_bytes() == changed)
        self.assertFalse((self.home / ".local").exists())

    def test_wrong_incoming_identity_preserves_env_without_backup(self):
        data = base64.b64encode(b"APP_ENV=production\nTOKEN=" + CANARY).decode("ascii")
        self.assert_failure(self.push(data=data), "ENVIRONMENT_MISMATCH")
        self.assertTrue(self.env.read_bytes() == ORIGINAL)
        self.assertFalse((self.home / ".local").exists())

    def test_backup_directory_symlink_blocks_push(self):
        target = self.root / "elsewhere"
        target.mkdir()
        (self.home / ".local").symlink_to(target, target_is_directory=True)
        self.assert_failure(self.push(), "REMOTE_UNSAFE_FILE")
        self.assertTrue(self.env.read_bytes() == ORIGINAL)
        self.assertFalse(any(target.iterdir()))

    def test_malformed_multiline_incoming_is_rejected(self):
        malformed = (b'APP_ENV=staging\nTOKEN="' + CANARY
                     + b'\nend" trailing-text\nOTHER="value"\n')
        result = self.push(data=base64.b64encode(malformed).decode("ascii"))
        self.assert_failure(result, "REMOTE_OPERATION_FAILED")
        self.assertTrue(self.env.read_bytes() == ORIGINAL)
        self.assertFalse((self.home / ".local").exists())

    def test_ssh_wrapper_suppresses_failed_child_output(self):
        profile = {"remote_root": str(self.root), "expected_env": {"APP_ENV": "staging"}}
        ssh = SSH(profile)
        for exit_code, code in ((255, "SSH_FAILED"), (127, "REMOTE_PYTHON_MISSING"), (1, "REMOTE_PYTHON_FAILED")):
            program = ("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); "
                       "sys.stderr.write('noise'); sys.exit(%d)" % exit_code)
            with self.subTest(exit_code=exit_code), \
                    patch.object(ssh, "argv", return_value=[sys.executable, "-c", program]):
                with self.assertRaises(OpsError) as caught:
                    ssh.call("push", data=CANARY.decode())
                self.assertEqual(caught.exception.code, code)
                self.assertFalse(CANARY.decode() in str(caught.exception))

    def test_missing_ssh_and_garbled_replies_are_named(self):
        ssh = SSH({"remote_root": str(self.root), "expected_env": {"APP_ENV": "staging"}})
        with patch.object(ssh, "argv", return_value=["/nonexistent/ssh"]):
            with self.assertRaises(OpsError) as caught:
                ssh.call("status")
            self.assertEqual(caught.exception.code, "SSH_NOT_INSTALLED")
        program = "import sys; sys.stdin.read(); print('" + CANARY.decode() + "')"
        with patch.object(ssh, "argv", return_value=[sys.executable, "-c", program]):
            with self.assertRaises(OpsError) as caught:
                ssh.call("status")
            self.assertEqual(caught.exception.code, "INVALID_RECEIPT")
            self.assertFalse(CANARY.decode() in str(caught.exception))

    def test_remote_doctor_names_mismatched_and_missing_keys_without_values(self):
        expected = {"APP_ENV": "staging", "APP_URL": "https://" + CANARY.decode(), "DB_DATABASE": "app"}
        result = self.request("doctor", expected=expected)
        self.assertIs(result["environment_verified"], False)
        self.assertEqual(result["missing_keys"], ["APP_URL", "DB_DATABASE"])
        self.env.write_bytes(b"APP_ENV=production\nAPP_URL=https://" + CANARY + b"/\nDB_DATABASE=app\n")
        result = self.request("doctor", expected=expected)
        self.assertEqual((result["missing_keys"], result["mismatched_keys"]), ([], ["APP_ENV", "APP_URL"]))

    def test_remote_doctor_explains_why_the_env_does_not_parse(self):
        cases = [
            (b"APP_ENV=staging\nTOKEN=" + CANARY + b"\nTOKEN=again\n", {"kind": "duplicate_key", "duplicate_key": "TOKEN", "line": 3}),
            (b"APP_ENV=staging\nnot a valid line " + CANARY + b"\n", {"kind": "malformed_line", "line": 2}),
            (b'APP_ENV=staging\nTOKEN="' + CANARY + b"\n", {"kind": "unclosed_quote", "line": 2}),
            (b"APP_ENV=staging\nTOKEN='" + CANARY + b"' junk\n", {"kind": "text_after_quote", "line": 2}),
            (b"APP_ENV=staging\nTOKEN=\xff\n", {"kind": "not_utf8"}),
        ]
        for data, problem in cases:
            with self.subTest(problem=problem["kind"]):
                self.env.write_bytes(data)
                result = self.request("doctor")
                self.assertIs(result["environment_verified"], False)
                self.assertEqual(result["parse_error"], problem)

    def test_remote_doctor_reports_booleans_and_never_values(self):
        result = self.request("doctor")
        self.assertEqual(set(result), {"ok", "python", "git", "root_ok", "env_found", "env_owned",
                                       "environment_verified", "missing_keys", "mismatched_keys"})
        self.assertEqual((result["missing_keys"], result["mismatched_keys"]), ([], []))
        self.assertTrue(result["root_ok"] and result["env_found"] and result["env_owned"])
        self.assertIs(result["environment_verified"], True)
        self.assertRegex(result["python"], r"^3\.\d+\.\d+$")
        self.assertIs(self.request("doctor", expected={"APP_ENV": "production"})["environment_verified"], False)
        self.env.unlink()
        missing = self.request("doctor")
        self.assertEqual((missing["env_found"], missing["environment_verified"]), (False, None))
        self.assertIs(self.request("doctor", root=str(self.root / "nope"))["root_ok"], False)
        self.assertFalse((self.home / ".local").exists())

if __name__ == "__main__":
    unittest.main()
