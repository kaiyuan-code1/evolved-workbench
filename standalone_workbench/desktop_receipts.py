"""Read only dispatch receipts for already enrolled parents when a Desktop turn exceeds the API limit."""

from contextlib import closing
import json
import mmap
import os
from pathlib import Path
import re
import sqlite3


def _parent_turn(path, parent, allowed):
    result = {}
    # Scan native record type literals in-place. Unrelated prompts, tool arguments and outputs
    # are never decoded or copied into the workbench. End at the last complete JSONL record.
    pattern = re.compile(rb'"type"\s*:\s*"(?:SubAgentActivity|task_started)"')
    with path.open("rb") as file:
        first = json.loads(file.readline())
        if first.get("type") != "session_meta" or first.get("payload", {}).get("id") != parent:
            return []
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as source:
            end = source.rfind(b"\n") + 1
            for match in pattern.finditer(source, file.tell(), end):
                left = source.rfind(b"\n", 0, match.start()) + 1
                right = source.find(b"\n", match.end(), end)
                if right < 0 or right - left > 64 * 1024:
                    continue
                record = json.loads(source[left:right])
                data = record.get("payload", {})
                turn = data.get("turn_id")
                if record.get("type") != "event_msg" or turn not in allowed:
                    continue
                if data.get("type") == "task_started":
                    result.setdefault(turn, {"id": turn, "status": "unknown", "activities": []})
                    continue
                item = data.get("item", {})
                if (turn in result and data.get("type") == "item_completed" and data.get("thread_id") == parent
                        and item.get("type") == "SubAgentActivity" and item.get("kind") in {"started", "interacted"}
                        and item.get("agent_path") in allowed[turn] and isinstance(item.get("id"), str)
                        and isinstance(item.get("agent_thread_id"), str)):
                    result[turn]["activities"].append({"id": item["id"], "kind": item["kind"],
                                                      "child": item["agent_thread_id"], "path": item["agent_path"]})
    return list(result.values())


def scoped_parents(bindings, requested, home=None):
    allowed = {}
    if not isinstance(requested, list) or not all(isinstance(parent, str) for parent in requested):
        raise ValueError("无效的宿主父线程集合")
    for row in bindings:
        if row["parent"] in requested and not row["proven"]:
            allowed.setdefault(row["parent"], {}).setdefault(row["parent_turn"], set()).add(row["path"])
    if not allowed:
        return {}
    home = Path(home or os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    roots = [(home / name).resolve() for name in ("sessions", "archived_sessions")]
    result = {}
    try:
        with closing(sqlite3.connect((home / "state_5.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            for parent, turns in allowed.items():
                row = db.execute("SELECT rollout_path FROM threads WHERE id=?", (parent,)).fetchone()
                if row and row[0]:
                    path = Path(row[0]).resolve()
                    # Codex on Windows also records extended-length drive paths.
                    if path.is_file() and any(root.is_dir() and directory.samefile(root)
                                              for directory in path.parents for root in roots):
                        try:
                            result[parent] = _parent_turn(path, parent, turns)
                        except (OSError, ValueError):
                            pass
    except (OSError, sqlite3.Error):
        pass
    return result
