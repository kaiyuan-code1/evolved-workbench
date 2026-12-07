"""UTF-8 JSON shared by the CLI and MCP transports."""

import json
from typing import BinaryIO


MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_FRAME_BYTES = 4 * MAX_REQUEST_BYTES + 64 * 1024


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"Duplicate JSON key {key!r}")
        value[key] = item
    return value


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def decode_json(raw: bytes, limit: int = MAX_REQUEST_BYTES) -> object:
    if len(raw) > limit:
        raise ValueError(f"JSON input exceeds {limit} bytes")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        # Reject non-finite numbers (including overflow) and escaped lone surrogates.
        json_text(value).encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("JSON request must contain valid UTF-8 text") from exc
    except RecursionError as exc:
        raise ValueError("JSON request is nested too deeply") from exc
    return value


def write_json(sink: BinaryIO, value: object) -> None:
    sink.write((json_text(value) + "\n").encode("utf-8"))
    sink.flush()
