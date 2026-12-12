"""envport doctor: exact fixes, validated versions only, and read-only server checks."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from envport import doctor
from envport.mcp import invoke
from envport.operations import Operations
from envport.safety import OpsError, write_json

CANARY = "fake-doctor-canary-31aa"
HEALTHY = {"ok": True, "python": "3.10.12", "git": True, "root_ok": True, "env_found": True,
           "env_owned": True, "environment_verified": True}


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        write_json(root / "profiles" / "app" / "staging.json", {
            "ssh": {"host": "staging.example.com", "user": "deploy", "port": 2222},
            "remote_root": "/srv/app", "expected_env": {"APP_ENV": "staging"}})
        self.remote = Mock()
        self.ops = Operations(root / "profiles", root / "data", transport=lambda profile: self.remote)

    def by_name(self, report):
        return {c["check"]: c for c in report["checks"]}

    def test_install_commands_match_the_package_manager(self):
        self.assertEqual(doctor.install("ssh", "apt"), "sudo apt install openssh-client")
        self.assertEqual(doctor.install("ssh", "dnf"), "sudo dnf install openssh-clients")
        self.assertEqual(doctor.install("gh", "pacman"), "sudo pacman -S github-cli")
        self.assertEqual(doctor.install("git", "brew"), "brew install git")
        self.assertIn("package manager", doctor.install("zenity", None))

    def test_versions_are_extracted_and_raw_output_is_never_relayed(self):
        output = ("OpenSSH_9.6p1 " + CANARY + "\n").encode()
        with patch.object(doctor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=output)):
            self.assertEqual(doctor.version(["ssh", "-V"], r"OpenSSH_([0-9][0-9A-Za-z.]*)"), "9.6p1")
        with patch.object(doctor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=CANARY.encode())):
            self.assertIsNone(doctor.version(["ssh", "-V"], r"OpenSSH_([0-9.]+)"))
        with patch.object(doctor.subprocess, "run", side_effect=FileNotFoundError()):
            self.assertIsNone(doctor.version(["ssh", "-V"], r"(.*)"))

    def test_missing_tools_get_fixes_and_only_required_ones_fail_the_report(self):
        with patch.object(doctor.shutil, "which", return_value=None), \
                patch.object(doctor.sys, "platform", "linux"), \
                patch.object(doctor, "system", return_value=("Ubuntu 24.04", "apt", False)), \
                patch.dict(doctor.os.environ, {"DISPLAY": ":1"}):
            report = doctor.run(self.ops)
        checks = self.by_name(report)
        self.assertIs(report["ok"], False)
        self.assertEqual(checks["ssh"]["fix"], "sudo apt install openssh-client")
        self.assertEqual(checks["git"]["fix"], "sudo apt install git")
        self.assertIs(checks["GitHub CLI (gh)"]["required"], False)
        self.assertIn("gh auth login", checks["GitHub CLI (gh)"]["fix"])
        self.assertEqual(checks["Secret popup"]["fix"], "sudo apt install zenity")
        self.assertTrue(checks["Profiles"]["ok"])

    def test_healthy_server_passes_and_reports_no_values(self):
        self.remote.call.return_value = dict(HEALTHY)
        report = doctor.run(self.ops, "app", "staging")
        self.remote.call.assert_called_once_with("doctor")
        checks = self.by_name(report)
        for name in ("Server connection", "Server Python", "Server git", "Server folder",
                     "Server .env", "Server .env owner", "Server environment"):
            self.assertTrue(checks[name]["ok"], name)
        self.assertEqual(checks["Server environment"]["detail"], "APP_ENV=staging")

    def test_server_problems_are_named_with_fixes(self):
        self.remote.call.return_value = dict(HEALTHY, python="3.5.2", git=False, env_owned=False,
                                             environment_verified=False)
        checks = self.by_name(doctor.run(self.ops, "app", "staging"))
        for name in ("Server Python", "Server git", "Server .env owner", "Server environment"):
            self.assertFalse(checks[name]["ok"], name)
            self.assertTrue(checks[name]["fix"])
        self.assertIn("deploy", checks["Server .env owner"]["fix"])

    def test_environment_failure_names_keys_but_never_values(self):
        self.remote.call.return_value = dict(HEALTHY, environment_verified=False, missing_keys=["DB_DATABASE"],
                                             mismatched_keys=["APP_ENV", "INJECTED_" + CANARY])
        fix = self.by_name(doctor.run(self.ops, "app", "staging"))["Server environment"]["fix"]
        self.assertIn("different value on the server: APP_ENV", fix)
        self.assertNotIn("DB_DATABASE", fix)  # not one of this profile's expected keys
        self.assertFalse(CANARY in fix)

    def test_parse_errors_are_explained_with_line_and_key(self):
        self.remote.call.return_value = dict(HEALTHY, environment_verified=False,
                                             parse_error={"kind": "duplicate_key", "duplicate_key": "MAIL_HOST", "line": 14})
        fix = self.by_name(doctor.run(self.ops, "app", "staging"))["Server environment"]["fix"]
        self.assertIn("has a duplicate key (MAIL_HOST) on line 14", fix)
        self.assertIn("/srv/app/.env", fix)
        self.remote.call.return_value = dict(HEALTHY, environment_verified=False,
                                             parse_error={"kind": CANARY, "line": "x" + CANARY})
        fix = self.by_name(doctor.run(self.ops, "app", "staging"))["Server environment"]["fix"]
        self.assertFalse(CANARY in fix)

    def test_connection_failure_suggests_the_manual_ssh_command(self):
        self.remote.call.side_effect = OpsError("SSH_FAILED", "Could not connect over SSH.")
        report = doctor.run(self.ops, "app", "staging")
        failure = self.by_name(report)["Server connection"]
        self.assertIs(report["ok"], False)
        self.assertIn("ssh -p 2222 deploy@staging.example.com", failure["fix"])
        self.assertIn("never trusts new host keys", failure["fix"])

    def test_missing_profile_and_half_a_target_are_reported(self):
        checks = self.by_name(doctor.run(self.ops, "app", "production"))
        self.assertFalse(checks["Profile"]["ok"])
        self.assertIn("production.json", checks["Profile"]["fix"])
        self.remote.call.assert_not_called()
        with self.assertRaises(OpsError):
            doctor.run(self.ops, "app", None)

    def test_render_and_mcp_tool(self):
        self.remote.call.return_value = dict(HEALTHY, git=False)
        text = doctor.render(doctor.run(self.ops, "app", "staging"))
        self.assertIn("✗ Server git", text)
        self.assertIn("Fix: Install git on the server", text)
        self.assertIn("required check", text)
        result = invoke(self.ops, "doctor", {"project": "app", "environment": "staging"})
        self.assertEqual(json.loads(json.dumps(result))["envport"], doctor.__version__)
        self.assertIn("checks", invoke(self.ops, "doctor", {}))


class ErrorMessageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        write_json(root / "profiles" / "app" / "staging.json", {
            "ssh": {"host": "staging.example.com", "user": "deploy"}, "remote_root": "/srv/app",
            "expected_env": {"APP_ENV": "staging"},
            "github": {"repository": "example/app", "workflow": "deploy.yml", "ref": "main"}})
        self.ops = Operations(root / "profiles", root / "data")

    def code(self, action):
        with self.assertRaises(OpsError) as caught:
            action()
        return caught.exception.code

    def test_github_errors_say_whether_gh_is_missing_or_signed_out(self):
        with patch("envport.operations.subprocess.run", side_effect=FileNotFoundError()):
            self.assertEqual(self.code(lambda: self.ops.deploy_status("app", "staging")), "GH_NOT_INSTALLED")
        failed = subprocess.CompletedProcess([], 1, stdout=b"")
        with patch("envport.operations.subprocess.run", return_value=failed):
            self.assertEqual(self.code(lambda: self.ops.deploy_status("app", "staging")), "GH_NOT_SIGNED_IN")
        signed_in = subprocess.CompletedProcess([], 0)
        with patch("envport.operations.subprocess.run", side_effect=[failed, signed_in]):
            self.assertEqual(self.code(lambda: self.ops.deploy_status("app", "staging")), "GITHUB_FAILED")

    def test_missing_keyring_package_is_named(self):
        from envport import credentials
        with patch.dict("sys.modules", {"keyring": None}):
            self.assertEqual(self.code(credentials.backend), "KEYRING_NOT_INSTALLED")


if __name__ == "__main__":
    unittest.main()
