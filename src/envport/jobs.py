"""Detached deterministic workers. Raw child stdout/stderr are never persisted."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone

from .profiles import state_root
from .safety import OpsError, name, read_private, write_json


def now():
    return datetime.now(timezone.utc).isoformat()


def path(ops, identifier):
    name(identifier)
    return state_root(ops.data_dir / "jobs") / (identifier + ".json")


def start(ops, project, environment, kind, task):
    identifier = uuid.uuid4().hex
    state = {"ok": True, "id": identifier, "project": project, "environment": environment,
             "kind": kind, "task": task, "status": "queued", "created_at": now()}
    write_json(path(ops, identifier), state)
    argv = [sys.executable, "-m", "envport", "--profile-dir", str(ops.profile_dir),
            "--data-dir", str(ops.data_dir), "_worker", identifier]
    try:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        # Reap children while a long-lived MCP server stays alive, without blocking
        # the caller. On CLI exit the independent worker is adopted by the OS.
        def reap():
            process.wait()
            try:
                value = json.loads(read_private(path(ops, identifier)))
                if value["status"] in {"queued", "running"}:
                    value.update(status="interrupted", code="WORKER_EXITED", finished_at=now())
                    write_json(path(ops, identifier), value, replace=True)
            except Exception:
                pass
        threading.Thread(target=reap, daemon=True).start()
    except OSError:
        state.update(status="failed", code="WORKER_START_FAILED", finished_at=now())
        write_json(path(ops, identifier), state, replace=True)
        raise OpsError("WORKER_START_FAILED", "Could not launch the background worker.") from None
    return {"ok": True, "id": identifier, "status": "queued"}


def status(ops, identifier):
    try:
        state = json.loads(read_private(path(ops, identifier)))
        if state["status"] == "queued" and (datetime.now(timezone.utc) - datetime.fromisoformat(state["created_at"])).total_seconds() > 60:
            state.update(status="interrupted", code="WORKER_STARTUP_TIMEOUT")
        if state["status"] == "running":
            try:
                os.kill(state["worker_pid"], 0)
            except ProcessLookupError:
                state.update(status="interrupted", code="WORKER_DISAPPEARED")
        # Do not expose internal process IDs or raw commands.
        return {k: v for k, v in state.items() if k not in {"worker_pid"}}
    except (OSError, ValueError, KeyError):
        raise OpsError("JOB_NOT_FOUND", "Job receipt is missing or invalid.") from None


def worker(ops, identifier):
    receipt = path(ops, identifier)
    # Duplicate workers must not execute a task twice.
    import fcntl
    lock_path = receipt.with_suffix(".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        state = json.loads(read_private(receipt))
        if state["status"] != "queued":
            return
        state.update(status="running", worker_pid=os.getpid(), started_at=now())
        write_json(receipt, state, replace=True)
        try:
            profile = ops.profile(state["project"], state["environment"])
            child_env = os.environ.copy()
            if state["kind"] == "task":
                task = profile["tasks"][state["task"]]
                from .credentials import lookup
                for variable, reference in task.get("secret_env", {}).items():
                    child_env[variable] = lookup(reference)
                argv, cwd = task["argv"], task["cwd"]
                timeout = task.get("timeout_seconds", 3600)
            else:
                # Recheck identity immediately before triggering deployment.
                ops.status(state["project"], state["environment"])
                github = profile["github"]
                argv = ["gh", "workflow", "run", github["workflow"], "--repo", github["repository"], "--ref", github["ref"]]
                cwd, timeout = None, 60
            child = subprocess.Popen(argv, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True, close_fds=True)
            # Detached child gets its own group; timeout terminates descendants too.
            try:
                code = child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                # macOS reports EPERM (not ESRCH) for a group whose members have all
                # exited but are not yet reaped; either way there is nothing to signal.
                gone = (ProcessLookupError, PermissionError)
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                except gone:
                    pass
                # The leader may exit while descendants ignore TERM. Watch the
                # group, then KILL it independently of the leader's exit state.
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    child.poll()
                    try:
                        os.killpg(child.pid, 0)
                    except gone:
                        break
                    time.sleep(0.05)
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except gone:
                    pass
                child.wait()
                raise OpsError("JOB_TIMEOUT", "Job exceeded its configured time limit.") from None
            state.update(status="succeeded" if code == 0 else "failed", exit_code=code)
            if state["kind"] == "deploy" and code == 0:
                state["deployment_triggered"] = True
                state["deployment_verified"] = False
        except OpsError as error:
            state.update(status="failed", code=error.code)
        except FileNotFoundError:
            # The task's program (or gh for deployments) is not installed or cwd is missing.
            state.update(status="failed", code="COMMAND_NOT_FOUND")
        except Exception:
            state.update(status="failed", code="JOB_FAILED")
        state["finished_at"] = now()
        write_json(receipt, state, replace=True)


def watch(ops, identifier, timeout=60):
    deadline = time.monotonic() + timeout
    while True:
        state = status(ops, identifier)
        if state["status"] not in {"queued", "running"} or time.monotonic() >= deadline:
            return state
        time.sleep(0.25)
