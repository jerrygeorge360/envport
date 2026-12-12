import json
import os
import re
from pathlib import Path, PurePosixPath

from .safety import OpsError, name, no_symlinks, private_dir


def default_config():
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "envport"


def default_data():
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "envport"


def load(profile_dir, project, environment):
    path = no_symlinks(Path(profile_dir) / name(project) / (name(environment) + ".json"))
    try:
        profile = json.loads(path.read_text())
        if set(profile) - {"ssh", "remote_root", "remote_python", "expected_env", "github", "tasks"}:
            raise ValueError()
        if set(profile["ssh"]) - {"host", "user", "port", "identity_file", "known_hosts_file"}:
            raise ValueError()
        host = profile["ssh"]["host"]
        user = profile["ssh"]["user"]
        root = profile["remote_root"]
        expected = profile["expected_env"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
            raise ValueError()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", user):
            raise ValueError()
        if not isinstance(root, str) or not root.startswith("/") or str(PurePosixPath(root)) != root or ".." in PurePosixPath(root).parts:
            raise ValueError()
        identities = {"APP_ENV", "NODE_ENV", "ENVIRONMENT", "DEPLOY_ENV"}
        if not isinstance(expected, dict) or not identities.intersection(expected):
            raise ValueError()
        # These are identity assertions, not an alternative secret store.
        if set(expected) - (identities | {"APP_URL", "DB_DATABASE"}) or any(not isinstance(v, str) or not v for v in expected.values()):
            raise ValueError()
        port = profile["ssh"].get("port", 22)
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError()
        for field in ("identity_file", "known_hosts_file"):
            value = profile["ssh"].get(field)
            if value is not None and (not isinstance(value, str) or not value.startswith(("/", "~/"))):
                raise ValueError()
        python = profile.get("remote_python", "python3")
        if not isinstance(python, str) or not re.fullmatch(r"(?:/[A-Za-z0-9_./-]+|python3(?:\.[0-9]+)?)", python):
            raise ValueError()
        github = profile.get("github")
        if github:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", github["repository"]):
                raise ValueError()
            for key in ("workflow", "ref"):
                if not isinstance(github[key], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", github[key]):
                    raise ValueError()
        tasks = profile.get("tasks", {})
        if not isinstance(tasks, dict):
            raise ValueError()
        for task_name, task in tasks.items():
            name(task_name)
            if set(task) - {"argv", "cwd", "timeout_seconds", "secret_env"}:
                raise ValueError()
            if (not isinstance(task["argv"], list) or not task["argv"]
                    or any(not isinstance(arg, str) or "\x00" in arg for arg in task["argv"])
                    or not Path(task["cwd"]).is_absolute()):
                raise ValueError()
            timeout = task.get("timeout_seconds", 3600)
            if type(timeout) is not int or not 1 <= timeout <= 86400:
                raise ValueError()
            for env_key, reference in task.get("secret_env", {}).items():
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_key):
                    raise ValueError()
                name(reference)
        profile["project"] = project
        profile["environment"] = environment
        return profile
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise OpsError("INVALID_PROFILE", "Profile is missing or invalid; inspect the secret-free profile file.") from None


def state_root(path):
    return private_dir(Path(path))
