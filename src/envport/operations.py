import base64
import json
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .profiles import load, state_root
from .remote import SSH, decoded
from .safety import OpsError, atomic_write, difference, dotenv, name, outside_git, read_private


def gh_signed_in():
    try:
        return subprocess.run(["gh", "auth", "status"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class Operations:
    def __init__(self, profile_dir, data_dir, transport=SSH):
        self.profile_dir = Path(profile_dir).absolute()
        self.data_dir = Path(data_dir).absolute()
        self.transport = transport

    def profile(self, project, environment):
        return load(self.profile_dir, project, environment)

    def status(self, project, environment):
        profile = self.profile(project, environment)
        result = self.transport(profile).call("status")
        return {"ok": True, "project": project, "environment": environment,
                "environment_verified": result.get("environment_verified") is True,
                "key_count": result["key_count"]}

    def pull(self, project, environment, destination=None):
        profile = self.profile(project, environment)
        if destination is None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            destination = self.data_dir / "snapshots" / project / environment / (stamp + "-" + uuid.uuid4().hex[:8] + ".env")
        destination = outside_git(Path(destination).expanduser())
        result = self.transport(profile).call("pull")
        data = decoded(result)
        atomic_write(destination, data)
        return {"ok": True, "project": project, "environment": environment,
                "destination": str(destination), "key_count": len(dotenv(data)),
                "snapshot_scope": "env_file_only", "database_overrides_included": False}

    def diff(self, project, environment, source):
        profile = self.profile(project, environment)
        local = dotenv(read_private(Path(source).expanduser()))
        remote = dotenv(decoded(self.transport(profile).call("pull")))
        return {"ok": True, **difference(local, remote)}

    def push(self, project, environment, source, apply=False):
        profile = self.profile(project, environment)
        incoming = read_private(Path(source).expanduser())
        values = dotenv(incoming)
        if any(values.get(k) != v for k, v in profile["expected_env"].items()):
            raise OpsError("ENVIRONMENT_MISMATCH", "Source configuration does not match the target environment.")
        ssh = self.transport(profile)
        previous = ssh.call("pull")
        changes = difference(values, dotenv(decoded(previous)))
        if not apply:
            return {"ok": True, "applied": False, "changes": changes,
                    "next_step": "Repeat with --apply to back up and replace the remote env file."}
        result = ssh.call("push", revision=previous["revision"], data=base64.b64encode(incoming).decode("ascii"))
        return {"ok": True, "applied": True, "changes": changes,
                "backup": result["backup"], "key_count": result["key_count"],
                "runtime_reload_required": True}

    def set_key(self, project, environment, key, from_secret=None, value=None, apply=False,
                prompt=False, save_as=None):
        """Set one key on the server.

        The value comes from the keyring (from_secret), a desktop popup (prompt) or is a
        non-secret literal (value). A popup appears only when applying, after the target
        has been checked, so the user types the value once.
        """
        from .editing import KEY, set_value
        if [from_secret is not None, value is not None, prompt is True].count(True) != 1:
            raise OpsError("INVALID_ARGUMENTS", "Give exactly one of from_secret, value or prompt.")
        if save_as is not None and not prompt:
            raise OpsError("INVALID_ARGUMENTS", "save_as can only be used with prompt.")
        if not isinstance(key, str) or not KEY.match(key):
            raise OpsError("INVALID_KEY", "Keys use letters, numbers and underscores, and cannot start with a number.")
        profile = self.profile(project, environment)
        if key in profile["expected_env"]:
            raise OpsError("IDENTITY_KEY", "Environment identity keys cannot be changed with config set.")
        save_name = name(save_as) if save_as is not None else None
        if from_secret is not None:
            from .credentials import lookup
            value = lookup(from_secret)
        ssh = self.transport(profile)
        previous = ssh.call("pull")
        original = decoded(previous)
        source = "keyring" if from_secret is not None else "popup" if prompt else "literal"
        if prompt and not apply:
            return {"ok": True, "key": key, "applied": False, "value_source": source,
                    "action": "update" if key in dotenv(original) else "add",
                    "next_step": "Repeat with apply; a popup will ask the user for the value."}
        saved_as = None
        if prompt:
            from . import credentials, prompt as popup
            if save_name is None:
                save_name = (project + "-" + environment + "-" + key).lower().replace("_", "-")[:64]
            try:
                credentials.backend()
                offer = save_name
            except OpsError:
                offer = None  # No usable keychain: the value is used once.
            value, save = popup.ask(project, environment, key, offer)
        updated, action = set_value(original, key, value)
        if prompt and save:
            credentials.save(save_name, value)
            saved_as = save_name
        values = dotenv(updated)
        if any(values.get(k) != v for k, v in profile["expected_env"].items()):
            raise OpsError("ENVIRONMENT_MISMATCH", "Updated configuration does not match the target environment.")
        receipt = {"ok": True, "key": key, "action": action, "value_source": source,
                   "changes": difference(values, dotenv(original))}
        if prompt:
            receipt["saved_as"] = saved_as
        if action == "unchanged" or not apply:
            receipt["applied"] = False
            if action != "unchanged":
                receipt["next_step"] = "Repeat with apply to back up the remote env file and set this key."
            return receipt
        result = ssh.call("push", revision=previous["revision"], data=base64.b64encode(updated).decode("ascii"))
        receipt.update(applied=True, backup=result["backup"], key_count=result["key_count"],
                       runtime_reload_required=True)
        return receipt

    def deploy_status(self, project, environment):
        profile = self.profile(project, environment)
        github = profile.get("github")
        if not github:
            raise OpsError("GITHUB_NOT_CONFIGURED", "This profile has no GitHub workflow configured.")
        argv = ["gh", "run", "list", "--repo", github["repository"], "--workflow", github["workflow"],
                "--branch", github["ref"], "--limit", "5", "--json",
                "databaseId,status,conclusion,headSha,url,createdAt"]
        try:
            process = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
        except FileNotFoundError:
            raise OpsError("GH_NOT_INSTALLED", "The GitHub CLI (gh) was not found. Install it, run "
                           "'gh auth login', then try again. 'envport doctor' shows how.") from None
        except (OSError, subprocess.TimeoutExpired):
            raise OpsError("GITHUB_FAILED", "The GitHub CLI did not respond. Check your connection.") from None
        if process.returncode:
            if not gh_signed_in():
                raise OpsError("GH_NOT_SIGNED_IN", "The GitHub CLI is not signed in. Run 'gh auth login'.")
            raise OpsError("GITHUB_FAILED", "GitHub could not list runs. Check the repository and workflow "
                           "names in the profile, and that your account can see them.")
        try:
            runs = json.loads(process.stdout)
            clean = []
            for run in runs:
                # Never relay run titles, logs, exception text or arbitrary provider fields.
                if run["status"] not in {"queued", "in_progress", "completed", "waiting", "requested", "pending"}:
                    raise ValueError()
                if run.get("conclusion") not in {None, "", "success", "failure", "neutral", "cancelled", "skipped", "timed_out", "action_required", "stale", "startup_failure"}:
                    raise ValueError()
                import re
                if not re.fullmatch(r"[a-fA-F0-9]{40,64}", run["headSha"]):
                    raise ValueError()
                identifier = run["databaseId"]
                if type(identifier) is not int:
                    raise ValueError()
                clean.append({"id": identifier, "status": run["status"], "conclusion": run.get("conclusion"),
                              "commit": run["headSha"],
                              "url": "https://github.com/" + github["repository"] + "/actions/runs/" + str(identifier)})
            return {"ok": True, "runs": clean}
        except (ValueError, TypeError, KeyError):
            raise OpsError("GITHUB_FAILED", "GitHub returned an unexpected reply; it was not shown.") from None

    def start(self, project, environment, kind, task=None):
        # Lazy import avoids circular worker initialization.
        from .jobs import start
        profile = self.profile(project, environment)
        if kind == "task":
            if task not in profile.get("tasks", {}):
                raise OpsError("TASK_NOT_CONFIGURED", "Only tasks registered in the profile may run.")
        elif kind == "deploy":
            if not profile.get("github"):
                raise OpsError("GITHUB_NOT_CONFIGURED", "This profile has no GitHub workflow configured.")
            self.status(project, environment)
        else:
            raise OpsError("INVALID_JOB", "Unknown operation type.")
        return start(self, project, environment, kind, task)

    def job_status(self, identifier):
        from .jobs import status
        return status(self, identifier)
