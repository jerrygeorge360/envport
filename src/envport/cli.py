import argparse
import getpass
import json
import sys
from pathlib import Path

from .operations import Operations
from .profiles import default_config, default_data, load
from .safety import OpsError, atomic_write, name, no_symlinks


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's normal message can repeat a pasted credential.
        raise OpsError("INVALID_ARGUMENTS", "Invalid arguments; use --help for supported commands.")


def parser():
    root = Parser(description="Development operations with secret-free receipts.")
    root.add_argument("--profile-dir", default=str(default_config() / "profiles"))
    root.add_argument("--data-dir", default=str(default_data()))
    commands = root.add_subparsers(dest="command", required=True)

    def target(command):
        command.add_argument("project")
        command.add_argument("environment")
        return command

    target(commands.add_parser("status", help="Verify SSH and environment identity."))
    config = commands.add_parser("config").add_subparsers(dest="action", required=True)
    pull = target(config.add_parser("pull"))
    pull.add_argument("--destination")
    for action in ("diff", "push"):
        command = target(config.add_parser(action))
        command.add_argument("--source", required=True)
        if action == "push":
            command.add_argument("--apply", action="store_true", help="Back up and replace after a default preview.")
    setter = target(config.add_parser("set", help="Set one key on the server, previewing first."))
    setter.add_argument("key")
    source = setter.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-secret", help="Name of a credential saved with 'envport secret set'.")
    source.add_argument("--value", help="A non-secret value. Never pass secrets here.")
    source.add_argument("--prompt", action="store_true", help="Ask for the value in a desktop popup when applying.")
    setter.add_argument("--save-as", help="Keychain name offered in the popup (default: project-environment-key).")
    setter.add_argument("--apply", action="store_true", help="Back up and update after a default preview.")
    deploy = commands.add_parser("deploy").add_subparsers(dest="action", required=True)
    for action in ("status", "start"):
        target(deploy.add_parser(action))
    task = commands.add_parser("task").add_subparsers(dest="action", required=True)
    target(task.add_parser("start")).add_argument("task")
    jobs = commands.add_parser("jobs").add_subparsers(dest="action", required=True)
    jobs.add_parser("status").add_argument("id")
    watch = jobs.add_parser("watch")
    watch.add_argument("id")
    watch.add_argument("--timeout", type=int, default=60)
    profiles = commands.add_parser("profiles").add_subparsers(dest="action", required=True)
    profiles.add_parser("list")
    install = target(profiles.add_parser("install"))
    install.add_argument("source", help="Secret-free profile JSON template.")
    secret = commands.add_parser("secret").add_subparsers(dest="action", required=True)
    for action in ("set", "status"):
        secret.add_parser(action).add_argument("name")
    doctor = commands.add_parser("doctor", help="Check what EnvPort needs and how to fix anything missing.")
    doctor.add_argument("project", nargs="?")
    doctor.add_argument("environment", nargs="?")
    doctor.add_argument("--json", action="store_true", help="Print the report as JSON.")
    commands.add_parser("mcp", help="Serve newline-delimited MCP over stdio.")
    commands.add_parser("_worker", help=argparse.SUPPRESS).add_argument("id")
    return root


def execute(args, ops):
    if args.command == "status":
        return ops.status(args.project, args.environment)
    if args.command == "config":
        if args.action == "pull":
            return ops.pull(args.project, args.environment, args.destination)
        if args.action == "diff":
            return ops.diff(args.project, args.environment, args.source)
        if args.action == "set":
            return ops.set_key(args.project, args.environment, args.key, args.from_secret, args.value,
                               args.apply, args.prompt or False, args.save_as)
        return ops.push(args.project, args.environment, args.source, args.apply)
    if args.command == "deploy":
        if args.action == "status":
            return ops.deploy_status(args.project, args.environment)
        return ops.start(args.project, args.environment, "deploy")
    if args.command == "task":
        return ops.start(args.project, args.environment, "task", args.task)
    if args.command == "jobs":
        if args.action == "status":
            return ops.job_status(args.id)
        if not 0 <= args.timeout <= 60:
            raise OpsError("INVALID_TIMEOUT", "Watch timeout must be between zero and 60 seconds.")
        from .jobs import watch
        return watch(ops, args.id, args.timeout)
    if args.command == "profiles":
        if args.action == "list":
            found = []
            for path in sorted(ops.profile_dir.glob("*/*.json")):
                profile = load(ops.profile_dir, path.parent.name, path.stem)
                found.append({"project": profile["project"], "environment": profile["environment"]})
            return {"ok": True, "profiles": found}
        destination = ops.profile_dir / name(args.project) / (name(args.environment) + ".json")
        # Validate the source in place, using the same loader as execution.
        source = no_symlinks(Path(args.source).expanduser())
        if source.suffix != ".json":
            raise OpsError("INVALID_PROFILE", "Profile source must be a JSON file.")
        load(source.parent.parent, source.parent.name, source.stem)
        atomic_write(destination, source.read_bytes())
        return {"ok": True, "project": args.project, "environment": args.environment, "installed": True}
    if args.command == "secret":
        from .credentials import lookup, save
        if args.action == "status":
            lookup(args.name)
            return {"ok": True, "present": True}
        if not sys.stdin.isatty():
            raise OpsError("TERMINAL_REQUIRED", "Set credentials from an interactive terminal; values are never command arguments.")
        return save(args.name, getpass.getpass("Credential (hidden): "))
    if args.command == "doctor":
        from .doctor import render, run
        report = run(ops, args.project, args.environment)
        if args.json or not sys.stdout.isatty():
            return report
        print(render(report))
        return None
    if args.command == "_worker":
        from .jobs import worker
        worker(ops, args.id)
        return None
    if args.command == "mcp":
        from .mcp import serve
        serve(ops)
        return None
    raise OpsError("INVALID_ARGUMENTS", "Unsupported command.")


def main():
    try:
        args = parser().parse_args()
        result = execute(args, Operations(args.profile_dir, args.data_dir))
        if result is not None:
            print(json.dumps(result, sort_keys=True))
        return 0
    except OpsError as error:
        print(json.dumps({"ok": False, "code": error.code, "message": str(error), "details": error.details}))
        return 1
    except KeyboardInterrupt:
        print(json.dumps({"ok": False, "code": "INTERRUPTED", "message": "Operation interrupted."}))
        return 130
    except Exception:
        # Never include exception repr/traceback: providers can embed credentials.
        print(json.dumps({"ok": False, "code": "OPERATION_FAILED", "message": "Operation failed; sensitive diagnostics were suppressed."}))
        return 1
