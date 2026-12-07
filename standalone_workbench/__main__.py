"""Run the standalone workbench CLI or MCP server."""

import argparse
from pathlib import Path
import sqlite3
import sys

from .command import dispatch
from .mcp import serve
from .wire import MAX_FRAME_BYTES, decode_json, write_json


def _read_request(request: str) -> object:
    if request == "-":
        return decode_json(sys.stdin.buffer.read(MAX_FRAME_BYTES + 1), MAX_FRAME_BYTES)
    with Path(request).open("rb") as source:
        return decode_json(source.read(MAX_FRAME_BYTES + 1), MAX_FRAME_BYTES)


def _call(directory: Path, request: str) -> int:
    try:
        payload = _read_request(request)
    except OSError as exc:
        result = {"ok": False, "code": "request_io", "message": str(exc)}
    except ValueError as exc:
        result = {"ok": False, "code": "invalid_request", "message": str(exc)}
    else:
        result = dispatch(directory, payload)
    write_json(sys.stdout.buffer, result)
    if result["ok"]:
        return 0
    if result["code"] == "test_failed":
        return 1
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--store", required=True, type=Path, metavar="DIR")
    entries = parser.add_subparsers(dest="entry", required=True)
    call = entries.add_parser("call", help="Run one JSON request")
    call.add_argument("request", metavar="REQUEST", help="UTF-8 JSON file path, or - for stdin")
    entries.add_parser("mcp", help="Serve MCP 2025-11-25 over stdio")
    preview = entries.add_parser("preview", help="Serve the read-only browser preview on loopback")
    preview.add_argument("--port", type=int, default=0, help="Preview port (0 picks a free port)")
    preview.add_argument("--project-titles", type=Path, metavar="JSON", help="Optional project ID to display title mapping")
    activity = entries.add_parser("activity", help="Manage scoped Desktop task bindings in the local store")
    activity.add_argument("operation", choices=("enroll", "targets", "history"))
    activity.add_argument("--project", required=True)
    activity.add_argument("--spec", required=True)
    activity.add_argument("--input", type=Path, metavar="JSON", help="Enrollment JSON file (enroll defaults to stdin)")
    args = parser.parse_args()
    try:
        directory = args.store.resolve()
    except (OSError, RuntimeError) as exc:
        parser.error(f"Cannot resolve --store ({exc})")
    if args.entry == "call":
        return _call(directory, args.request)
    if args.entry == "activity":
        from .desktop_activity import main as desktop_activity

        command = [args.operation, "--store", str(directory), "--project", args.project, "--spec", args.spec]
        if args.input is not None:
            if args.operation != "enroll":
                activity.error("--input is only supported for enroll")
            command.extend(("--input", str(args.input)))
        try:
            desktop_activity(command)
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(f"Desktop activity could not be read or enrolled: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.entry == "preview":
        from .viewer import serve as serve_preview

        try:
            serve_preview(directory, args.port, args.project_titles)
        except (OSError, ValueError) as exc:
            print(f"Preview could not start: {exc}", file=sys.stderr)
            return 2
        return 0
    serve(directory, sys.stdin.buffer, sys.stdout.buffer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
