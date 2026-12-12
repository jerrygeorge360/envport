"""Ask the user for a secret in a desktop popup, so it never passes through an AI agent.

The popup's wording is fixed here and names the exact target. The typed value is read
from the dialog's stdout and handed straight back to Operations; it is never logged.
"""

import os
import shutil
import subprocess
import sys

from .safety import OpsError

TIMEOUT = 180
DONT_SAVE = "Don't save"

APPLESCRIPT = """
on run argv
    set message to item 1 of argv
    if (count of argv) > 1 then
        set choices to {"Cancel", "Use and save", "Use once"}
    else
        set choices to {"Cancel", "Use"}
    end if
    set reply to display dialog message default answer "" with hidden answer with title "EnvPort" ¬
        buttons choices default button (last item of choices) cancel button "Cancel" with icon caution
    return (button returned of reply) & linefeed & (text returned of reply)
end run
"""


def message(project, environment, key):
    return ("Enter the value for " + key + " on " + project + " / " + environment + ".\n"
            "It goes straight to the server. Your AI assistant will not see it.")


def run(argv):
    try:
        process = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise OpsError("PROMPT_TIMEOUT", "Nobody answered the popup in time; nothing was changed.") from None
    except OSError:
        raise OpsError("PROMPT_UNAVAILABLE", "The popup could not be opened.") from None
    if process.returncode != 0:
        raise OpsError("PROMPT_CANCELLED", "The popup was cancelled; nothing was changed.")
    try:
        output = process.stdout.decode("utf-8")
    except UnicodeError:
        raise OpsError("PROMPT_FAILED", "The popup returned unreadable input.") from None
    return output[:-1] if output.endswith("\n") else output


def ask(project, environment, key, save_name=None):
    """Return (value, save) where save says whether the user chose to keep it in the keychain."""
    text = message(project, environment, key)
    save_label = "Save in keychain as " + save_name if save_name else None
    if sys.platform == "darwin":
        output = run(["osascript", "-e", APPLESCRIPT, "--", text, *([save_name] if save_name else [])])
        button, _, value = output.partition("\n")
        save = button == "Use and save"
    elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        if shutil.which("zenity"):
            if save_name:
                # Newline separator: a single-line password field can never contain one.
                output = run(["zenity", "--forms", "--title=EnvPort", "--text=" + text,
                              "--add-password=Value", "--add-combo=Keychain",
                              "--combo-values=" + DONT_SAVE + "|" + save_label, "--separator=\n"])
                value, _, choice = output.rpartition("\n")
                save = choice == save_label
            else:
                value = run(["zenity", "--entry", "--hide-text", "--title=EnvPort", "--text=" + text])
                save = False
        elif shutil.which("kdialog"):
            value = run(["kdialog", "--title", "EnvPort", "--password", text])
            save = False
            if save_name and value:
                try:
                    run(["kdialog", "--title", "EnvPort", "--yesno", save_label + "?"])
                    save = True
                except OpsError as error:
                    if error.code != "PROMPT_CANCELLED":
                        raise
        else:
            raise OpsError("PROMPT_UNAVAILABLE",
                           "No popup tool found. Install zenity or kdialog ('envport doctor' shows how), or use "
                           "'envport secret set' in a terminal.")
    else:
        raise OpsError("PROMPT_UNAVAILABLE",
                       "No desktop display for a popup. Use 'envport secret set' in a terminal instead.")
    if not value:
        raise OpsError("EMPTY_SECRET", "No value was entered; nothing was changed.")
    return value, save
