"""Read the current scoped activity and exact delivery state for the desktop map."""

from collections import OrderedDict, defaultdict
from contextlib import ExitStack
from datetime import datetime
import hashlib
from pathlib import Path
import re
import sqlite3
from threading import RLock
import time
from types import SimpleNamespace

from standalone_workbench import bindings, flow, observations
from standalone_workbench.store import Rejected, Store, canonical, ensure, key
from standalone_workbench.trace import _Trace, _test_state
from standalone_workbench.workflow import View


_FRESH_SECONDS = 45
_VERIFY_SECONDS = 30
_CACHE = OrderedDict()
_LOCK = RLock()
_TRUSTED = {"trusted_supervised", "trusted_unsupervised"}
_ACTION = {"implementation": "实现中", "verification": "验证中", "design": "设计中", "requirements": "需求整理中"}
_STATE = {
    "passed": ("gold", "已独立验收"),
    "assertion_failed": ("red", "独立验收失败"),
    "failed": ("red", "独立验收失败"),
    "environment_blocked": ("red", "验收环境阻塞"),
    "blocked": ("red", "执行受阻"),
    "not_ready": ("dim", "前置条件待满足"),
    "not_run": ("dim", "待独立验收"),
    "pending": ("dim", "执行结果待确认"),
    "stale": ("dim", "当前版本证据待确认"),
    "unreadable": ("dim", "当前结果待确认"),
}
_DIM_REASON = {"not_ready": "尚无可执行的当前验收链", "not_run": "尚无当前独立验收结果",
               "pending": "已登记请求的真实结果尚未确认", "stale": "已有证据与当前候选或用例不符"}
_TERMINAL = {"completed", "failed", "stopped"}


def _stamp(row):
    parsed = datetime.fromisoformat(row["recorded_at"])
    return int(parsed.timestamp())


def _file_signature(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class _SampleReads:
    """Share one exact sample manifest among all consumers of the same snapshot."""

    def __init__(self, source, error):
        self.source = source
        self.error = error
        self.snapshots = {}
        self.paths = set()

    def sample_snapshot(self, _store, _project, _view, clip):
        if self.error:
            raise self.error
        if self.source is None:
            raise Rejected("sample_source_unavailable", "no current sample source")
        view, definition, cut = self.source
        identity = canonical(clip)
        if identity not in self.snapshots:
            snapshot = bindings._snapshot(view, definition, cut, clip)
            self.snapshots[identity] = snapshot
            for item in snapshot["samples"]:
                git = item["manifest"]["git_identity"]
                self.paths.update(Path(git[field]) for field in ("repo", "git"))
        return self.snapshots[identity]


class _ScopeTrace(_Trace):
    def __init__(self, store, project, spec, ac, cut, reader, views, pending):
        self.shared_views = views
        self.shared_pending = pending
        super().__init__(store, project, spec, ac, cut, False, reader, observations)

    def _view(self, project, spec):
        identity = (project, spec)
        if identity not in self.shared_views:
            self.shared_views[identity] = super()._view(project, spec)
        return self.shared_views[identity]

    def _pending(self, project, spec):
        identity = (project, spec)
        if identity not in self.shared_pending:
            self.shared_pending[identity] = super()._pending(project, spec)
        return self.shared_pending[identity]


def _host_runs(view):
    requirements = view.requirements
    rows = view.select("host_capture")
    enrolled = {row["id"]: row["data"] for row in rows if row["data"].get("op") == "bind"
                and row["data"].get("trust") in _TRUSTED
                and row["data"].get("requirements_event") == requirements["id"]}
    if not enrolled:
        return (), False, None
    intents = {row["id"]: row["data"] for row in rows if row["data"].get("op") == "intent"
               and row["data"].get("binding") in enrolled
               and row["data"].get("requirements_version") == requirements["version"]}
    observed, attempts, activities = {}, {}, {}
    for row in rows:
        data = row["data"]
        binding = data.get("binding")
        if data.get("op") != "observe" or binding not in enrolled or data.get("trust") not in _TRUSTED:
            continue
        thread = data["thread_id"]
        for turn_id in data["coverage"]["requested_turn_ids"]:
            attempts[(binding, thread, turn_id)] = row["id"]
        for turn in data["turns"]:
            identity = (binding, thread, turn["turn_id"])
            observed[identity] = (row["id"], _stamp(row), turn)
            for item in turn["activities"]:
                activities[(*identity, item["item_id"])] = item

    plan_links = [row["data"] for row in rows if row["data"].get("op") == "link"
                  and row["data"].get("trust") in _TRUSTED and row["data"].get("intent_event") in intents]
    plans = flow.plans_from_events(view.project_events) if any("task_plan_event" in row for row in plan_links) else {}
    runs = []
    for data in plan_links:
        intent = intents[data["intent_event"]]
        binding = data["binding"]
        if binding != intent["binding"] or ("task_plan_event" in data and data["task_plan_event"] not in plans):
            continue
        dispatch = data["dispatch"]
        activity = activities.get((binding, dispatch["parent_thread_id"], dispatch["parent_turn_id"], dispatch["item_id"]))
        if not activity or activity["kind"] not in {"started", "interacted"} or activity["child_thread_id"] != data["child_thread_id"]:
            continue
        if (activity["kind"] == "interacted") != ("handoff" in data.get("provenance", {})):
            continue
        host = enrolled[binding]["root"]["host_id"]
        identity = (binding, data["child_thread_id"], data["child_turn_id"])
        read = observed.get(identity)
        phase, at, start, end = "unknown", None, None, None
        if read:
            last_event, at, turn = read
            phase = {"inProgress": "running", "completed": "completed", "failed": "failed",
                     "cancelled": "stopped", "interrupted": "stopped", "pending": "assigned"}.get(turn["status"], "unknown")
            start, end = turn["started_at"], turn["completed_at"]
            if phase in {"running", "assigned"} and attempts.get(identity) != last_event:
                phase = "unknown"
        path = activity["agent_path"]
        task = data.get("task_id", f"intent-{data['intent_event']}")
        action = _ACTION.get(data["stage"], "执行中")
        target = {"host": host, "parent": dispatch["parent_thread_id"], "parent_turn": dispatch["parent_turn_id"],
                  "path": path, "item": dispatch["item_id"], "child": identity[1], "turn": identity[2],
                  "task": task, "role": data["role"], "action": action, "acs": list(data["ac_ids"])}
        runs.append({"id": _instance_id(host, identity[1], identity[2]), "name": path.rsplit("/", 1)[-1] or path,
                     "role": data["role"], "task": task, "action": action, "acs": tuple(data["ac_ids"]),
                     "phase": phase, "observed_at": at, "started_at": start, "ended_at": end, "target": target})
    roots = {(binding, root["root"]["thread_id"], turn) for binding, root in enrolled.items() for turn in root["root"]["turn_ids"]}
    last_root = max((row[1] for identity, row in observed.items() if identity in roots
                     and row[0] == attempts.get(identity) and row[2]["status"] != "unknown"), default=None)
    return tuple(runs), True, last_root


def desktop_links(directory, project, spec, version):
    """Return trusted native capture targets for the current local requirement."""
    with Store(directory) as store, store.transaction():
        requirements = store.db.execute(
            "SELECT id, version FROM events WHERE project=? AND spec=? AND kind='requirements' ORDER BY id DESC LIMIT 1",
            (project, spec),
        ).fetchone()
        if requirements is None or requirements["version"] != version:
            return []
        if store.db.execute(
            "SELECT 1 FROM events WHERE project=? AND spec=? AND id>? AND kind='host_capture' "
            "AND json_extract(data, '$.op')='link' AND json_extract(data, '$.trust') IN (?, ?) LIMIT 1",
            (project, spec, requirements["id"], *sorted(_TRUSTED)),
        ).fetchone() is None:
            return []
        events = store.events_at(project, None, store.journal_cut())
        view = View([row for row in events if row["spec"] == spec], events, spec)
        runs, _, _ = _host_runs(view)
        return [dict(run["target"], phase=run["phase"]) for run in runs if run["target"]["host"] == "local"]


def _instance_id(host, thread, turn):
    return hashlib.sha256(canonical([host, thread, turn]).encode()).hexdigest()


def _unresolved_results(view):
    failures = {}
    for test in view.select("test", mode="real"):
        data = test["data"]
        ac = data.get("ac")
        result = _test_state(test)
        if ac not in view.acs or result not in {"assertion_failed", "environment_blocked"}:
            continue
        candidate = view.index.get(data.get("candidate"))
        case = view.index.get(data.get("case"))
        if not (candidate and case and data.get("candidate_version") == candidate["version"]
                and data.get("case_version") == case["version"]):
            continue
        design_id = candidate["data"].get("design")
        design = view.index.get(design_id)
        if (candidate["data"].get("ac") == case["data"].get("ac") == ac and design
                and case["data"].get("design") == design_id
                and design["data"].get("requirements") == view.requirements["id"]):
            failures[ac] = (test["id"], result)
    return failures


def _authority(directory, project_id, spec):
    database = directory / "workbench.sqlite3"
    cache_key = (directory, project_id, spec)
    with _LOCK, Store(directory) as store, store.transaction(), ExitStack() as leases:
        project = store.project(project_id)
        cut = store.journal_cut()
        local = (cut, _file_signature(database), _file_signature(database.with_name(database.name + "-wal")))
        previous = _CACHE.get(cache_key)
        view = None
        if previous and previous["local"] == local:
            needs_samples = previous["needs_samples"]
        else:
            events = store.events_at(project_id, None, cut)
            view = View([row for row in events if row["spec"] == spec], events, spec)
            ensure(view.requirements is not None, "此 Spec 没有已登记的需求。", "reference")
            needs_samples = any(row["data"].get("sample_consumers") for row in view.select(
                "root_candidate", requirements=view.requirements["id"]))
        source = error = external = None
        if needs_samples:
            try:
                source = leases.enter_context(bindings._sample_source(store, project, view or SimpleNamespace(spec=spec)))
                _sample, definition, sample_cut = source
                path = Path(definition["store"])
                external = (path, sample_cut, _file_signature(path), _file_signature(path.with_name(path.name + "-wal")))
            except (Rejected, OSError, sqlite3.Error) as exc:
                error = exc
                external = ("unavailable", getattr(exc, "code", type(exc).__name__))
        if (previous and previous["local"] == local and previous["external"] == external
                and time.monotonic() - previous["verified"] < _VERIFY_SECONDS
                and all(_file_signature(path) == signature for path, signature in previous["files"].items())):
            _CACHE.move_to_end(cache_key)
            return previous["projection"]
        if view is None:
            events = store.events_at(project_id, None, cut)
            view = View([row for row in events if row["spec"] == spec], events, spec)
        reader = _SampleReads(source, error)
        states, views, pending = {}, {(project_id, spec): view}, {}
        prior_failures = _unresolved_results(view)
        for ac in view.acs:
            trace = _ScopeTrace(store, project, spec, ac, cut, reader, views, pending)
            staleness = trace.samples()
            state = trace.state(staleness)
            test = trace.test or trace.source_test
            failure = prior_failures.get(ac)
            unresolved = failure[1] if failure and (state != "passed" or not test or test["id"] <= failure[0]) else None
            states[ac] = (state, _stamp(test) if test else None, unresolved)
        runs, enrolled, last_root = _host_runs(view)
        requirements = view.requirements
        projection = (requirements["id"], requirements["version"], cut, states, runs, enrolled, last_root)
        _CACHE[cache_key] = {"local": local, "external": external, "verified": time.monotonic(),
                             "files": {path: _file_signature(path) for path in reader.paths},
                             "needs_samples": needs_samples, "projection": projection}
        _CACHE.move_to_end(cache_key)
        while len(_CACHE) > 16:
            _CACHE.popitem(last=False)
        return projection


def _sidecar(directory, project, spec, version):
    # The integrated preview loads this file beside an independently pinned installation.
    if __package__:
        from .desktop_activity import read_runs
    else:
        from desktop_activity import read_runs
    return read_runs(directory, project, spec, version)


def _fresh(run, now):
    observed = run.get("observed_at")
    return type(observed) is int and observed <= now < observed + _FRESH_SECONDS


def _when(run):
    return (run.get("ended_at") or run.get("started_at") or run.get("observed_at") or 0,
            run.get("observed_at") or 0)


def _merge_runs(host_runs, desktop_runs, now):
    runs = {}
    for run in (*host_runs, *desktop_runs):
        if (not isinstance(run, dict) or not all(isinstance(run.get(field), str) and run[field]
                    for field in ("id", "name", "role", "task", "action"))
                or not isinstance(run.get("acs"), (list, tuple)) or not all(isinstance(item, str) for item in run["acs"])
                or run.get("phase") not in _TERMINAL | {"running", "unknown", "assigned"}
                or not all(run.get(field) is None or type(run[field]) is int and 0 <= run[field] <= now
                           for field in ("observed_at", "started_at", "ended_at"))):
            continue
        earlier = runs.get(run["id"])
        if earlier is None:
            runs[run["id"]] = run
        elif earlier["phase"] in _TERMINAL and run["phase"] not in _TERMINAL:
            continue
        elif earlier["phase"] not in _TERMINAL and run["phase"] in _TERMINAL:
            runs[run["id"]] = run
        elif (run.get("observed_at") or 0) >= (earlier.get("observed_at") or 0):
            runs[run["id"]] = run
    return runs.values()


def _rows(states, runs, now):
    by_ac = defaultdict(list)
    for run in runs:
        for ac in set(run["acs"]) & states.keys():
            by_ac[ac].append(run)
    result = []
    for ac, (state, tested, *unresolved) in states.items():
        assigned = by_ac[ac]
        active = [run for run in assigned if run["phase"] == "running" and _fresh(run, now)]
        unavailable = any(run["phase"] in {"assigned", "running", "unknown"} and (
            run["phase"] == "unknown" or not _fresh(run, now)) for run in assigned)
        light, label = _STATE.get(state, ("dim", "当前结果待确认"))
        failure = any(run["phase"] == "failed" and (state != "passed" or tested is None or tested <= _when(run)[0])
                      for run in assigned)
        latest = max(assigned, key=_when, default=None)
        stopped = latest is not None and latest["phase"] == "stopped"
        if failure:
            light, label = "red", "任务执行失败"
        elif unresolved and unresolved[0] is not None and light != "red":
            light, label = "red", _STATE[unresolved[0]][1] + "，待复验"
        elif light == "dim" and active:
            light, label = "silver", "正在执行"
        elif light == "dim" and unavailable:
            label = "活动待确认"
        elif light == "dim" and stopped:
            label = "任务已停止，待核对"
        reason = _DIM_REASON.get(state, "") if light == "dim" else ""
        if unavailable:
            reason = "名单中是已确认的执行者，另有任务的活动待确认" if active else "尚未取得有效的执行观察"
        elif stopped and light == "dim":
            reason = "已确认执行停止，尚无同版独立验收通过"
        result.append({"id": ac, "light": light, "label": label,
                       "agents": [{field: run[field] for field in ("id", "name", "role", "task", "action")}
                                  for run in sorted(active, key=lambda run: run["id"])],
                       "reason": reason})
    return result


def read_activity(directory, project, spec, since=None):
    """Return the latest scoped projection, omitting rows for an unchanged cursor."""
    key(project, "project")
    key(spec, "spec")
    ensure(since is None or isinstance(since, str) and re.fullmatch(r"[0-9a-f]{64}", since), "invalid activity cursor")
    directory = Path(directory).resolve()
    event, version, cut, states, host_runs, enrolled, last_root = _authority(directory, project, spec)
    try:
        desktop_runs = _sidecar(directory, project, spec, version)
        sidecar_unavailable = False
    except ModuleNotFoundError as error:
        if error.name not in {"desktop_activity", "standalone_workbench.desktop_activity"}:
            raise
        desktop_runs, sidecar_unavailable = (), False
    except (OSError, ValueError):
        desktop_runs, sidecar_unavailable = (), True
    now = int(time.time())
    applicable = [run for run in _merge_runs(host_runs, desktop_runs, now) if any(ac in states for ac in run["acs"])]
    latest = [run["observed_at"] for run in applicable if type(run.get("observed_at")) is int]
    if type(last_root) is int and last_root <= now:
        latest.append(last_root)
    observed = max(latest, default=None)
    unreadable_root = enrolled and not applicable and (observed is None or now >= observed + _FRESH_SECONDS)
    unavailable = sidecar_unavailable or unreadable_root or any(run["phase"] in {"assigned", "running", "unknown"} and (
        run["phase"] == "unknown" or not _fresh(run, now)) for run in applicable)
    agent_fresh_until = {run["id"]: run["observed_at"] + _FRESH_SECONDS for run in applicable
                         if run["phase"] == "running" and _fresh(run, now)}
    fresh_times = [run["observed_at"] for run in applicable if run["phase"] in {"assigned", "running"} and _fresh(run, now)]
    if fresh_times:
        last_for_deadline = min(fresh_times)
    else:
        last_for_deadline = observed if unavailable or enrolled and not applicable else None
    source = {"state": "unavailable" if unavailable else "healthy" if enrolled or applicable else "unbound",
              "observed_at": observed,
              "fresh_until": last_for_deadline + _FRESH_SECONDS if last_for_deadline is not None else None,
              "agent_fresh_until": agent_fresh_until}
    scope = {"project": project, "spec": spec, "version": version, "event": event, "cut": cut}
    acs = _rows(states, applicable, now)
    # Heartbeats can extend freshness without moving the current UI or transferring all rows.
    cursor = hashlib.sha256(canonical([project, spec, version, event, source["state"], acs]).encode()).hexdigest()
    return {"scope": scope, "cursor": cursor, "changed": since != cursor, "source": source,
            **({"acs": acs} if since != cursor else {})}
