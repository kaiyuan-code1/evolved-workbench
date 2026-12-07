"""Shared business dispatcher for CLI and MCP."""

from importlib import import_module
import json
from pathlib import Path
import sqlite3

from . import flow, gitops, review_quality, runner, trace, workflow
from .store import LIMIT, Rejected, Store, canonical, choices, digest, ensure, key, now, raster_extension, shape, text
from .wire import MAX_REQUEST_BYTES


READS = {
    "projects": ((), ()),
    "status": (("project",), ("spec",)),
    "artifact": (("project", "sha256"), ()),
    "request": (("project", "original"), ()),
    "resume": (("project", "spec", "handoff"), ()),
    "impact": (("project", "spec", "origin", "base", "head"), ()),
    "trace": (("project", "spec", "ac"), ("stage", "role", "actor", "task", "at", "limit", "after", "versions_after")),
    "sample_status": (("project", "spec", "root_candidate"), ()),
    "sample_artifact": (("project", "spec", "root_evidence", "sample", "sha256"), ()),
}
WRITES = {
    "register": ("project", "request_id", "data"),
    "record": ("project", "spec", "request_id", "kind", "data"),
    "check": ("project", "spec", "request_id", "data"),
    "reconcile": ("project", "request_id", "data"),
}


def success(data):
    return {"ok": True, "data": data}


def problem(code, message, data=None):
    result = {"ok": False, "code": code, "message": message}
    if data is not None:
        result["data"] = data
    return result


def rejection(error):
    if isinstance(error, Rejected):
        return problem(error.code, str(error), error.data)
    return problem("invalid", str(error))


def pending_result(row):
    return problem("unknown", "request intent exists without a final result; check the original before retrying",
                   {"request_id": row["request_id"]})


def original_result(row):
    return json.loads(row["result"]) if row["result"] is not None else pending_result(row)


def request_value(row):
    return {"request_id": row["request_id"], "state": "complete" if row["result"] is not None else "unknown",
            "request": json.loads(row["payload"]), "claimed": row["context"] is not None,
            "launched": bool(row["launched"]), "recorded_at": row["recorded_at"],
            "completed_at": row["completed_at"], "result": json.loads(row["result"]) if row["result"] else None}


def view(store, project, spec):
    events = store.events(project)
    return workflow.View([row for row in events if row["spec"] == spec], events, spec)


def pending_requests(store, project, spec=None):
    query = store.db.execute("SELECT * FROM requests WHERE project=? AND result IS NULL ORDER BY recorded_at",
                             (project,))
    values = [request_value(row) for row in query]
    return [item for item in values if spec is None or item["request"].get("spec") == spec]


def status(store, project, spec=None):
    all_events = store.events(project["id"])
    events = all_events if spec is None else [row for row in all_events if row["spec"] == spec]
    pending = pending_requests(store, project["id"], spec)
    grouped = {}
    for row in events:
        grouped.setdefault(row["spec"], []).append(row)
    current = []
    for spec_id, records in grouped.items():
        checks = [item["request"]["data"] for item in pending
                  if item["request"]["action"] == "check" and item["request"]["spec"] == spec_id]
        current_view = workflow.View(records, all_events)
        snapshot = current_view.current(checks)
        if snapshot is not None:
            snapshot["requirements_review"] = review_quality.coverage(store, current_view)
            current.append(snapshot)
    return {"project": project, "events": events, "current": current, "pending": pending}


def _extension(name):
    """Load the installed capture integration without hiding import failures."""
    module = f"{__package__}.{name}"
    try:
        return import_module(module)
    except ModuleNotFoundError as error:
        if error.name != module:
            raise
        return None


def _read(store, payload):
    action = payload["action"]
    if action == "projects":
        return success(store.projects())
    scope = payload["project"]
    if action == "request":
        original = store.request(scope, key(payload["original"], "original request"))
        ensure(original is not None, "original request not found for this project", "reference")
        return success(request_value(original))
    project = store.project(scope)
    if action == "status":
        return success(status(store, project, payload.get("spec")))
    if action == "artifact":
        return success(store.artifact(scope, payload["sha256"]))
    if action == "impact":
        return success(flow.impact(store, project, view(store, scope, payload["spec"]),
                                   payload["origin"], payload["base"], payload["head"]))
    if action == "trace":
        return success(trace.read(store, project, payload, _extension("bindings"), _extension("observations")))
    selected = view(store, scope, payload["spec"])
    if action in {"sample_status", "sample_artifact"}:
        bindings = _extension("bindings")
        ensure(bindings is not None, "trusted sample bindings are unavailable", "source_unavailable")
        if action == "sample_status":
            return success(bindings.sample_status(store, project, selected, payload["root_candidate"]))
        return success(bindings.sample_artifact(store, project, selected, payload["root_evidence"],
                                               payload["sample"], payload["sha256"]))
    observations = _extension("observations")
    if observations is not None:
        return success(observations.resume(store, project, selected, payload["handoff"]))
    return success(workflow.resume(project, selected, payload["handoff"]))


def _request_spec(store, project, payload):
    if payload["action"] == "reconcile":
        original = payload["data"].get("original")
        if isinstance(original, str) and (target := store.request(project, original)) is not None:
            return json.loads(target["payload"]).get("spec")
    return payload.get("spec")


def _journal_fields(values):
    names = ("actor", "owner", "ac", "candidate", "case", "task", "plan", "mode", "checkpoint", "original", "subject")
    return {name: values[name] for name in names if type(values.get(name)) in (str, int)}


def _guarded(payload):
    return (payload["action"] == "check"
            or payload.get("kind") == "task_done"
            or payload.get("kind") == "delivery" and payload["data"].get("mode") == "isolated")


def _guard(store, project, selected, payload, current, ctx=None):
    observations = _extension("observations")
    if observations is not None and _guarded(payload):
        scope = observations.effect_scope(store, project, selected, payload, ctx)
        store.put_request_scope(project["id"], current["request_id"], selected.spec, scope)
        observations.guard(store, project, selected, payload, current, ctx)
        return scope
    return None


def _reserve(store, payload):
    project, rid = payload["project"], payload["request_id"]
    raw = canonical(payload)
    fingerprint = digest(raw.encode("utf-8"))
    with store.transaction(write=True):
        previous = store.request(project, rid)
        if previous is not None:
            ensure(previous["fingerprint"] == fingerprint, "request ID reused with different input", "conflict")
            return previous, False
        timestamp = now()
        store.db.execute("INSERT INTO requests(project,request_id,fingerprint,payload,recorded_at) VALUES (?,?,?,?,?)",
                         (project, rid, fingerprint, raw, timestamp))
        spec = _request_spec(store, project, payload)
        intent = {"action": payload["action"], "project": project,
                  "data": _journal_fields(payload["data"])}
        if spec is not None:
            intent["spec"] = spec
        if "kind" in payload:
            intent["kind"] = payload["kind"]
        current = store.request(project, rid)
        refused = None
        if _guarded(payload) and _extension("observations") is not None:
            try:
                owner, selected = store.project(project), view(store, project, spec)
                _guard(store, owner, selected, payload, current)
            except (ValueError, OSError, UnicodeError) as error:
                refused = rejection(error)
            except (KeyError, TypeError):
                refused = problem("invalid", "guarded request fields are missing or invalid")
            derived = store.request_scope(project, rid)
            if derived is not None:
                intent["effect_scope"] = derived
        store.journal(project, spec, rid, "reserve", intent, recorded_at=timestamp)
        if refused is not None:
            _complete(store, current, refused)
            return store.request(project, rid), False
        return current, True


def _complete(store, row, result):
    current = store.request(row["project"], row["request_id"])
    if current["result"] is not None:
        return original_result(current)
    timestamp = now()
    store.db.execute("UPDATE requests SET result=?,completed_at=? WHERE project=? AND request_id=?",
                     (canonical(result), timestamp, row["project"], row["request_id"]))
    details = {"ok": result["ok"], "code": result.get("code")}
    body = result.get("data")
    if isinstance(body, dict) and type(body.get("id")) is int and "version" in body:
        details["event"] = {"id": body["id"], "version": body["version"]}
    spec = _request_spec(store, row["project"], json.loads(row["payload"]))
    store.journal(row["project"], spec, row["request_id"], "finish", details, recorded_at=timestamp)
    return result


def _register(store, scope, data):
    shape(data, ("name", "repo"))
    name = text(data["name"], "project name")
    location = text(data["repo"], "repository")
    ensure(Path(location).is_absolute(), "repository must be an absolute Git root", "scope")
    found = gitops.snapshot(location)
    repo, common = Path(found["repo"]), Path(found["git"])
    for other in store.projects():
        other_repo = Path(other["repo"])
        ensure(other["id"] != scope and common != Path(other["git"]) and not
               (repo.is_relative_to(other_repo) or other_repo.is_relative_to(repo)),
               "project ID, Git storage or repository roots overlap", "scope")
    store.db.execute("INSERT INTO projects(id,name,repo,git) VALUES (?,?,?,?)",
                     (scope, name, str(repo), str(common)))
    return store.project(scope)


def _job(store, row):
    token = digest(canonical([row["project"], row["request_id"]]).encode("utf-8"))
    return store.directory / "runs" / token


def _finish_check(store, row, observed_by=None):
    """Run within the commit transaction. May be resumed from a complete producer."""
    fresh = store.request(row["project"], row["request_id"])
    if fresh["result"] is not None:
        return original_result(fresh)
    ensure(fresh["context"] is not None, "request has no frozen execution context", "unknown")
    ctx = json.loads(fresh["context"])
    job = _job(store, fresh)
    try:
        producer = (job / "producer.json").read_bytes()
        evidence, stdout, stderr = runner.load(job, ctx, fresh["fingerprint"])
        ensure(producer == (job / "producer.json").read_bytes(), "producer changed during read", "unknown")
    except (ValueError, OSError) as error:
        raise Rejected("unknown", f"complete matching producer evidence unavailable: {error}") from error
    ensure(fresh["launched"] or evidence["phase"] == "setup" and not evidence["passed"],
           "producer evidence has no matching launch", "unknown")
    scope = fresh["project"]

    def artifact(name, raw):
        return {"project": scope, "path": f"runs/{job.name}/{name}", "sha256": store.put_blob(scope, raw)}

    data = {name: ctx[name] for name in ("candidate", "case", "ac", "sha", "mode", "actor", "case_id")}
    data.update({name: ctx[name] for name in ("candidate_version", "source_candidate") if name in ctx})
    case = store.event(scope, ctx["spec"], ctx["case"])
    execution = {}
    gaps = {}
    known_prelaunch_failure = (evidence["pid"] is None and not evidence["passed"]
                               and not evidence["assertion_executed"])
    for filename, field in (("profile.json", "profile_sha256"), ("bootstrap.py", "wrapper_sha256"),
                            ("runtime.json", "runtime_sha256")):
        if evidence[field] is not None:
            raw = None
            try:
                with (job / filename).open("rb") as source:
                    raw = source.read(LIMIT + 1)
                ensure(len(raw) <= LIMIT and digest(raw) == evidence[field],
                       f"{filename} differs from the prepared version", "unknown")
            except (OSError, Rejected) as error:
                if not known_prelaunch_failure:
                    raise
                gaps[filename] = {"expected_sha256": evidence[field], "reason": str(error)}
                if raw is not None and len(raw) <= LIMIT:
                    gaps[filename]["observed"] = artifact(filename + ".observed", raw)
            else:
                execution[filename] = artifact(filename, raw)
    data.update({"case_version": case["version"], "passed": evidence["passed"],
                 "return_to": evidence["return_to"], "reason": evidence["reason"],
                 "environment": evidence["environment"], "phase": evidence["phase"],
                 "assertion_executed": evidence["assertion_executed"], "execution": execution,
                 "execution_gaps": gaps,
                 "receipt": artifact("producer.json", producer),
                 "stdout": artifact("stdout.bin", stdout), "stderr": artifact("stderr.bin", stderr)})
    if ctx["mode"] == "real":
        image = runner.observed_screenshot(evidence, stdout, ctx["case_id"])
        extension = raster_extension(image) if image else None
        if extension:
            data["screenshot"] = artifact(f"screenshot.{extension}", image)
    if observed_by is not None:
        data["reconciled_by"] = observed_by
    observations = _extension("observations")
    if observations is not None and fresh["launched"]:
        payload = json.loads(fresh["payload"])
        project = store.project(scope)
        selected = view(store, scope, ctx["spec"])
        try:
            actual = workflow.check_context(store, project, ctx["spec"], selected, payload["data"])
            ensure(actual == ctx, "the executed check no longer matches the current versions", "stale")
            observations.guard(store, project, selected, payload, fresh, ctx)
        except (ValueError, OSError, UnicodeError) as error:
            data.update({"adopted": False, "adoption_gap": rejection(error)})
    event = store.append(scope, ctx["spec"], "test", fresh["request_id"], data)
    if data.get("adopted") is False:
        result = problem("stale", "the recorded execution cannot be adopted for the current version", event)
    else:
        result = success(event) if evidence["passed"] else problem("test_failed", evidence["reason"], event)
    return _complete(store, fresh, result)


def _reconcile(store, row, data):
    shape(data, ("original", "actor", "mode"))
    scope = row["project"]
    rid = key(data["original"], "original request")
    actor = text(data["actor"], "reconciliation actor")
    mode = choices(data["mode"], ("receipt", "unstarted"), "reconciliation mode")
    ensure(rid != row["request_id"], "reconciliation needs a distinct original request")
    original = store.request(scope, rid)
    ensure(original is not None, "original request not found for this project", "reference")
    if original["result"] is not None:
        return {"original": rid, "result": original_result(original)}
    if mode == "receipt":
        ensure(json.loads(original["payload"])["action"] == "check", "original is not a test request", "unknown")
        result = _finish_check(store, original, observed_by=actor)
    else:
        ensure(not original["launched"], "launch was authorized; verify the original producer", "unknown")
        result = _complete(store, original, problem("not_executed", "verified no action was launched",
                                                     {"reconciled_by": actor}))
    return {"original": rid, "result": result}


def _finish_record(store, row, payload):
    with store.transaction(write=True):
        current = store.request(row["project"], row["request_id"])
        if current["result"] is not None:
            return original_result(current)
        action, scope = payload["action"], row["project"]
        data = json.loads(current["payload"])["data"]
        if action == "register":
            recorded = _register(store, scope, data)
        elif action == "reconcile":
            recorded = _reconcile(store, current, data)
        else:
            project = store.project(scope)
            spec, kind = payload["spec"], payload["kind"]
            ensure(kind in workflow.RECORDS, f"unknown record kind {kind}", "invalid")
            selected = view(store, scope, spec)
            _guard(store, project, selected, payload, current)
            normalized = workflow.RECORDS[kind](store, project, selected, data)
            recorded = store.append(scope, spec, kind, row["request_id"], normalized)
        return _complete(store, current, success(recorded))


def _check(store, row, payload):
    scope, rid, spec = row["project"], row["request_id"], payload["spec"]
    with store.transaction(write=True):
        original = store.request(scope, rid)
        if original["result"] is not None:
            return original_result(original)
        project = store.project(scope)
        selected = view(store, scope, spec)
        ctx = workflow.check_context(store, project, spec, selected, payload["data"])
        guarded_scope = _guard(store, project, selected, payload, original, ctx)
        other_requests = store.db.execute("SELECT context FROM requests WHERE project=? AND request_id<>?"
                                          " AND result IS NULL AND context IS NOT NULL", (scope, rid))
        for other in other_requests:
            pinned = json.loads(other["context"])
            ensure((pinned["candidate"], pinned["case"]) != (ctx["candidate"], ctx["case"]),
                   "this candidate and case already have an unresolved test", "unknown")
        store.db.execute("UPDATE requests SET context=? WHERE project=? AND request_id=?", (canonical(ctx), scope, rid))
        facts = _journal_fields(ctx)
        if guarded_scope is not None:
            facts["effect_scope"] = guarded_scope
        store.journal(scope, spec, rid, "claim", facts)
    job = _job(store, row)
    try:
        prepared = runner.prepare(job, ctx)
    except (ValueError, OSError) as error:
        runner.save_failure(job, ctx, row["fingerprint"], str(error))
    else:
        with store.transaction(write=True):
            original = store.request(scope, rid)
            if original["result"] is not None:
                return original_result(original)
            selected = view(store, scope, spec)
            actual = workflow.check_context(store, project, spec, selected, payload["data"])
            ensure(actual == ctx and not original["launched"], "execution context changed before launch", "stale")
            _guard(store, project, selected, payload, original, ctx)
            store.db.execute("UPDATE requests SET launched=1 WHERE project=? AND request_id=?", (scope, rid))
            store.journal(scope, spec, rid, "launch", _journal_fields(ctx))
        runner.execute(job, ctx, prepared, row["fingerprint"])
    with store.transaction(write=True):
        return _finish_check(store, row)


def dispatch(directory, payload):
    """Consume one already decoded request. Expected failures are structured results."""
    action = None
    try:
        ensure(isinstance(payload, dict), "request object required")
        ensure(len(canonical(payload).encode("utf-8")) <= MAX_REQUEST_BYTES,
               "canonical business request exceeds 2 MiB", "invalid_request")
        action = choices(payload.get("action"), READS.keys() | WRITES.keys(), "action")
        if action in READS:
            required, optional = READS[action]
        else:
            required, optional = WRITES[action], ()
        shape(payload, ("action", *required), optional)
        for field in ("project", "spec", "request_id", "kind"):
            if field in payload:
                key(payload[field], field)
        directory = Path(directory).resolve()
        if action in READS:
            if not (directory / "workbench.sqlite3").is_file():
                return success([]) if action == "projects" else problem("scope", "workbench store is empty")
            with Store(directory) as store, store.transaction():
                return _read(store, payload)
        ensure(isinstance(payload["data"], dict), "request data must be an object")
        with Store(directory, write=True) as store:
            row, fresh = _reserve(store, payload)
            if not fresh:
                return original_result(row)
            try:
                if action == "check":
                    return _check(store, row, payload)
                return _finish_record(store, row, payload)
            except (ValueError, OSError, UnicodeError) as error:
                with store.transaction(write=True):
                    latest = store.request(row["project"], row["request_id"])
                    if latest["result"] is not None:
                        return original_result(latest)
                    if action == "check" and latest["launched"]:
                        return pending_result(latest)
                    return _complete(store, latest, rejection(error))
    except (OSError, sqlite3.Error) as error:
        if action in {"trace", "sample_status", "sample_artifact"}:
            return problem("store_unavailable", "could not read the selected workbench evidence")
        return rejection(error)
    except (ValueError, UnicodeError) as error:
        return rejection(error)
