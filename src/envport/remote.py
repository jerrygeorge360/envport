"""Fixed remote program; secret payloads travel over stdin, never shell argv."""

import base64
import inspect
import json
import shlex
import subprocess

from .safety import MAX_CONFIG, OpsError, dotenv

# Embedded parser keeps local and remote identity checks identical. Remote Python
# intentionally uses 3.6-compatible syntax for older shared-hosting servers.
PROGRAM = '''
import base64, contextlib, hashlib, json, os, re, stat, subprocess, sys, tempfile, uuid
MAX_CONFIG = 2 * 1024 * 1024
class OpsError(Exception):
    def __init__(self, code, message, details=None):
        self.message = message
        self.details = details or {}
PARSE_PROBLEMS = {
    "Invalid or oversized configuration.": "invalid_or_too_large",
    "Configuration must be UTF-8.": "not_utf8",
    "Configuration has malformed entries.": "malformed_line",
    "Configuration contains a duplicate key.": "duplicate_key",
    "Quoted configuration values have invalid trailing text.": "text_after_quote",
    "Configuration has an unterminated quoted value.": "unclosed_quote",
}
''' + inspect.getsource(dotenv) + '''
def fail(code, details=None):
    result = {"ok": False, "code": code}
    if details:
        result["details"] = details
    print(json.dumps(result))
    sys.exit(0)

def validate_path(root):
    if os.path.realpath(root) != root or not os.path.isdir(root):
        fail("REMOTE_PATH_MISMATCH")
    path = os.path.join(root, ".env")
    if os.path.islink(path):
        fail("REMOTE_UNSAFE_FILE")
    return path

def read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
            fail("REMOTE_UNSAFE_FILE")
        data = handle.read(MAX_CONFIG + 1)
    if len(data) > MAX_CONFIG:
        fail("CONFIG_TOO_LARGE")
    return data

def check(data, expected):
    values = dotenv(data)
    if any(values.get(k) != v for k, v in expected.items()):
        fail("ENVIRONMENT_MISMATCH")
    return values

def write(path, data, like=None):
    fd, temporary = tempfile.mkstemp(prefix=".envport-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as handle:
            if like is not None:
                # Keep the original mode and group so a web server reading the
                # file through group permissions does not lose access.
                os.fchown(handle.fileno(), -1, like.st_gid)
                os.fchmod(handle.fileno(), stat.S_IMODE(like.st_mode))
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def doctor(root, expected):
    # Read-only health report: booleans and the interpreter version, never values.
    report = {"ok": True, "python": ".".join(str(part) for part in sys.version_info[:3])}
    try:
        report["git"] = subprocess.call(["git", "--version"], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    except OSError:
        report["git"] = False
    report["root_ok"] = os.path.realpath(root) == root and os.path.isdir(root)
    path = os.path.join(root, ".env")
    report["env_found"] = report["root_ok"] and os.path.isfile(path) and not os.path.islink(path)
    report["env_owned"] = None
    report["environment_verified"] = None
    if report["env_found"]:
        st = os.lstat(path)
        report["env_owned"] = st.st_uid == os.getuid() and st.st_nlink == 1
        try:
            with open(path, "rb") as handle:
                values = dotenv(handle.read(MAX_CONFIG + 1))
            # Key names only: which expected keys are absent or hold a different value.
            report["missing_keys"] = sorted(k for k in expected if k not in values)
            report["mismatched_keys"] = sorted(k for k in expected if k in values and values[k] != expected[k])
            report["environment_verified"] = not report["missing_keys"] and not report["mismatched_keys"]
        except OpsError as error:
            report["environment_verified"] = False
            problem = {"kind": PARSE_PROBLEMS.get(error.message, "unreadable")}
            for field in ("line", "duplicate_key"):
                if field in error.details:
                    problem[field] = error.details[field]
            report["parse_error"] = problem
        except Exception:
            report["environment_verified"] = False
            report["parse_error"] = {"kind": "unreadable"}
    print(json.dumps(report))
    sys.exit(0)

def in_git(directory):
    # Fail closed: only Git's explicit "not a git repository" answer counts as outside.
    env = dict((k, v) for k, v in os.environ.items() if not k.startswith("GIT_"))
    env["LC_ALL"] = "C"
    check = subprocess.run(["git", "-C", directory, "rev-parse", "--git-dir"], env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if check.returncode == 0:
        return True
    if b"not a git repository" in check.stderr:
        return False
    fail("REMOTE_GIT_CHECK_FAILED")

def backups(root):
    # Credentials must not be placed inside the application's Git checkout.
    base = os.path.join(os.path.expanduser("~"), ".local", "share", "envport", "backups")
    directory = os.path.join(base, hashlib.sha256(root.encode()).hexdigest()[:24])
    current = directory
    while current != os.path.dirname(current):
        if os.path.islink(current):
            fail("REMOTE_UNSAFE_FILE")
        current = os.path.dirname(current)
    if directory == root or directory.startswith(root + os.sep):
        fail("REMOTE_UNSAFE_FILE")
    existing = directory
    while not os.path.exists(existing):
        existing = os.path.dirname(existing)
    if in_git(existing):
        fail("REMOTE_UNSAFE_FILE")
    if not os.path.exists(directory):
        os.makedirs(directory, 0o700)
    if not os.path.isdir(directory) or os.stat(directory).st_uid != os.getuid():
        fail("REMOTE_UNSAFE_FILE")
    os.chmod(directory, 0o700)
    os.chmod(base, 0o700)
    return directory

try:
    request = json.loads(sys.stdin.buffer.read(4 * MAX_CONFIG))
    root = request["root"]
    if request["operation"] == "doctor":
        doctor(root, request["expected"])
    path = validate_path(root)
    # Serialize writes and take the comparison under this lock.
    import fcntl
    with contextlib.ExitStack() as stack:
        if request["operation"] == "push":
            # Lock the application directory itself: no lock file is left in the checkout.
            lock_fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW)
            stack.callback(os.close, lock_fd)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
        original = read(path)
        values = check(original, request["expected"])
        operation = request["operation"]
        if operation == "status":
            result = {"ok": True, "environment_verified": True, "key_count": len(values)}
        elif operation == "pull":
            result = {"ok": True, "data": base64.b64encode(original).decode("ascii"),
                      "revision": hashlib.sha256(original).hexdigest()}
        elif operation == "push":
            if hashlib.sha256(original).hexdigest() != request["revision"]:
                fail("REMOTE_CHANGED")
            incoming = base64.b64decode(request["data"], validate=True)
            check(incoming, request["expected"])
            backup_dir = backups(root)
            backup = os.path.join(backup_dir, "env-" + uuid.uuid4().hex)
            current = os.lstat(path)
            write(backup, original)
            write(path, incoming, like=current)
            result = {"ok": True, "backup": backup, "key_count": len(dotenv(incoming))}
        else:
            fail("UNKNOWN_OPERATION")
        print(json.dumps(result))
except OpsError as error:
    fail("REMOTE_OPERATION_FAILED", error.details)
except Exception:
    fail("REMOTE_OPERATION_FAILED")
'''


# Static, actionable messages for each code the remote program may report.
REMOTE_MESSAGES = {
    "ENVIRONMENT_MISMATCH": "The server's .env does not match expected_env in the profile, so nothing was "
                            "changed. Check you chose the right environment.",
    "REMOTE_PATH_MISMATCH": "remote_root does not exist on the server or is not its real path "
                            "(symbolic links are not allowed). Check the profile.",
    "REMOTE_UNSAFE_FILE": "The server's .env, or the backup folder, is not a plain file or folder owned by "
                          "the SSH user (or the backup folder is inside a Git repository).",
    "REMOTE_CHANGED": "The server's .env changed since it was read. Run the command again to review "
                      "the latest version.",
    "CONFIG_TOO_LARGE": "The server's .env is larger than the 2 MiB limit.",
    "REMOTE_GIT_CHECK_FAILED": "Git on the server could not confirm the backup folder is outside a "
                               "repository. Run 'envport doctor PROJECT ENVIRONMENT'.",
    "REMOTE_OPERATION_FAILED": "The server could not complete the operation (often a missing .env, "
                               "malformed .env or missing git). Run 'envport doctor PROJECT ENVIRONMENT'.",
}


class SSH:
    def __init__(self, profile):
        self.profile = profile

    def argv(self):
        config = self.profile["ssh"]
        command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                   "-o", "ConnectTimeout=15", "-o", "LogLevel=ERROR", "-o", "ClearAllForwardings=yes",
                   "-p", str(config.get("port", 22))]
        from pathlib import Path
        if config.get("identity_file"):
            command += ["-o", "IdentitiesOnly=yes", "-i", str(Path(config["identity_file"]).expanduser())]
        if config.get("known_hosts_file"):
            command += ["-o", "UserKnownHostsFile=" + str(Path(config["known_hosts_file"]).expanduser())]
        command += [config["user"] + "@" + config["host"],
                    shlex.join([self.profile.get("remote_python", "python3"), "-c", PROGRAM])]
        return command

    def call(self, operation, **arguments):
        payload = {"operation": operation, "root": self.profile["remote_root"],
                   "expected": self.profile["expected_env"], **arguments}
        try:
            process = subprocess.run(self.argv(), input=json.dumps(payload).encode(),
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        except FileNotFoundError:
            raise OpsError("SSH_NOT_INSTALLED",
                           "The ssh command was not found. Install OpenSSH, then run 'envport doctor'.") from None
        except subprocess.TimeoutExpired:
            raise OpsError("SSH_TIMEOUT", "The server did not respond within 60 seconds. "
                           "Run 'envport doctor PROJECT ENVIRONMENT' to check the connection.") from None
        except OSError:
            raise OpsError("SSH_FAILED", "ssh could not be started. Run 'envport doctor'.") from None
        if process.returncode == 255:
            raise OpsError("SSH_FAILED", "Could not connect over SSH. Check the server address, your SSH key, "
                           "and that the host key is already trusted. Run 'envport doctor PROJECT ENVIRONMENT'.")
        if process.returncode == 127:
            raise OpsError("REMOTE_PYTHON_MISSING", "Python was not found on the server. Install Python 3.6 "
                           "or newer there, or set remote_python in the profile.")
        if process.returncode:
            raise OpsError("REMOTE_PYTHON_FAILED", "The server's Python could not run EnvPort. It needs "
                           "Python 3.6 or newer; set remote_python in the profile to a newer one.")
        try:
            result = json.loads(process.stdout)
            if not isinstance(result, dict) or not result.get("ok"):
                code = result.get("code") if isinstance(result, dict) else None
                details = result.get("details", {}) if isinstance(result, dict) else {}
                duplicate = details.get("duplicate_key") if isinstance(details, dict) else None
                safe_details = {}
                import re
                if isinstance(duplicate, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", duplicate):
                    safe_details["duplicate_key"] = duplicate
                line = details.get("line") if isinstance(details, dict) else None
                if type(line) is int and 0 < line < 10 ** 7:
                    safe_details["line"] = line
                if code not in REMOTE_MESSAGES:
                    code = "REMOTE_OPERATION_FAILED"
                raise OpsError(code, REMOTE_MESSAGES[code], safe_details)
            return result
        except ValueError:
            raise OpsError("INVALID_RECEIPT", "The server returned an unexpected reply; raw output was suppressed. "
                           "Run 'envport doctor PROJECT ENVIRONMENT'.") from None


def decoded(result):
    try:
        data = base64.b64decode(result["data"], validate=True)
        if len(data) > MAX_CONFIG:
            raise ValueError()
        dotenv(data)
        return data
    except (KeyError, ValueError, TypeError):
        raise OpsError("INVALID_RECEIPT", "Remote configuration receipt was invalid.") from None
