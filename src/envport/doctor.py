"""envport doctor: check what EnvPort needs, locally and on a server, and say how to fix gaps.

It never installs anything. Each failed check carries the exact command to run, so a
person (or an agent, with their approval) can fix it. Only validated version numbers
and booleans are reported; raw tool output is never relayed.
"""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .safety import OpsError

MANAGERS = (({"debian", "ubuntu"}, "apt"), ({"fedora", "rhel", "centos"}, "dnf"),
            ({"arch"}, "pacman"), ({"opensuse", "suse", "opensuse-leap", "opensuse-tumbleweed"}, "zypper"),
            ({"alpine"}, "apk"))
INSTALL = {"apt": "sudo apt install {}", "dnf": "sudo dnf install {}", "pacman": "sudo pacman -S {}",
           "zypper": "sudo zypper install {}", "apk": "sudo apk add {}", "brew": "brew install {}"}
PACKAGES = {
    "ssh": {"apt": "openssh-client", "dnf": "openssh-clients", "pacman": "openssh",
            "zypper": "openssh-clients", "apk": "openssh-client"},
    "git": {},
    "gh": {"pacman": "github-cli", "apk": "github-cli"},
    "zenity": {},
}


def system():
    """Return (description, package manager or None, running under WSL)."""
    if sys.platform == "darwin":
        return "macOS", "brew", False
    info = {}
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            key, _, value = line.partition("=")
            info[key] = value.strip().strip('"')
    except OSError:
        pass
    ids = set((info.get("ID", "") + " " + info.get("ID_LIKE", "")).split())
    manager = next((m for keys, m in MANAGERS if keys & ids), None)
    try:
        wsl = "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        wsl = False
    name = re.sub(r"[^A-Za-z0-9 .()/_-]", "", info.get("PRETTY_NAME", "Linux"))[:60] or "Linux"
    return name + (" (WSL)" if wsl else ""), manager, wsl


def install(tool, manager):
    if manager is None:
        return "Install " + tool + " with your system's package manager."
    return INSTALL[manager].format(PACKAGES[tool].get(manager, tool))


def version(argv, pattern):
    """Return only a validated version number from a tool, or None."""
    try:
        process = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(pattern, process.stdout.decode("utf-8", "replace"))
    return match.group(1)[:20] if match else None


def succeeds(argv):
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def check(name, ok, needed_for, required, detail=None, fix=None):
    entry = {"check": name, "ok": bool(ok), "needed_for": needed_for, "required": required}
    if detail:
        entry["detail"] = detail
    if fix and not ok:
        entry["fix"] = fix
    return entry


def keyring_fix():
    if sys.prefix != sys.base_prefix:
        return sys.executable + " -m pip install 'keyring>=25,<26'"
    source = Path(__file__).resolve().parents[2]
    if (source / "pyproject.toml").exists():
        return "cd " + str(source) + " && python3 -m venv .venv && .venv/bin/pip install -e '.[keyring]'"
    return sys.executable + " -m pip install --user 'keyring>=25,<26'"


def local_checks(ops):
    name, manager, wsl = system()
    checks = [check("Python", sys.version_info >= (3, 10), "everything", True,
                    ".".join(str(p) for p in sys.version_info[:3]), "Install Python 3.10 or newer.")]

    ssh = shutil.which("ssh")
    checks.append(check("ssh", ssh, "connecting to servers", True,
                        ssh and version(["ssh", "-V"], r"OpenSSH_([0-9][0-9A-Za-z.]*)"),
                        install("ssh", manager)))

    git = shutil.which("git")
    git_fix = "xcode-select --install" if sys.platform == "darwin" else install("git", manager)
    checks.append(check("git", git, "keeping secret copies out of Git repositories", True,
                        git and version(["git", "--version"], r"git version ([0-9][0-9.]*)"), git_fix))

    gh = shutil.which("gh")
    gh_fix = (install("gh", manager) + ", then run: gh auth login. Other options: "
              "https://github.com/cli/cli#installation")
    if gh and not succeeds(["gh", "auth", "status"]):
        checks.append(check("GitHub CLI (gh)", False, "deployments", False, "installed, not signed in",
                            "gh auth login"))
    else:
        checks.append(check("GitHub CLI (gh)", gh, "deployments", False,
                            gh and version(["gh", "--version"], r"gh version ([0-9][0-9.]*)"), gh_fix))

    if sys.platform == "darwin":
        checks.append(check("Secret popup", shutil.which("osascript"), "config set --prompt", False,
                            "osascript", "osascript is part of macOS; check your PATH."))
    elif not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        fix = ("No desktop display. On Windows 11, update WSL (wsl --update) so Linux windows can appear; "
               "otherwise use 'envport secret set' and --from-secret." if wsl else
               "Popups need a desktop session. Over SSH or on a server, use 'envport secret set' "
               "and --from-secret instead.")
        checks.append(check("Secret popup", False, "config set --prompt", False, "no display", fix))
    else:
        tool = shutil.which("zenity") and "zenity" or shutil.which("kdialog") and "kdialog"
        checks.append(check("Secret popup", tool, "config set --prompt", False, tool or None,
                            install("zenity", manager)))

    if importlib.util.find_spec("keyring") is None:
        checks.append(check("Keychain", False, "saving secrets (secret set, popup's save option)", False,
                            "keyring package not installed", keyring_fix()))
    else:
        from .credentials import backend
        try:
            backend()
            checks.append(check("Keychain", True, "saving secrets (secret set, popup's save option)", False,
                                "macOS Keychain" if sys.platform == "darwin" else "Secret Service"))
        except OpsError:
            fix = ("WSL usually has no keychain running. Popups still work; values are used once."
                   if wsl else "Unlock GNOME Keyring or KWallet in a desktop session.")
            checks.append(check("Keychain", False, "saving secrets (secret set, popup's save option)", False,
                                "no unlocked supported keychain", fix))

    count = len(list(ops.profile_dir.glob("*/*.json"))) if ops.profile_dir.is_dir() else 0
    checks.append(check("Profiles", count, "connecting to servers", True,
                        str(count) + " installed",
                        "Install one: envport profiles install PROJECT ENVIRONMENT /path/to/profile.json"))
    return name, checks


def remote_checks(ops, project, environment):
    label = project + "/" + environment
    try:
        profile = ops.profile(project, environment)
    except OpsError as error:
        path = ops.profile_dir / project / (environment + ".json")
        return [check("Profile", False, "connecting to this server", True, label,
                      str(error) + " Expected at: " + str(path))]
    config = profile["ssh"]
    manual = "ssh -p " + str(config.get("port", 22))
    if config.get("identity_file"):
        manual += " -i " + config["identity_file"]
    manual += " " + config["user"] + "@" + config["host"]
    try:
        report = ops.transport(profile).call("doctor")
    except OpsError as error:
        fix = str(error)
        if error.code == "SSH_FAILED":
            fix += (" Try it yourself: " + manual + ". If ssh says the host key is unknown, check it and "
                    "accept it there; EnvPort never trusts new host keys automatically.")
        return [check("Server connection", False, "connecting to this server", True,
                      label + ": " + error.code, fix)]
    root = profile["remote_root"]
    python = report.get("python") if isinstance(report.get("python"), str) else ""
    python_ok = bool(re.fullmatch(r"3\.([6-9]|[1-9][0-9])\.[0-9]+", python))
    checks = [
        check("Server connection", True, "connecting to this server", True, label + " (" + config["host"] + ")"),
        check("Server Python", python_ok, "everything on the server", True, python or None,
              "Install Python 3.6+ on the server, or set remote_python in the profile."),
        check("Server git", report.get("git") is True, "config push backups", True, None,
              "Install git on the server, e.g. sudo apt install git"),
        check("Server folder", report.get("root_ok") is True, "everything on the server", True, root,
              "remote_root must exist on the server and be its real path (no symbolic links)."),
    ]
    if report.get("root_ok") is True:
        checks.append(check("Server .env", report.get("env_found") is True, "everything on the server", True,
                            None, "No .env file in " + root + " (or it is a symbolic link)."))
    if report.get("env_found") is True:
        checks.append(check("Server .env owner", report.get("env_owned") is True, "config push", True, None,
                            "The .env must be owned by " + config["user"] + " and have no hard links."))
        checks.append(check("Server environment", report.get("environment_verified") is True,
                            "everything on the server", True,
                            ", ".join(k + "=" + v for k, v in sorted(profile["expected_env"].items())),
                            environment_fix(report, profile, root)))
    return checks


PARSE_PROBLEMS = {
    "duplicate_key": "has a duplicate key",
    "malformed_line": "has a line that isn't KEY=value",
    "unclosed_quote": "has a quoted value that is never closed",
    "text_after_quote": "has text after a closing quote",
    "not_utf8": "is not valid UTF-8 text",
    "invalid_or_too_large": "contains a null byte or is larger than 2 MiB",
    "unreadable": "could not be read",
}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def environment_fix(report, profile, root):
    """Explain a failed identity check with key names and line numbers only, never values."""
    expected = profile["expected_env"]
    problem = report.get("parse_error")
    if isinstance(problem, dict) and problem.get("kind") in PARSE_PROBLEMS:
        text = "The server's .env " + PARSE_PROBLEMS[problem["kind"]]
        key = problem.get("duplicate_key")
        if isinstance(key, str) and NAME.match(key):
            text += " (" + key + ")"
        line = problem.get("line")
        if type(line) is int and 0 < line < 10 ** 7:
            text += " on line " + str(line)
        return text + ", so EnvPort can't check it. Fix " + root + "/.env on the server."

    def names(field):
        value = report.get(field)
        return [k for k in value if isinstance(k, str) and k in expected] if isinstance(value, list) else []
    missing, mismatched = names("missing_keys"), names("mismatched_keys")
    parts = []
    if mismatched:
        parts.append("these keys have a different value on the server: " + ", ".join(mismatched))
    if missing:
        parts.append("these keys are missing from the server's .env: " + ", ".join(missing))
    if not parts:
        return "The server's .env does not match expected_env in the profile, or is not valid."
    return ("Compared with the profile, " + "; ".join(parts) + ". Check them on the server; if the server "
            "is right, update expected_env in the profile. Don't change the server just to pass this check.")


def run(ops, project=None, environment=None):
    if (project is None) != (environment is None):
        raise OpsError("INVALID_ARGUMENTS", "Give both a project and an environment, or neither.")
    name, checks = local_checks(ops)
    if project is not None:
        checks += remote_checks(ops, project, environment)
    return {"ok": all(c["ok"] for c in checks if c["required"]), "envport": __version__,
            "system": name, "checks": checks}


def render(report):
    lines = ["EnvPort " + report["envport"] + " on " + report["system"], ""]
    for entry in report["checks"]:
        mark = "✓" if entry["ok"] else ("✗" if entry["required"] else "!")
        text = "  " + mark + " " + entry["check"].ljust(20)
        if entry.get("detail"):
            text += " " + entry["detail"]
        text = text.rstrip()
        if not entry["ok"]:
            text += ("  (required)" if entry["required"] else "  (needed for " + entry["needed_for"] + ")")
        lines.append(text)
        if entry.get("fix"):
            lines.append("      Fix: " + entry["fix"])
    failed = sum(1 for c in report["checks"] if c["required"] and not c["ok"])
    lines += ["", "All required checks passed." if not failed else
              str(failed) + " required check" + ("s" if failed > 1 else "") + " failed."]
    return "\n".join(lines)
