"""Desktop popups: the typed value comes back to EnvPort only, and cancel changes nothing."""
import base64
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from envport import prompt
from envport.operations import Operations
from envport.safety import OpsError, write_json

CANARY = "fake-popup-canary-7b40"


def completed(stdout=b"", code=0):
    return subprocess.CompletedProcess([], code, stdout=stdout)


class PopupTests(unittest.TestCase):
    def ask(self, platform="linux", env=None, tools=("zenity",), result=None, save_name="app-staging-token"):
        env = {"DISPLAY": ":1"} if env is None else env
        run = Mock(side_effect=result if isinstance(result, list) else [result or completed()])
        with patch.object(prompt.sys, "platform", platform), \
                patch.dict(prompt.os.environ, env, clear=True), \
                patch.object(prompt.shutil, "which", side_effect=lambda t: "/usr/bin/" + t if t in tools else None), \
                patch.object(prompt.subprocess, "run", run):
            return prompt.ask("app", "staging", "TOKEN", save_name), run

    def assert_code(self, code, **kwargs):
        with self.assertRaises(OpsError) as caught:
            self.ask(**kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertFalse(CANARY in str(caught.exception))

    def test_zenity_form_returns_value_and_save_choice(self):
        label = "Save in keychain as app-staging-token"
        (value, save), run = self.ask(result=completed((CANARY + "\n" + label + "\n").encode()))
        self.assertEqual((value, save), (CANARY, True))
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["zenity", "--forms"])
        self.assertIn("--combo-values=Don't save|" + label, argv)
        self.assertTrue(any("TOKEN on app / staging" in a for a in argv))
        (value, save), _ = self.ask(result=completed((CANARY + "\nDon't save\n").encode()))
        self.assertEqual((value, save), (CANARY, False))

    def test_value_containing_separator_like_text_is_kept_whole(self):
        tricky = CANARY + "|Save in keychain as app-staging-token"
        (value, save), _ = self.ask(result=completed((tricky + "\n\n").encode()))
        self.assertEqual((value, save), (tricky, False))

    def test_zenity_without_keychain_uses_a_plain_hidden_entry(self):
        (value, save), run = self.ask(result=completed((CANARY + "\n").encode()), save_name=None)
        self.assertEqual((value, save), (CANARY, False))
        self.assertIn("--hide-text", run.call_args.args[0])

    def test_kdialog_asks_about_the_keychain_separately(self):
        results = [completed((CANARY + "\n").encode()), completed(code=1)]
        (value, save), run = self.ask(tools=("kdialog",), result=results)
        self.assertEqual((value, save), (CANARY, False))
        self.assertEqual(run.call_args_list[1].args[0][3], "--yesno")

    def test_macos_dialog_buttons_choose_whether_to_save(self):
        (value, save), run = self.ask(platform="darwin", env={},
                                      result=completed(("Use and save\n" + CANARY + "\n").encode()))
        self.assertEqual((value, save), (CANARY, True))
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "osascript")
        self.assertEqual(argv[-1], "app-staging-token")

    def test_cancel_timeout_empty_and_missing_display_fail_closed(self):
        self.assert_code("PROMPT_CANCELLED", result=completed(code=1))
        self.assert_code("PROMPT_TIMEOUT", result=[subprocess.TimeoutExpired("zenity", 1)])
        self.assert_code("EMPTY_SECRET", result=completed(b"\nDon't save\n"))
        self.assert_code("PROMPT_UNAVAILABLE", env={})
        self.assert_code("PROMPT_UNAVAILABLE", tools=())


class PromptOperationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        write_json(root / "profiles" / "app" / "staging.json", {
            "ssh": {"host": "server.example.com", "user": "deploy"},
            "remote_root": "/srv/app", "expected_env": {"APP_ENV": "staging"}})
        self.remote = Mock()
        self.remote.call.side_effect = lambda operation, **_: (
            {"ok": True, "data": base64.b64encode(b"APP_ENV=staging\nTOKEN=old\n").decode(), "revision": "rev"}
            if operation == "pull" else {"ok": True, "backup": "/backup/env-1", "key_count": 2})
        self.ops = Operations(root / "profiles", root / "data", transport=lambda profile: self.remote)

    def test_preview_never_opens_the_popup(self):
        with patch("envport.prompt.ask") as ask:
            result = self.ops.set_key("app", "staging", "TOKEN", prompt=True)
        ask.assert_not_called()
        self.assertEqual((result["action"], result["applied"], result["value_source"]), ("update", False, "popup"))
        self.remote.call.assert_called_once_with("pull")

    def test_apply_asks_once_saves_when_chosen_and_never_returns_the_value(self):
        with patch("envport.credentials.backend"), \
                patch("envport.credentials.save") as save, \
                patch("envport.prompt.ask", return_value=(CANARY, True)) as ask:
            result = self.ops.set_key("app", "staging", "TOKEN", prompt=True, apply=True)
        ask.assert_called_once_with("app", "staging", "TOKEN", "app-staging-token")
        save.assert_called_once_with("app-staging-token", CANARY)
        self.assertEqual((result["applied"], result["saved_as"]), (True, "app-staging-token"))
        self.assertFalse(CANARY in json.dumps(result))
        pushed = base64.b64decode(self.remote.call.call_args_list[1].kwargs["data"])
        self.assertTrue(pushed == ("APP_ENV=staging\nTOKEN=" + CANARY + "\n").encode())

    def test_custom_save_name_and_no_keychain_offer_when_unavailable(self):
        with patch("envport.credentials.backend", side_effect=OpsError("KEYRING_UNAVAILABLE", "x")), \
                patch("envport.prompt.ask", return_value=(CANARY, False)) as ask:
            result = self.ops.set_key("app", "staging", "TOKEN", prompt=True, apply=True, save_as="my-token")
        ask.assert_called_once_with("app", "staging", "TOKEN", None)
        self.assertIsNone(result["saved_as"])

    def test_cancelled_popup_changes_nothing(self):
        with patch("envport.credentials.backend"), \
                patch("envport.prompt.ask", side_effect=OpsError("PROMPT_CANCELLED", "cancelled")):
            with self.assertRaises(OpsError) as caught:
                self.ops.set_key("app", "staging", "TOKEN", prompt=True, apply=True)
        self.assertEqual(caught.exception.code, "PROMPT_CANCELLED")
        self.remote.call.assert_called_once_with("pull")

    def test_popup_is_not_shown_for_identity_keys_or_bad_arguments(self):
        with patch("envport.prompt.ask") as ask:
            for kwargs, code in (({"key": "APP_ENV"}, "IDENTITY_KEY"),
                                 ({"key": "TOKEN", "value": "x"}, "INVALID_ARGUMENTS"),
                                 ({"key": "TOKEN", "save_as": "../x"}, "INVALID_NAME")):
                with self.subTest(code=code), self.assertRaises(OpsError) as caught:
                    self.ops.set_key("app", "staging", prompt=True, apply=True, **kwargs)
                self.assertEqual(caught.exception.code, code)
            with self.assertRaises(OpsError):
                self.ops.set_key("app", "staging", "TOKEN", value="x", save_as="name")
        ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
