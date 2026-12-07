"""Local task bindings and operational observations from the Desktop host collector."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time


FRESH_SECONDS = 45
DATABASE = "desktop-activity.sqlite3"
TERMINAL = {"completed", "failed", "stopped"}
_LINK_FIELDS = ("parent", "parent_turn", "path", "item", "child", "turn", "task")
_DISPATCH_SEPARATOR = "__r2p_"
SCHEMA = """
CREATE TABLE IF NOT EXISTS bindings (
    key TEXT PRIMARY KEY, project TEXT NOT NULL, spec TEXT NOT NULL, version TEXT NOT NULL,
    task TEXT NOT NULL, role TEXT NOT NULL, action TEXT NOT NULL, acs TEXT NOT NULL,
    parent TEXT NOT NULL, parent_turn TEXT NOT NULL, path TEXT NOT NULL,
    item TEXT, child TEXT, turn TEXT, verified INTEGER NOT NULL DEFAULT 0, proof TEXT, dispatch TEXT,
    baseline TEXT, enrolled INTEGER NOT NULL, sampled INTEGER NOT NULL DEFAULT 0,
    observed_at INTEGER, started_at INTEGER, ended_at INTEGER,
    phase TEXT NOT NULL DEFAULT 'assigned'
);
CREATE INDEX IF NOT EXISTS binding_scope ON bindings(project,spec,version);
CREATE UNIQUE INDEX IF NOT EXISTS child_instance ON bindings(child,turn) WHERE verified=1;
CREATE TABLE IF NOT EXISTS changes (
    seq INTEGER PRIMARY KEY, binding TEXT NOT NULL, phase TEXT NOT NULL,
    sampled INTEGER NOT NULL, observed_at INTEGER, started_at INTEGER, ended_at INTEGER,
    item TEXT, child TEXT, turn TEXT
);
"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _id(parts):
    return hashlib.sha256(_json(parts).encode()).hexdigest()


def _text(value, label, limit=128):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f"无效的{label}")
    return value


def _dispatch(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def _path_parts(path):
    parent, slash, leaf = path.rpartition("/")
    name, separator, suffix = leaf.rpartition(_DISPATCH_SEPARATOR)
    return (parent + slash + name, suffix) if separator else (path, None)


def _dispatch_path(path, dispatch):
    base, suffix = _path_parts(path)
    if suffix is not None and (dispatch is None or suffix != dispatch or not base.rsplit("/", 1)[-1]):
        raise ValueError("派发路径的宿主标识与登记不符")
    if suffix is None and dispatch is not None:
        path = _text(path + _DISPATCH_SEPARATOR + dispatch, "派发路径")
    return path


def _display_name(path):
    name = path.rsplit("/", 1)[-1]
    prefix, separator, suffix = name.rpartition(_DISPATCH_SEPARATOR)
    return prefix if prefix and separator and _dispatch(suffix) else name


def _db(path, write=False):
    database = sqlite3.connect(path if write else path.resolve().as_uri() + "?mode=ro",
                               uri=not write, timeout=5)
    database.row_factory = sqlite3.Row
    return database


def _ready(path):
    db = _db(path, True)
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(bindings)")}
            for name in ("proof", "dispatch"):
                if name not in columns:
                    db.execute(f"ALTER TABLE bindings ADD COLUMN {name} TEXT")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS dispatch_token ON bindings(dispatch) WHERE dispatch IS NOT NULL")
        return db
    except Exception:
        db.close()
        raise


def _scope(directory, project, spec):
    _text(project, "项目")
    _text(spec, "Spec")
    with closing(_db(directory / "workbench.sqlite3")) as db:
        row = db.execute("SELECT version,data FROM events WHERE project=? AND spec=? AND kind='requirements' "
                         "ORDER BY id DESC LIMIT 1", (project, spec)).fetchone()
    if not row:
        raise ValueError("此项目和 Spec 没有已登记的需求")
    return row["version"], {ac["id"] for ac in json.loads(row["data"])["acs"]}


def _link_identity(row):
    acs = row["acs"]
    return (*(row[name] for name in _LINK_FIELDS), acs if isinstance(acs, str) else _json(sorted(acs)))


def _ledger_links(directory, project, spec, version):
    if __package__:
        from .activity import desktop_links
    else:
        from activity import desktop_links

    return {_link_identity(link): link for link in desktop_links(directory, project, spec, version)
            if link["host"] == "local"}


def _proof(row):
    return row["proof"] if "proof" in row.keys() else None


def _reserved_path(row):
    return ("dispatch" in row.keys() and _dispatch(row["dispatch"])
            and row["path"].endswith(_DISPATCH_SEPARATOR + row["dispatch"]))


def _supported(row):
    return _proof(row) == "ledger" or (_proof(row) == "started" and _reserved_path(row))


def _current(row, links):
    return _proof(row) != "ledger" or _link_identity(row) in links


def _applicable(row, links):
    return _current(row, links) and (not row["verified"] or _supported(row))


def read_runs(directory, project, spec, version):
    path = Path(directory) / DATABASE
    if not path.is_file():
        return []
    with closing(_db(path)) as db:
        rows = db.execute("SELECT * FROM bindings WHERE project=? AND spec=? AND version=? ORDER BY enrolled,key",
                          (project, spec, version)).fetchall()
    links = _ledger_links(directory, project, spec, version) if any(_proof(row) == "ledger" for row in rows) else {}
    return [{"id": _id(["local", row["child"], row["turn"]]) if row["verified"] else row["key"],
             "name": _display_name(row["path"]), "role": row["role"], "task": row["task"],
             "action": row["action"], "acs": json.loads(row["acs"]),
             "phase": row["phase"] if not row["verified"] or _supported(row) else "unknown",
             "observed_at": row["observed_at"], "started_at": row["started_at"], "ended_at": row["ended_at"]}
            for row in rows if _current(row, links) and (
                row["phase"] not in TERMINAL or not row["verified"] or _supported(row))]


def _change(db, row, at):
    db.execute("INSERT INTO changes(binding,phase,sampled,observed_at,started_at,ended_at,item,child,turn) "
               "VALUES(?,?,?,?,?,?,?,?,?)", (row["key"], row["phase"], at, row["observed_at"],
               row["started_at"], row["ended_at"], row["item"], row["child"], row["turn"]))


def _subscribe_to_handoffs(directory, project, spec, version, links):
    # Use the ordinary workbench's checked intent/link/turn, including thread reuse.
    # This is a collector-side operation; opening a read-only page never enrolls work.
    if not links:
        return
    with closing(_ready(directory / DATABASE)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for identity, link in links.items():
            known = db.execute("SELECT * FROM bindings WHERE child=? AND turn=? AND verified=1",
                               (link["child"], link["turn"])).fetchone()
            if known is not None:
                if ((known["project"], known["spec"], known["version"]) != (project, spec, version)
                        or _link_identity(known) != identity or known["phase"] in TERMINAL
                        or known["proof"] == "ledger"):
                    continue
            elif link.get("phase") in TERMINAL:
                continue
            acs = _json(sorted(link["acs"]))
            pending = known or db.execute("SELECT key FROM bindings WHERE project=? AND spec=? AND version=? "
                                 "AND task=? AND acs=? AND parent=? AND parent_turn=? AND path=? AND verified=0 "
                                 "AND phase NOT IN ('completed','failed','stopped') ORDER BY enrolled DESC LIMIT 1",
                                 (project,spec,version,link["task"],acs,link["parent"],link["parent_turn"],link["path"])).fetchone()
            at = int(time.time()*1000)
            key = pending["key"] if pending else _id(["ledger", project, spec, version, link["child"], link["turn"]])
            if not pending:
                db.execute("INSERT OR IGNORE INTO bindings(key,project,spec,version,task,role,action,acs,parent,"
                           "parent_turn,path,enrolled) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (key,project,spec,version,
                           link["task"],link["role"],link["action"],acs,link["parent"],link["parent_turn"],link["path"],at))
            db.execute("UPDATE bindings SET verified=1,proof='ledger',item=?,child=?,turn=?,role=?,action=? "
                       "WHERE key=? AND phase NOT IN ('completed','failed','stopped')",
                       (link["item"], link["child"], link["turn"], link["role"], link["action"], key))
            _change(db, db.execute("SELECT * FROM bindings WHERE key=?", (key,)).fetchone(), at)


def enroll(directory, project, spec, body):
    """Arm a task before dispatch. Only the host observer may resolve its execution identity."""
    version, valid_acs = _scope(directory, project, spec)
    required = {"version", "parent", "parent_turn", "path", "task", "role", "action", "acs"}
    if not isinstance(body, dict) or not required <= body.keys() <= required | {"attempt", "dispatch"}:
        raise ValueError("派发前登记任务范围，线程、回合与派发回执由宿主自动关联")
    if body["version"] != version:
        raise ValueError("任务的需求版本已经变化")
    for k in ("parent", "parent_turn", "path", "task", "role", "action"):
        _text(body[k], k)
    if not body["path"].startswith("/root/") or not body["path"].rsplit("/", 1)[-1]:
        raise ValueError("派发目标必须是已命名的子 Agent")
    attempt = _text(body["attempt"], "派发请求编号") if "attempt" in body else None
    dispatch = body.get("dispatch")
    if dispatch == "auto":
        base_path, _suffix = _path_parts(body["path"])
        dispatch = _id([project, spec, version, body["parent"], body["parent_turn"], base_path,
                        body["task"], attempt])[:32]
    elif "dispatch" in body and not _dispatch(dispatch):
        raise ValueError("无效的派发标识")
    path = _dispatch_path(body["path"], dispatch)
    acs = body["acs"]
    if not isinstance(acs, list) or not acs or len(acs) > 64 or any(
            not isinstance(ac, str) or ac not in valid_acs for ac in acs) or len(set(acs)) != len(acs):
        raise ValueError("任务只能绑定当前需求中明确列出的 AC")
    identity = [project, spec, version, body["parent"], body["parent_turn"], path, body["task"]]
    if attempt is not None:
        identity.append(attempt)
    key = _id(identity)
    values = {**body, "key": key, "project": project, "spec": spec, "acs": _json(sorted(acs)),
              "path": path, "dispatch": dispatch, "enrolled": int(time.time() * 1000)}
    with closing(_ready(directory / DATABASE)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM bindings WHERE key=?", (key,)).fetchone()
            if old:
                if any(old[k] != values[k] for k in ("role", "action", "acs", "dispatch")):
                    raise ValueError("同一任务绑定已有不同的派发范围")
            else:
                if values["dispatch"] is not None and db.execute(
                        "SELECT 1 FROM bindings WHERE dispatch=?", (values["dispatch"],)).fetchone():
                    raise ValueError("派发标识已用于其他任务绑定")
                lane = db.execute("SELECT * FROM bindings WHERE project=? AND spec=? AND version=? AND parent=? "
                                  "AND parent_turn=? AND path=? AND phase NOT IN ('completed','failed','stopped')",
                                  (project, spec, version, body["parent"], body["parent_turn"], path)).fetchall()
                links = _ledger_links(directory, project, spec, version) if any(_proof(row) == "ledger" for row in lane) else {}
                if any(_applicable(row, links) for row in lane):
                    raise ValueError("该派发目标已有当前任务，请在计划中绑定本任务覆盖的全部 AC")
                db.execute("INSERT INTO bindings(key,project,spec,version,task,role,action,acs,parent,parent_turn,"
                           "path,enrolled,dispatch) VALUES(:key,:project,:spec,:version,:task,:role,:action,"
                           ":acs,:parent,:parent_turn,:path,:enrolled,:dispatch)", values)
                _change(db, db.execute("SELECT * FROM bindings WHERE key=?", (key,)).fetchone(), values["enrolled"])
    return {"key": key, "version": version, "created": old is None, "path": path, "dispatch": dispatch}


def targets(directory, project, spec):
    version, _ = _scope(directory, project, spec)
    links = _ledger_links(directory, project, spec, version)
    _subscribe_to_handoffs(directory, project, spec, version, links)
    path = directory / DATABASE
    if not path.is_file():
        return {"version": version, "bindings": []}
    with closing(_db(path)) as db:
        rows = db.execute("SELECT *,baseline IS NOT NULL AS armed "
                          "FROM bindings WHERE project=? AND spec=? AND version=? AND "
                          "phase NOT IN ('completed','failed','stopped') ORDER BY enrolled,key",
                          (project, spec, version))
        fields = ("key", "parent", "parent_turn", "path", "item", "child", "turn", "verified", "armed")
        return {"version": version, "bindings": [{**{field: row[field] for field in fields},
                                                  "proven": bool(row["verified"] and _supported(row))}
                                                 for row in rows if _applicable(row, links)]}


def _seconds(value):
    return value if type(value) is int and value >= 0 else None


def _turn(threads, thread_id, turn_id):
    return next((turn for turn in threads.get(thread_id, []) if turn["id"] == turn_id), None)


def _edges(parent, path):
    return [edge for edge in parent.get("activities", [])
            if edge.get("path") == path and edge.get("kind") in ("started", "interacted")]


def _resolve(db, row, threads, at):
    """Resolve only a verified parent item and one exact child turn, never a display name alone."""
    parent = _turn(threads, row["parent"], row["parent_turn"])
    edges = _edges(parent, row["path"]) if parent else []
    if row["verified"] and _supported(row):
        turn = _turn(threads, row["child"], row["turn"])
        if turn:
            return (row["item"], row["child"], turn), "verified"
        return None, "unknown"
    if row["item"] or not parent:
        return None, "unknown"
    # Arm before dispatch. Old messages or a re-used idle thread must not acquire a new task.
    children = {edge["child"] for edge in edges}
    if any(not threads.get(child) for child in children):
        return None, "unknown"
    if row["baseline"] is None:
        seen = {"at": at, "children": sorted(children), "edges": [edge["id"] for edge in edges],
                "turns": [t["id"] for child in children for t in threads[child]]}
        db.execute("UPDATE bindings SET baseline=? WHERE key=?", (_json(seen), row["key"]))
        return None, "assigned"
    seen = json.loads(row["baseline"])
    candidates = [edge for edge in edges if edge["id"] not in seen["edges"]]
    starts = [edge for edge in candidates if edge["kind"] == "started"]
    if not candidates:
        return None, "assigned"
    # The parent must start the one-time host path reserved for this dispatch.
    # A reused thread needs the scoped ledger handoff.
    if len(starts) != 1 or not _reserved_path(row):
        return None, "unknown"
    edge = starts[0]
    if edge["child"] == row["parent"] or edge["child"] in seen.get("children", ()):
        return None, "unknown"
    armed = seen.get("at", row["enrolled"])
    turns = [t for t in threads.get(edge["child"], []) if t["id"] not in seen["turns"]
             and (_seconds(t.get("startedAt")) is None or t["startedAt"] >= armed // 1000)]
    if len(turns) == 1 and _seconds(turns[0].get("startedAt")) is not None:
        return (edge["id"], edge["child"], turns[0]), "verified"
    return None, "unknown"


def sample(directory, project, spec, packet):
    """Consume the allowlisted host adapter's snapshot. Only scoped transitions survive."""
    version, _ = _scope(directory, project, spec)
    if not isinstance(packet, dict) or packet.get("version", version) != version:
        return {"accepted": 0, "reason": "version_changed"}
    at, threads = packet.get("at"), packet.get("threads")
    now = int(time.time() * 1000)
    if type(at) is not int or not now - FRESH_SECONDS * 1000 <= at <= now + 2000 or not isinstance(threads, dict):
        raise ValueError("宿主观察的时间或结构无效")
    stamps = packet.get("observed_at_by_thread")
    if stamps is not None and (not isinstance(stamps, dict) or any(
            thread not in threads or type(stamp) is not int or not 0 <= stamp <= at for thread, stamp in stamps.items())):
        raise ValueError("具体线程的观察时间无效")
    if stamps is not None:
        threads = {thread: turns for thread, turns in threads.items()
                   if thread in stamps and now - stamps[thread] < FRESH_SECONDS * 1000}
    if not (directory / DATABASE).is_file():
        return {"accepted": 0}
    accepted, transitions = 0, 0
    with closing(_ready(directory / DATABASE)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT * FROM bindings WHERE project=? AND spec=? AND version=?",
                          (project, spec, version)).fetchall()
        links = _ledger_links(directory, project, spec, version) if any(_proof(row) == "ledger" for row in rows) else {}
        applicable = [row for row in rows if _applicable(row, links)]
        remaining = 0
        for row in applicable:
            if row["phase"] in TERMINAL:
                continue
            remaining += 1
            if row["enrolled"] > at or row["sampled"] >= at:
                continue
            exact, missing_phase = _resolve(db, row, threads, at)
            item, child, turn_id = row["item"], row["child"], row["turn"]
            verified = row["verified"]
            started, ended, observed = row["started_at"], row["ended_at"], row["observed_at"]
            if exact:
                item, child, turn = exact
                turn_id = turn["id"]
                started = _seconds(turn.get("startedAt"))
                ended = _seconds(turn.get("completedAt"))
                if (started is not None and started > now // 1000 + 2 or
                    ended is not None and (ended > now // 1000 + 2 or started is not None and ended < started)):
                    continue
                if row["started_at"] is not None and row["started_at"] != started:
                    continue
                phase = {"inProgress": "running", "pending": "assigned", "completed": "completed",
                         "failed": "failed", "cancelled": "stopped", "interrupted": "stopped"}.get(turn["status"], "unknown")
                if phase == "running" and (started is None or ended is not None):
                    phase = "unknown"
                collision = db.execute("SELECT key FROM bindings WHERE verified=1 AND child=? AND turn=? AND key!=?",
                                       (child, turn_id, row["key"])).fetchone()
                if collision:
                    phase, verified, item, child, turn_id = "unknown", 0, row["item"], row["child"], row["turn"]
                else:
                    verified = 1
                    if phase != "unknown":
                        observed = (stamps[child] if stamps is not None else at) // 1000
                        if row["observed_at"] is not None and observed < row["observed_at"]:
                            continue
            else:
                phase = missing_phase
                if phase == "assigned":
                    observed = (stamps[row["parent"]] if stamps is not None else at) // 1000
            proof = (row["proof"] or "started") if verified and exact else row["proof"]
            db.execute("UPDATE bindings SET item=?,child=?,turn=?,verified=?,proof=?,sampled=?,observed_at=?,"
                       "started_at=?,ended_at=?,phase=? WHERE key=?",
                       (item, child, turn_id, verified, proof, at, observed, started, ended, phase, row["key"]))
            accepted += 1
            if phase != row["phase"] or verified != row["verified"]:
                _change(db, db.execute("SELECT * FROM bindings WHERE key=?", (row["key"],)).fetchone(), at)
                transitions += 1
            if phase in TERMINAL:
                remaining -= 1
    return {"accepted": accepted, "transitions": transitions, "done": bool(applicable) and remaining == 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("operation", choices=("enroll", "targets", "sample", "parents", "history"))
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--input", type=Path, help="JSON dispatch plan or sanitized host sample; defaults to stdin")
    args = parser.parse_args(argv)
    directory = args.store.resolve()
    if args.operation in ("enroll", "sample", "parents"):
        raw = args.input.read_bytes() if args.input else sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("观察超过本机批处理范围")
        payload = json.loads(raw.decode("utf-8-sig"))
        if args.operation == "parents":
            from .desktop_receipts import scoped_parents
            current = targets(directory, args.project, args.spec)
            result = (scoped_parents(current["bindings"], payload.get("parents"))
                      if current["version"] == payload.get("version") else {})
        else:
            fn = enroll if args.operation == "enroll" else sample
            result = fn(directory, args.project, args.spec, payload)
        if (args.operation == "sample" and isinstance(payload, dict) and payload.get("with_targets") is True
                and not result.get("done")):
            result["next"] = targets(directory, args.project, args.spec)
    elif args.operation == "targets":
        result = targets(directory, args.project, args.spec)
    else:
        version, _ = _scope(directory, args.project, args.spec)
        result = []
        if (directory / DATABASE).is_file():
            with closing(_db(directory / DATABASE)) as db:
                result = [dict(row) for row in db.execute(
                    "SELECT c.*,b.task,b.path,b.acs,b.version FROM changes c JOIN bindings b ON b.key=c.binding "
                    "WHERE b.project=? AND b.spec=? AND b.version=? ORDER BY c.seq", (args.project, args.spec, version))]
    print(_json(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as exc:
        sys.exit(str(exc))
