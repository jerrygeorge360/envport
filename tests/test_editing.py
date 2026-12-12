"""Single-key edits keep every other byte and never write an ambiguous value."""
import unittest

from envport.editing import encode, set_value
from envport.safety import OpsError, dotenv

CANARY = "fake-edit-canary-5d21"


class EditingTests(unittest.TestCase):
    def assert_code(self, code, action):
        with self.assertRaises(OpsError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)
        self.assertFalse(CANARY in str(caught.exception))

    def test_update_replaces_only_that_line(self):
        original = b"# header\nAPP_ENV=staging\nTOKEN=old # note\nOTHER='keep me'\n"
        updated, action = set_value(original, "TOKEN", "new")
        self.assertEqual(action, "update")
        self.assertEqual(updated, b"# header\nAPP_ENV=staging\nTOKEN=new\nOTHER='keep me'\n")

    def test_add_appends_and_keeps_line_endings(self):
        updated, action = set_value(b"APP_ENV=staging\r\nA=1", "NEW", "x")
        self.assertEqual(action, "add")
        self.assertEqual(updated, b"APP_ENV=staging\r\nA=1\r\nNEW=x\r\n")
        self.assertEqual(set_value(b"", "NEW", "x")[0], b"NEW=x\n")

    def test_unchanged_value_returns_original_bytes(self):
        original = b"APP_ENV=staging\nTOKEN='same value'\n"
        self.assertEqual(set_value(original, "TOKEN", "same value"), (original, "unchanged"))

    def test_export_prefix_bom_and_crlf_are_kept(self):
        original = b"\xef\xbb\xbfexport TOKEN=old\r\nAPP_ENV=staging\r\n"
        updated, _ = set_value(original, "TOKEN", "new")
        self.assertEqual(updated, b"\xef\xbb\xbfexport TOKEN=new\r\nAPP_ENV=staging\r\n")

    def test_multiline_value_is_replaced_as_a_whole(self):
        original = b'APP_ENV=staging\nCERT="line one\nTOKEN=not-a-key\nline three"\nTOKEN=real\n'
        updated, _ = set_value(original, "CERT", "short")
        self.assertEqual(updated, b"APP_ENV=staging\nCERT=short\nTOKEN=real\n")
        # Text inside another key's multiline value is never mistaken for a key.
        updated, _ = set_value(original, "TOKEN", "changed")
        self.assertTrue(updated.startswith(b'APP_ENV=staging\nCERT="line one\nTOKEN=not-a-key\nline three"\n'))
        self.assertEqual(dotenv(updated)["TOKEN"], "changed")

    def test_values_are_quoted_so_readers_take_them_literally(self):
        self.assertEqual(encode("base64:abc+/=="), "base64:abc+/==")
        self.assertEqual(encode(""), "")
        for value in ("has space", "pa#ss", "${OTHER}", 'say "hi"', "a\\b"):
            with self.subTest(value=value):
                self.assertEqual(encode(value), "'" + value + "'")
                self.assertEqual(dotenv(b"K=" + encode(value).encode())["K"], value)

    def test_values_that_cannot_be_written_unambiguously_are_refused(self):
        for value in (CANARY + "\nX=1", CANARY + "\x00", "it's " + CANARY, CANARY + " \\"):
            with self.subTest():
                self.assert_code("UNSUPPORTED_VALUE", lambda: set_value(b"A=1\n", "TOKEN", value))

    def test_invalid_key_is_refused(self):
        for key in ("1ABC", "A-B", "A B", ""):
            with self.subTest(key=key):
                self.assert_code("INVALID_KEY", lambda: set_value(b"A=1\n", key, "x"))


if __name__ == "__main__":
    unittest.main()
