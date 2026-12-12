"""Local parser and snapshot safety contracts; fixtures never enter diagnostics."""
import base64
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from envport.operations import Operations
from envport.safety import OpsError, atomic_write, difference, dotenv, no_symlinks, outside_git, read_private


CANARY = b"fake-local-canary-73e9"
CONFIG = b'APP_ENV=staging\r\nTOKEN="' + CANARY + b'"\r\n'


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def assert_code(self, code, action):
        with self.assertRaises(OpsError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)
        self.assertFalse(CANARY.decode() in str(caught.exception))

    def test_dotenv_supported_multiline_comments_bom_and_crlf(self):
        parsed = dotenv(b'\xef\xbb\xbf# comment\r\nexport APP_ENV = staging # note\r\n'
                        b'TOKEN="first\r\nsecond" # note\r\nLITERAL=${TOKEN}\r\n')
        self.assertTrue(parsed == {"APP_ENV": "staging", "TOKEN": "first\nsecond",
                                   "LITERAL": "${TOKEN}"})

    def test_dotenv_rejects_malformed_input_without_values_in_errors(self):
        fixtures = [b'TOKEN="' + CANARY, b'TOKEN=' + CANARY + b'\nTOKEN=duplicate\n',
                    b'TOKEN=' + CANARY + b'\x00', b'TOKEN=\xff', CANARY]
        for index, data in enumerate(fixtures):
            with self.subTest(case=index):
                self.assert_code("INVALID_CONFIG", lambda: dotenv(data))

    def test_dotenv_rejects_trailing_text_after_multiline_closing_quote(self):
        data = b'TOKEN="' + CANARY + b'\nend" trailing-text\nOTHER="value"\n'
        self.assert_code("INVALID_CONFIG", lambda: dotenv(data))

    def test_difference_returns_keys_and_counts_only(self):
        result = difference({"TOKEN": CANARY.decode(), "LOCAL": "x", "SAME": "x"},
                            {"TOKEN": "changed", "REMOTE": "x", "SAME": "x"})
        self.assertEqual(result, {"only_local": ["LOCAL"], "only_remote": ["REMOTE"],
                                  "changed": ["TOKEN"], "unchanged_count": 1})
        self.assertFalse(CANARY.decode() in str(result))

    def test_atomic_snapshot_is_private_and_preserves_bytes(self):
        target = self.root / "snapshots" / "copy.env"
        atomic_write(target, CONFIG)
        self.assertTrue(read_private(target) == CONFIG)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o700)
        self.assertEqual(target.stat().st_nlink, 1)
        self.assertFalse(any(target.parent.glob(".envport-*")))

    def test_atomic_snapshot_refuses_overwrite(self):
        target = self.root / "copy.env"
        atomic_write(target, CONFIG)
        self.assert_code("FILE_EXISTS", lambda: atomic_write(target, b"replacement"))
        self.assertTrue(target.read_bytes() == CONFIG)

    def test_snapshot_rejects_file_and_parent_symlinks(self):
        original = self.root / "original.env"
        atomic_write(original, CONFIG)
        link = self.root / "linked.env"
        link.symlink_to(original)
        directory = self.root / "linked-directory"
        directory.symlink_to(self.root, target_is_directory=True)
        for index, path in enumerate((link, directory / "original.env")):
            with self.subTest(case=index):
                self.assert_code("UNSAFE_PATH", lambda: read_private(path))
                self.assert_code("UNSAFE_PATH", lambda: atomic_write(path, b"replacement", replace=True))
        self.assertTrue(original.read_bytes() == CONFIG)

    def test_root_owned_system_links_in_parents_are_allowed_but_never_the_path_itself(self):
        real = self.root / "private" / "var"
        real.mkdir(parents=True)
        link = self.root / "var"
        link.symlink_to(real, target_is_directory=True)
        target = link / "snapshot.env"
        self.assert_code("UNSAFE_PATH", lambda: no_symlinks(target))  # user-owned link

        lstat = os.lstat

        def as_root(path, *args, **kwargs):
            result = lstat(path, *args, **kwargs)
            if Path(path) == link:
                fields = list(result)
                fields[stat.ST_UID] = 0
                return os.stat_result(fields)
            return result
        with patch("envport.safety.os.lstat", side_effect=as_root):
            self.assertEqual(no_symlinks(target), target)  # like macOS /var -> /private/var
            self.assert_code("UNSAFE_PATH", lambda: no_symlinks(link))  # the managed path itself

    def test_read_private_rejects_shared_permissions_and_hardlinks(self):
        target = self.root / "copy.env"
        atomic_write(target, CONFIG)
        target.chmod(0o644)
        self.assert_code("UNSAFE_FILE", lambda: read_private(target))
        target.chmod(0o600)
        os.link(target, self.root / "hardlink.env")
        self.assert_code("UNSAFE_FILE", lambda: read_private(target))

    def test_fifo_input_is_rejected_without_waiting_for_a_writer(self):
        fifo = self.root / "fifo.env"
        os.mkfifo(fifo, 0o600)
        self.assert_code("UNSAFE_FILE", lambda: read_private(fifo))

    def pull_with_fixture(self, destination):
        transport = Mock()
        transport.return_value.call.return_value = {
            "ok": True, "data": base64.b64encode(CONFIG).decode("ascii")}
        ops = Operations(self.root / "profiles", self.root / "data", transport=transport)
        # Isolate snapshot writing from ambient Git markers in shared /tmp.
        # Repository refusal is exercised separately below.
        with patch.object(ops, "profile", return_value={}), \
                patch("envport.operations.outside_git", return_value=destination):
            result = ops.pull("sample", "staging", destination=destination)
        return result, transport

    def test_pull_creates_private_snapshot_and_secret_free_receipt(self):
        target = self.root / "snapshots" / "copy.env"
        result, transport = self.pull_with_fixture(target)
        self.assertTrue(read_private(target) == CONFIG)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(result["snapshot_scope"], "env_file_only")
        self.assertIs(result["database_overrides_included"], False)
        self.assertFalse(CANARY.decode() in str(result))
        transport.return_value.call.assert_called_once_with("pull")

    def test_pull_rejects_git_destination_before_transport(self):
        repository = self.root / "repository"
        repository.mkdir()
        subprocess.run(["git", "init", "--quiet", str(repository)], check=True)
        transport = Mock()
        ops = Operations(self.root / "profiles", self.root / "data", transport=transport)
        with patch.object(ops, "profile", return_value={}):
            self.assert_code("REPOSITORY_DESTINATION",
                             lambda: ops.pull("sample", "staging", repository / "copy.env"))
        transport.assert_not_called()

    def test_pull_rejects_destination_inside_a_git_directory(self):
        repository = self.root / "repository"
        repository.mkdir()
        subprocess.run(["git", "init", "--quiet", str(repository)], check=True)
        self.assert_code("REPOSITORY_DESTINATION",
                         lambda: outside_git(repository / ".git" / "copy.env"))

    def test_git_check_fails_closed_when_git_is_missing_or_errors(self):
        target = self.root / "outside" / "copy.env"
        with patch("envport.safety.subprocess.run", side_effect=FileNotFoundError()):
            self.assert_code("GIT_UNAVAILABLE", lambda: outside_git(target))
        failed = subprocess.CompletedProcess([], 128, stderr=b"fatal: detected dubious ownership")
        with patch("envport.safety.subprocess.run", return_value=failed):
            self.assert_code("GIT_CHECK_FAILED", lambda: outside_git(target))

    def test_git_check_accepts_explicit_non_repository(self):
        target = self.root / "outside" / "copy.env"
        self.assertEqual(outside_git(target), target.absolute())


if __name__ == "__main__":
    unittest.main()
