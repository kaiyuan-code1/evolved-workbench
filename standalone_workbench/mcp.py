"""MCP 2025-11-25 stdio adapter for the standalone workbench."""

from pathlib import Path
import traceback
from typing import BinaryIO

from .command import dispatch
from .wire import MAX_FRAME_BYTES, decode_json, json_text, write_json


PROTOCOL_VERSION = "2025-11-25"
TOOL = {
    "name": "workbench",
    "description": (
        "Run a standalone workbench request against the store fixed at launch. "
        "Pass the same request object as the CLI, with a stable request_id for writes."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "projects", "status", "artifact", "request", "resume", "impact",
                    "trace", "sample_status", "sample_artifact",
                    "register", "record", "check", "reconcile",
                ],
            },
            "project": {"type": "string"},
            "spec": {"type": "string"},
            "request_id": {"type": "string"},
            "kind": {"type": "string"},
            "data": {"type": "object"},
            "sha256": {"type": "string"},
            "original": {"type": "string"},
            "handoff": {"type": "integer", "minimum": 1},
            "origin": {"type": "string"},
            "base": {"type": "string"},
            "head": {"type": "string"},
            "ac": {"type": "string"},
            "stage": {"type": "string"},
            "role": {"type": "string"},
            "actor": {"type": "string"},
            "task": {"type": "string"},
            "at": {"oneOf": [{"type": "integer", "minimum": 1}, {"type": "string"}]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            "after": {"type": "string"},
            "versions_after": {"type": "string"},
            "root_candidate": {"type": "integer", "minimum": 1},
            "root_evidence": {"type": "integer", "minimum": 1},
            "sample": {"enum": ["layout", "orders"]},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
}


def _error(code: int, message: str, request_id: str | int | None = None) -> dict:
    response = {"jsonrpc": "2.0", "error": {"code": code, "message": message}}
    if request_id is not None:
        response["id"] = request_id
    return response


def _valid_initialize(params: dict) -> bool:
    client = params.get("clientInfo")
    return (
        isinstance(params.get("protocolVersion"), str)
        and isinstance(params.get("capabilities"), dict)
        and isinstance(client, dict)
        and isinstance(client.get("name"), str)
        and isinstance(client.get("version"), str)
    )


class Server:
    def __init__(self, directory: Path):
        self.directory = directory
        self.state = "awaiting_initialize"

    def receive(self, message: object) -> dict | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(-32600, "Invalid Request")
        method = message.get("method")
        if not isinstance(method, str):
            return _error(-32600, "Expected a JSON-RPC method")
        params = message.get("params", {})
        valid_params = isinstance(params, dict) and isinstance(params.get("_meta", {}), dict)
        if "id" not in message:
            if (
                method == "notifications/initialized"
                and self.state == "awaiting_initialized"
                and valid_params
            ):
                self.state = "ready"
            return None

        request_id = message["id"]
        if type(request_id) not in (str, int):
            return _error(-32600, "Expected a string or integer request ID")
        if not valid_params:
            return _error(-32602, "Expected object params and metadata", request_id)

        if method == "initialize":
            if self.state != "awaiting_initialize":
                return _error(-32600, "Initialization already negotiated", request_id)
            if not _valid_initialize(params):
                return _error(
                    -32602, "Expected protocolVersion, capabilities and clientInfo", request_id
                )
            self.state = "awaiting_initialized"
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "standalone-workbench", "version": "1.0"},
            }
        elif method == "ping":
            result = {}
        elif self.state != "ready":
            return _error(-32000, "Complete MCP initialization first", request_id)
        elif method == "tools/list":
            if params.keys() - {"_meta"}:
                return _error(-32602, "Invalid tools/list parameters", request_id)
            result = {"tools": [TOOL]}
        elif method == "tools/call":
            if params.keys() - {"name", "arguments", "_meta"}:
                return _error(-32602, "Invalid tools/call parameters", request_id)
            if params.get("name") != TOOL["name"]:
                return _error(-32602, "Unknown tool", request_id)
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict):
                return _error(-32602, "Expected an arguments object", request_id)
            try:
                value = dispatch(self.directory, arguments)
                result = {
                    "content": [{"type": "text", "text": json_text(value)}],
                    "isError": not value["ok"],
                }
            except Exception:
                traceback.print_exc()
                return _error(-32603, "Internal workbench error", request_id)
        else:
            return _error(-32601, "Method not found", request_id)
        return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve(directory: Path, source: BinaryIO, sink: BinaryIO) -> None:
    server = Server(directory)
    while True:
        raw = source.readline(MAX_FRAME_BYTES + 2)
        if not raw:
            return
        if len(raw) > MAX_FRAME_BYTES + 1 or not raw.endswith(b"\n"):
            write_json(sink, _error(-32600, "Expected a bounded newline-delimited MCP message"))
            return
        try:
            message = decode_json(raw[:-1], MAX_FRAME_BYTES)
        except ValueError:
            response = _error(-32700, "Parse error")
        else:
            response = server.receive(message)
        if response is not None:
            write_json(sink, response)
