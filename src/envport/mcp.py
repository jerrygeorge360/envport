"""Thin MCP stdio adapter. No independent execution or credential logic."""

import json
import sys
import threading

from . import __version__
from .safety import OpsError

SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def schema(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


STRING = {"type": "string", "minLength": 1}
TARGET = {"project": STRING, "environment": STRING}


def tool(name, description, properties, required, readonly=True):
    return {"name": name, "description": description, "inputSchema": schema(properties, required),
            "annotations": {"readOnlyHint": readonly, "destructiveHint": not readonly,
                            "openWorldHint": True}}


TOOLS = [
    tool("environment_status", "Verify configured SSH target and environment; return no values.", TARGET, list(TARGET)),
    tool("config_pull", "Save an env-file snapshot privately outside Git. Excludes database overrides.",
         {**TARGET, "destination": STRING}, list(TARGET), False),
    tool("config_diff", "Compare a private local file with remote configuration; return key names only.",
         {**TARGET, "source": STRING}, [*TARGET, "source"]),
    tool("config_push", "Preview by default. apply=true backs up and atomically replaces remote .env. Runtime reload is separate.",
         {**TARGET, "source": STRING, "apply": {"type": "boolean"}}, [*TARGET, "source"], False),
    tool("config_set",
         "Set one key in the remote .env. For secrets, use prompt=true: when applying, a desktop popup "
         "asks the user to type the value (and optionally save it in their keychain as save_as), so you "
         "never see it. Never ask the user to paste a secret into the chat. Or use from_secret, a "
         "credential name already in the keychain. value is only for non-secret settings. Preview by "
         "default; apply=true backs up the file first. The value is never returned.",
         {**TARGET, "key": STRING, "from_secret": STRING, "value": {"type": "string"},
          "prompt": {"type": "boolean"}, "save_as": STRING, "apply": {"type": "boolean"}},
         [*TARGET, "key"], False),
    tool("doctor",
         "Check what EnvPort needs on this computer and, given project and environment, on that server. "
         "Failed checks include the exact command to fix them. Explain them to the user and ask before "
         "running any install command; never install anything without their approval.",
         TARGET, []),
    tool("deployment_status", "Read GitHub Actions states and commits without raw logs.", TARGET, list(TARGET)),
    tool("deployment_start", "Trigger only the workflow and ref registered in the profile. Returns a background job ID.",
         TARGET, list(TARGET), False),
    tool("task_start", "Start a registered local task. No arbitrary commands or raw process output.",
         {**TARGET, "task": STRING}, [*TARGET, "task"], False),
    tool("job_status", "Read a background job receipt. A trigger succeeding is not a completed deployment.",
         {"id": STRING}, ["id"]),
    tool("job_watch", "Wait up to 60 seconds for a job to complete, without running model computation.",
         {"id": STRING, "timeout": {"type": "integer", "minimum": 0, "maximum": 60}}, ["id"]),
]


def validate(tool_name, arguments):
    definition = next((entry for entry in TOOLS if entry["name"] == tool_name), None)
    if definition is None or not isinstance(arguments, dict):
        raise OpsError("INVALID_TOOL", "Unknown tool or invalid arguments.")
    spec = definition["inputSchema"]
    if set(arguments) - set(spec["properties"]) or set(spec["required"]) - set(arguments):
        raise OpsError("INVALID_ARGUMENTS", "Tool arguments do not match its schema.")
    for key, value in arguments.items():
        kind = spec["properties"][key]["type"]
        minimum = spec["properties"][key].get("minLength", 0)
        if ((kind == "string" and (not isinstance(value, str) or len(value) < minimum or len(value) > 4096))
                or (kind == "boolean" and type(value) is not bool)
                or (kind == "integer" and (type(value) is not int or not 0 <= value <= 60))):
            raise OpsError("INVALID_ARGUMENTS", "Tool argument has an invalid type or range.")


def invoke(ops, tool_name, arguments):
    validate(tool_name, arguments)
    a = arguments
    if tool_name == "environment_status":
        return ops.status(a["project"], a["environment"])
    if tool_name == "config_pull":
        return ops.pull(a["project"], a["environment"], a.get("destination"))
    if tool_name == "config_diff":
        return ops.diff(a["project"], a["environment"], a["source"])
    if tool_name == "config_push":
        return ops.push(a["project"], a["environment"], a["source"], a.get("apply", False))
    if tool_name == "config_set":
        return ops.set_key(a["project"], a["environment"], a["key"], a.get("from_secret"),
                           a.get("value"), a.get("apply", False), a.get("prompt", False), a.get("save_as"))
    if tool_name == "doctor":
        from .doctor import run
        return run(ops, a.get("project"), a.get("environment"))
    if tool_name == "deployment_status":
        return ops.deploy_status(a["project"], a["environment"])
    if tool_name == "deployment_start":
        return ops.start(a["project"], a["environment"], "deploy")
    if tool_name == "task_start":
        return ops.start(a["project"], a["environment"], "task", a["task"])
    if tool_name == "job_status":
        return ops.job_status(a["id"])
    from .jobs import watch
    return watch(ops, a["id"], a.get("timeout", 60))


def serve(ops, input_stream=None, output_stream=None):
    source, output = input_stream or sys.stdin, output_stream or sys.stdout
    lock = threading.Lock()
    logging_enabled = threading.Event()
    stopped = threading.Event()

    def emit(message):
        with lock:
            if not stopped.is_set():
                output.write(json.dumps(message) + "\n")
                output.flush()

    def completion(identifier):
        import time
        try:
            while not stopped.wait(1):
                state = ops.job_status(identifier)
                if state["status"] not in {"queued", "running"}:
                    if logging_enabled.is_set():
                        emit({"jsonrpc": "2.0", "method": "notifications/message", "params": {
                            "level": "info", "logger": "envport.jobs", "data": state}})
                    return
        except Exception:
            return

    try:
        for line in source:
            identifier = None
            try:
                request = json.loads(line)
                if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                    raise ValueError()
                identifier = request.get("id")
                if identifier is None:
                    continue
                if type(identifier) not in {str, int}:
                    raise ValueError()
                method = request.get("method")
                params = request.get("params", {})
                if not isinstance(params, dict):
                    raise ValueError()
                if method == "initialize":
                    version = params.get("protocolVersion")
                    result = {"protocolVersion": version if version in SUPPORTED else SUPPORTED[0],
                              "capabilities": {"tools": {}, "logging": {}},
                              "serverInfo": {"name": "envport", "version": __version__}}
                elif method == "ping":
                    result = {}
                elif method == "logging/setLevel":
                    if params.get("level") in {"debug", "info"}:
                        logging_enabled.set()
                    else:
                        logging_enabled.clear()
                    result = {}
                elif method == "tools/list":
                    result = {"tools": TOOLS}
                elif method == "tools/call":
                    try:
                        value = invoke(ops, params.get("name"), params.get("arguments", {}))
                        result = {"content": [{"type": "text", "text": json.dumps(value)}],
                                  "structuredContent": value, "isError": False}
                        if params.get("name") in {"task_start", "deployment_start"}:
                            threading.Thread(target=completion, args=(value["id"],), daemon=True).start()
                    except OpsError as error:
                        value = {"ok": False, "code": error.code, "message": str(error), "details": error.details}
                        result = {"content": [{"type": "text", "text": json.dumps(value)}], "isError": True}
                    except Exception:
                        result = {"content": [{"type": "text", "text": "Operation failed; sensitive diagnostics suppressed."}], "isError": True}
                else:
                    emit({"jsonrpc": "2.0", "id": identifier, "error": {"code": -32601, "message": "Method not found."}})
                    continue
                emit({"jsonrpc": "2.0", "id": identifier, "result": result})
            except Exception:
                emit({"jsonrpc": "2.0", "id": identifier, "error": {"code": -32600, "message": "Invalid request."}})
    finally:
        stopped.set()
