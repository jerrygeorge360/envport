"""Small, deliberately conservative local file and dotenv primitives."""

import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

MAX_CONFIG = 2 * 1024 * 1024
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


class OpsError(Exception):
    """Only static, non-sensitive public messages may be used here."""

    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise OpsError("INVALID_NAME", "Use a short name containing letters, numbers, underscores or hyphens.")
    return value


def no_symlinks(path):
    path = Path(path).absolute()
    for candidate in [*reversed(path.parents), path]:
        if candidate.is_symlink():
            # Root-owned system links in parent folders (macOS /tmp and /var point into
            # /private) cannot be redirected by other users, so they are allowed. The
            # managed path itself, and any link not owned by root, never are.
            if candidate == path or os.lstat(candidate).st_uid != 0:
                raise OpsError("UNSAFE_PATH", "Symbolic links are not allowed for managed paths.")
    return path


def private_dir(path):
    path = no_symlinks(path)
    # Do not change shared ancestors such as /tmp or the user's home directory.
    missing = []
    current = path
    while not current.exists():
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
    if not path.is_dir() or path.stat().st_uid != os.getuid():
        raise OpsError("UNSAFE_PATH", "Managed directories must be owned by the current user.")
    path.chmod(0o700)
    return path


def outside_git(path):
    candidate = no_symlinks(path)
    parent = candidate.parent
    while not parent.exists():
        parent = parent.parent
    # Fail closed: only Git's explicit "not a git repository" answer counts as outside.
    # --git-dir also succeeds inside a .git directory, where --show-toplevel fails.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"
    try:
        check = subprocess.run(["git", "-C", str(parent), "rev-parse", "--git-dir"], env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise OpsError("GIT_UNAVAILABLE", "Git was not found. EnvPort needs it to keep secret copies out of "
                       "repositories. Run 'envport doctor' for the install command.") from None
    if check.returncode == 0:
        raise OpsError("REPOSITORY_DESTINATION", "Secret snapshots must be stored outside Git worktrees.")
    if b"not a git repository" not in check.stderr:
        raise OpsError("GIT_CHECK_FAILED", "Could not confirm the destination is outside a Git repository.")
    return candidate


def read_private(path):
    path = no_symlinks(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        metadata = os.fstat(handle.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_nlink != 1 or metadata.st_mode & 0o077):
            raise OpsError("UNSAFE_FILE", "Input must be an owner-only regular file with no hard links.")
        data = handle.read(MAX_CONFIG + 1)
    if len(data) > MAX_CONFIG:
        raise OpsError("CONFIG_TOO_LARGE", "Configuration exceeds the size limit.")
    return data


def atomic_write(path, data, replace=False):
    path = no_symlinks(path)
    private_dir(path.parent)
    if path.exists() and not replace:
        raise OpsError("FILE_EXISTS", "Destination already exists; choose a new destination.")
    descriptor, temporary = tempfile.mkstemp(prefix=".envport-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)  # Exclusive creation; never overwrite a racing writer.
            os.unlink(temporary)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path, value, replace=False):
    atomic_write(path, json.dumps(value, sort_keys=True).encode(), replace=replace)


def dotenv(data, spans=None):
    """Parse for comparisons only; transfers always preserve original bytes.

    Supports export, comments, CRLF and quoted multiline values. Rejects ambiguous
    duplicates and malformed input rather than silently choosing an environment.
    Variable interpolation is intentionally not performed. When given a dict,
    ``spans`` receives each key's (first line, end line) indexes for editing.
    """
    if len(data) > MAX_CONFIG or b"\x00" in data:
        raise OpsError("INVALID_CONFIG", "Invalid or oversized configuration.")
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeError:
        raise OpsError("INVALID_CONFIG", "Configuration must be UTF-8.") from None
    values = {}
    position = 0
    while position < len(lines):
        start = position
        line = lines[position].strip()
        position += 1
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
        if not match:
            raise OpsError("INVALID_CONFIG", "Configuration has malformed entries.", {"line": start + 1})
        if match[1] in values:
            raise OpsError("INVALID_CONFIG", "Configuration contains a duplicate key.",
                           {"duplicate_key": match[1], "line": start + 1})
        key, value = match.groups()
        if value.startswith(('"', "'")):
            quote = value[0]
            remainder = value[1:]
            pieces = []
            while True:
                closing = None
                escaped = False
                for index, character in enumerate(remainder):
                    if character == quote and not escaped:
                        closing = index
                        break
                    escaped = character == "\\" and not escaped
                if closing is not None:
                    trailing = remainder[closing + 1:].strip()
                    if trailing and not trailing.startswith("#"):
                        raise OpsError("INVALID_CONFIG", "Quoted configuration values have invalid trailing text.",
                                       {"line": position})
                    pieces.append(remainder[:closing])
                    value = "\n".join(pieces)
                    break
                pieces.append(remainder)
                if position >= len(lines):
                    raise OpsError("INVALID_CONFIG", "Configuration has an unterminated quoted value.",
                                   {"line": start + 1})
                remainder = lines[position]
                position += 1
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key] = value
        if spans is not None:
            spans[key] = (start, position)
    return values


def difference(left, right):
    return {"only_local": sorted(left.keys() - right.keys()),
            "only_remote": sorted(right.keys() - left.keys()),
            "changed": sorted(k for k in left.keys() & right.keys() if left[k] != right[k]),
            "unchanged_count": sum(left[k] == right[k] for k in left.keys() & right.keys())}
