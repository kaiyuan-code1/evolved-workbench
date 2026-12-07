"""Scoped worktree gates, host observations and isolation receipts."""

import json
from pathlib import Path
import secrets
import time

from . import bindings, flow, gitops, trust
from .store import Rejected, canonical, choices, digest, ensure, event_id, key, shape, sha256, text, unique


def _scope_key(*parts):
    return canonical(parts)


def _watched_paths(store, project, view, ac):
    route = view.route(ac)
    if not route or "config" not in route["data"]:
        return [], []
    definition = flow.config(store, project, route["data"]["config"])
    modules = route["data"]["scope_modules"]
    return sorted({path for name in modules for path in definition["modules"][name]["paths"]}), sorted(flow.resources(definition, modules))


def _path_keys(project, paths):
    return [_scope_key("git", project["git"], path) for path in paths]


def effect_scope(store, project, view, payload, ctx=None):
    data = payload["data"]
    action, kind = payload["action"], payload.get("kind")
    current = set()
    reads, writes, dependencies = set(), set(), set()
    if action == "check":
        ensure("candidate" in data and "case" in data, "check requires exact candidate and case")
        subject = view.get(data["candidate"])
        ensure(subject["kind"] in ("candidate", "candidate_projection"), "candidate cannot be checked", "reference")
        case = view.get(data["case"], "case")
        ac = view.ac(subject["data"]["ac"])
        current.add(ac)
        paths, resources = _watched_paths(store, project, view, ac)
        reads.update(_path_keys(project, paths))
        dependencies.update(_scope_key("shared", project["git"], name) for name in resources)
        entry = (ctx or {}).get("entry") or case["data"]["recipe"]["entry"]
        reads.update(_path_keys(project, [entry]))
        source = subject["data"].get("source_candidate")
        if source:
            physical = view.get(source["event"], "candidate")["data"]["ac"]
            dependencies.add(_scope_key("ac", project["id"], view.spec, physical))
    elif kind == "task_done":
        ensure("plan" in data and "task" in data, "task completion requires its plan and task")
        plan = view.get(data["plan"], "task_plan")
        ac = view.ac(plan["data"]["ac"])
        current.add(ac)
        tasks = {task["id"]: task for task in plan["data"]["tasks"]}
        task = tasks.get(data["task"])
        ensure(task, "unknown task for this plan", "reference")
        writes.update(_path_keys(project, task["paths"]))
        writes.update(_scope_key("shared", project["git"], name) for name in task["shared"])
        for prerequisite in flow.closure(task["requires"], {name: row["requires"] for name, row in tasks.items()}):
            reads.update(_path_keys(project, tasks[prerequisite]["paths"]))
        for before in plan["data"].get("after_plans", []):
            other = store.event(project["id"], before["spec"], before["plan"])
            dependencies.add(_scope_key("ac", project["id"], before["spec"], other["data"]["ac"]))
            reads.update(_path_keys(project, other["data"]["paths"]))
    elif kind == "delivery" and data.get("mode") == "isolated":
        ensure("scope" in data, "isolated delivery requires a fixed scope")
        profile = trust.load(store)
        selected = release_scope(profile, project, view, data["scope"])
        current.update(selected["ac_set"])
        writes.add(_scope_key("effect", profile["installation"], selected["executor"], selected["approved_target"]))
        for ac in current:
            paths, resources = _watched_paths(store, project, view, ac)
            reads.update(_path_keys(project, paths))
            dependencies.update(_scope_key("shared", project["git"], name) for name in resources)
    else:
        return None
    stable = sorted(_scope_key("ac", project["id"], view.spec, ac) for ac in current)
    budget_key = digest(canonical([action, kind, stable, sorted(writes)]).encode("utf-8"))
    return {"stable_keys": stable, "reads": sorted(reads), "writes": sorted(writes),
            "dependency_keys": sorted(dependencies), "budget_key": budget_key}


def _paths_overlap(first, second):
    for a in first:
        for b in second:
            if a == b:
                return True
            left, right = json.loads(a), json.loads(b)
            if (left[:2] == right[:2] and left[0] == "git"
                    and (left[2].startswith(right[2] + "/") or right[2].startswith(left[2] + "/"))):
                return True
    return False


def scope_conflicts(a, b):
    left, right = set(a["stable_keys"]), set(b["stable_keys"])
    return bool(left & right or left & set(b["dependency_keys"]) or right & set(a["dependency_keys"])
                or _paths_overlap(a["writes"], b["reads"] + b["writes"] + b["dependency_keys"])
                or _paths_overlap(b["writes"], a["reads"] + a["dependency_keys"]))


_conflicts = scope_conflicts


def _pending(store, project, view, scope, exclude=None):
    pending = []
    for row in store.db.execute("SELECT * FROM requests WHERE result IS NULL ORDER BY recorded_at,request_id"):
        rid = row["request_id"]
        if row["project"] == project["id"] and rid == exclude:
            continue
        request = json.loads(row["payload"])
        if not (request["action"] == "check" or request.get("kind") == "task_done"
                or request.get("kind") == "delivery" and request["data"].get("mode") == "isolated"):
            continue
        other = store.request_scope(row["project"], rid) if hasattr(store, "request_scope") else None
        if other is None and row["project"] == project["id"] and request.get("spec"):
            try:
                other_view = view if request["spec"] == view.spec else bindings.scoped_view(store, project["id"], request["spec"])
                other = effect_scope(store, project, other_view, request, json.loads(row["context"]) if row["context"] else None)
            except (ValueError, KeyError, TypeError):
                pass
        if other is not None and _conflicts(scope, other) or other is None and row["project"] == project["id"]:
            pending.append({"project": row["project"], "spec": request.get("spec"), "request_id": rid,
                            "launched": bool(row["launched"]), "fingerprint": row["fingerprint"],
                            "gap": None if other else "effect_scope_unknown"})
    return pending


def _used_budget(store, project, scope, exclude=None):
    used = 0
    if hasattr(store, "request_scope"):
        for row in store.db.execute("SELECT * FROM requests WHERE project=?", (project["id"],)):
            rid = row["request_id"]
            if rid == exclude:
                continue
            other = store.request_scope(project["id"], rid)
            if other is None or other["budget_key"] != scope["budget_key"]:
                continue
            request = json.loads(row["payload"])
            result = json.loads(row["result"]) if row["result"] else None
            if row["launched"] or request["action"] != "check" and result and result.get("ok"):
                used += 1
    return used


def _next_payload(view, next_):
    kind = next_["kind"]
    if kind == "check":
        shape(next_, ("kind", "actor", "candidate", "case"), ("ac",))
        subject = view.get(next_["candidate"])
        ensure(next_.get("ac", subject["data"].get("ac")) == subject["data"].get("ac"), "checkpoint refers to wrong AC", "reference")
        return {"action": "check", "data": {field: next_[field] for field in ("candidate", "case", "actor")}}
    if kind == "task_done":
        shape(next_, ("kind", "actor", "task", "ac"))
        plan = view.last("task_plan", ac=view.ac(next_["ac"]))
        ensure(plan is not None, "checkpoint needs a current task plan", "not_ready")
        task = next((item for item in plan["data"]["tasks"] if item["id"] == next_["task"]), None)
        ensure(task and task["actor"] == next_["actor"], "checkpoint lacks actual task ownership", "role")
        return {"action": "record", "kind": "task_done", "data": {"plan": plan["id"], "task": next_["task"], "actor": next_["actor"]}}
    shape(next_, ("kind", "actor", "scope"))
    return {"action": "record", "kind": "delivery", "data": {"scope": next_["scope"], "mode": "isolated"}}


def _checkpoint_roots(store, project, view, roots):
    from .workflow import worktree

    ensure(isinstance(roots, list) and 0 < len(roots) <= 8, "checkpoint needs 1 to 8 actual worktrees")
    collected = []
    for info in roots:
        shape(info, ("worktree",), ("plan", "candidate"))
        ensure(("plan" in info) != ("candidate" in info), "worktree needs an exact plan or candidate")
        measured_project, measured_view = project, view
        candidate = view.get(info["candidate"]) if "candidate" in info else None
        if candidate and candidate["kind"] == "root_candidate":
            _, candidate, measured_view, _ = bindings.current_root(store, project, view, info["candidate"])
            measured_project = store.project(candidate["project"])
        location = worktree(measured_project, info["worktree"])
        if "plan" in info:
            current = view.get(info["plan"], "task_plan")
        else:
            if candidate["kind"] == "candidate_projection":
                candidate = view.get(candidate["data"]["source_candidate"]["event"], "candidate")
            ensure(candidate["kind"] == "candidate", "checkpoint root requires a real candidate", "reference")
            current = measured_view.get(candidate["data"]["task_plan"], "task_plan")
            ensure(candidate["data"]["sha"] == location["head"], "worktree differs from the candidate", "stale")
        ensure(current["id"] in flow.active_plans(store, measured_project), "checkpoint plan is no longer current", "stale")
        tasks = [item for item in current["data"]["tasks"] if item["worktree"] == location["repo"]]
        ensure(tasks or "candidate" in info and location["repo"] == measured_project["repo"], "worktree is outside the actual plan", "scope")
        selected = sorted({path for task in tasks for path in task["paths"]}) if tasks else current["data"]["paths"]
        collected.append({**info, "worktree": location["repo"], "paths": selected,
                          "fingerprint": gitops.fingerprint(location["repo"], selected)})
    ensure(len({item["worktree"] for item in collected}) == len(collected), "checkpoint worktrees overlap")
    return collected


def checkpoint(store, project, view, data):
    shape(data, ("requirements", "run", "roots", "next", "budget"), ("pending_originals", "host_binding"))
    ensure(view.requirements and view.passed(view.requirements) and data["requirements"] == view.requirements["id"],
           "checkpoint needs current reviewed requirements", "not_ready")
    key(data["run"], "checkpoint run")
    shape(data["budget"], ("limit",))
    limit = data["budget"]["limit"]
    ensure(type(limit) is int and 1 <= limit <= 10_000, "checkpoint budget is outside its bounds")
    ensure(isinstance(data["next"], dict), "checkpoint needs a precise successor")
    choices(data["next"].get("kind"), ("check", "task_done", "isolated"), "checkpoint successor")
    text(data["next"].get("actor"), "checkpoint actor")
    if "host_binding" in data:
        bind = view.get(data["host_binding"], "host_capture")["data"]
        ensure(bind["op"] == "bind" and bind["run"] == data["run"], "checkpoint has wrong host binding", "reference")
    next_payload = _next_payload(view, data["next"])
    scope = effect_scope(store, project, view, next_payload)
    roots = _checkpoint_roots(store, project, view, data["roots"])
    if next_payload["action"] == "check":
        subject = view.get(next_payload["data"]["candidate"])
        physical = (subject["data"]["source_candidate"]["event"] if subject["kind"] == "candidate_projection" else subject["id"])
        ensure(any(item.get("candidate") in (subject["id"], physical) for item in roots),
               "checkpoint roots do not include the actual check candidate", "scope")
    if next_payload.get("kind") == "task_done":
        plan = view.get(next_payload["data"]["plan"], "task_plan")
        target = next(item["worktree"] for item in plan["data"]["tasks"] if item["id"] == next_payload["data"]["task"])
        ensure(any(item["worktree"] == target for item in roots), "checkpoint lacks the assigned task worktree", "scope")
    for older in view.select("checkpoint"):
        if older["data"]["scope"]["budget_key"] == scope["budget_key"]:
            limit = min(limit, older["data"]["budget"]["limit"])
    unresolved = _pending(store, project, view, scope)
    if "pending_originals" in data:
        unique(data["pending_originals"], "pending hint", empty=True)
    confirmed = next((row for row in reversed(view.events) if row["kind"] not in ("checkpoint", "host_capture")), None)
    return {**data, "roots": roots, "scope": scope,
            "last_completed": bindings.event_ref(confirmed) if confirmed else None, "pending": unresolved,
            "budget": {"limit": limit, "used": _used_budget(store, project, scope)}}


def _evaluate(store, project, view, saved, scope, rid=None):
    differences = []
    successor = None
    required = saved["data"]
    if not view.requirements or required["requirements"] != view.requirements["id"] or not view.passed(view.requirements):
        differences.append("current requirements or approval differs")
    try:
        successor = _next_payload(view, required["next"])
        if successor["action"] == "check":
            from .workflow import check_context

            check_context(store, project, view.spec, view, successor["data"])
        roots = [{k: v for k, v in item.items() if k in ("worktree", "plan", "candidate")} for item in required["roots"]]
        actual = _checkpoint_roots(store, project, view, roots)
        differences.extend(f"worktree fingerprint differs: {new['worktree']}" for old, new in zip(required["roots"], actual, strict=True)
                           if old["fingerprint"] != new["fingerprint"])
    except (ValueError, OSError, KeyError) as error:
        differences.append(str(error))
    budget = required["budget"]["limit"] - _used_budget(store, project, scope, rid)
    unresolved = _pending(store, project, view, scope, rid)
    return {"checkpoint": bindings.event_ref(saved), "eligible": not differences and budget > 0 and not unresolved,
            "differences": differences, "pending": unresolved, "remaining_budget": max(0, budget), "successor": successor}


def _same_successor(expected, actual):
    if expected["action"] != actual["action"] or expected.get("kind") != actual.get("kind"):
        return False
    return all(actual["data"].get(key) == value for key, value in expected["data"].items())


def guard(store, project, view, payload, current, ctx=None):
    scope = effect_scope(store, project, view, payload, ctx)
    if scope is None:
        return None
    rid = current["request_id"]
    unresolved = _pending(store, project, view, scope, rid)
    if unresolved:
        raise Rejected("unknown", "an overlapping original request is unresolved", {"pending": unresolved})
    explicit = payload["data"].get("checkpoint")
    applicable = [row for row in view.select("checkpoint")
                  if row["data"]["scope"]["budget_key"] == scope["budget_key"]]
    if explicit is not None:
        selected = view.get(explicit, "checkpoint")
        ensure(applicable and applicable[-1] == selected, "checkpoint is no longer the scoped successor", "stale")
    if applicable:
        result = _evaluate(store, project, view, applicable[-1], scope, rid)
        if result["differences"] or not _same_successor(result["successor"], payload):
            raise Rejected("stale", "checkpoint successor or actual state differs", result)
        if not result["remaining_budget"]:
            raise Rejected("not_ready", "checkpoint budget exhausted", result)
    return scope


def resume(store, project, view, handoff_id):
    from .workflow import resume as prior_resume

    current = view.get(handoff_id)
    if current["kind"] != "checkpoint":
        return prior_resume(project, view, handoff_id)
    result = _evaluate(store, project, view, current, current["data"]["scope"])
    current_key = current["data"]["scope"]["budget_key"]
    if any(row["id"] > current["id"] and row["data"]["scope"]["budget_key"] == current_key
           for row in view.select("checkpoint")):
        result["eligible"] = False
        result["differences"].append("a newer checkpoint owns this successor")
    result.pop("successor")
    return result


def release_scope(profile, project, view, identity):
    selected = profile.get("scopes", {}).get(key(identity, "release scope"))
    ensure(isinstance(selected, dict) and (selected.get("project"), selected.get("spec")) == (project["id"], view.spec),
           "release scope belongs to a different installation or project", "scope")
    acs = unique(selected.get("ac_set"), "approved AC")
    ensure(set(acs) <= view.acs.keys(), "fixed release AC set is not current", "not_ready")
    text(selected.get("approved_target"), "approved target")
    ensure(selected.get("executor") == "isolated_marker", "only a fixed local isolation executor is supported", "scope")
    return selected


def _current_native(store, project, view, acs):
    from .workflow import approved_design

    rows = []
    for ac in acs:
        design = view.design(ac)
        ensure(design, f"missing current design for {ac}", "not_ready")
        approved_design(view, design["id"], ac)
        candidate, case = view.candidate(ac, design), view.case(ac, design)
        ensure(candidate and view.passed(candidate) and case, f"missing reviewed candidate or independent case for {ac}", "not_ready")
        test = view.last("test", candidate=candidate["id"], case=case["id"])
        ensure(test and test["data"]["passed"] and test["data"]["assertion_executed"], f"{ac} lacks a current passing real check", "not_ready")
        request = {"action": "check", "data": {"candidate": candidate["id"], "case": case["id"]}}
        scope = effect_scope(store, project, view, request)
        # The delivery intent executing this handler is removed by dispatcher guard itself.
        pending = [item for item in _pending(store, project, view, scope) if json.loads(
            store.request(item["project"], item["request_id"])["payload"]
        ).get("kind") != "delivery"]
        if pending:
            raise Rejected("unknown", f"{ac} has pending related operations", {"pending": pending})
        evidence, _ = bindings.producer_evidence(store, candidate, case, test)
        ensure(evidence["passed"] and evidence["assertion_executed"], "actual real test did not pass", "not_ready")
        rows.append({"ac": ac, "design": bindings.event_ref(design), "candidate": bindings.event_ref(candidate),
                     "case": bindings.event_ref(case), "test": bindings.event_ref(test)})
    return {"requirements": bindings.event_ref(view.requirements), "acs": rows}, []


def _current_delivery(store, project, view, acs):
    ensure(view.requirements and view.passed(view.requirements), "current requirements are not independently approved", "not_ready")
    root = view.last("root_candidate", requirements=view.requirements["id"])
    if root is None:
        return _current_native(store, project, view, acs)
    profile = trust.load(store)
    root, source, source_view, enrolled = bindings.current_root(store, project, view, root["id"], profile=profile)
    evidence = view.last("root_evidence", root_candidate=root["id"])
    ensure(evidence and evidence["data"]["bundle_passed"], "current root candidate has no complete independent evidence", "not_ready")
    _, signer = trust.verify(profile, evidence["data"]["attestation"], trust.BRIDGE, project["id"], view.spec,
                             root["data"]["enrollment"])
    ensure(signer["key_id"] in enrolled["test_key_ids"] and signer == evidence["data"]["provenance"],
           "root evidence authority is no longer active", "stale")
    bound = evidence["data"]["source"]
    design = source_view.get(source["data"]["design"], "design")
    case = source_view.case(source["data"]["ac"], design)
    test = source_view.last("test", candidate=source["id"], case=case["id"]) if case else None
    ensure(case and test and case["id"] == bound["case"] and case["version"] == bound["case_version"]
           and test["id"] == bound["test"] and test["version"] == bound["test_version"],
           "root evidence no longer cites the current source case and test", "stale")
    source_project = store.project(source["project"])
    pending_scope = effect_scope(store, source_project, source_view,
                                 {"action": "check", "data": {"candidate": source["id"], "case": case["id"]}})
    ensure(not _pending(store, source_project, source_view, pending_scope), "root source check is unresolved", "unknown")
    expected = {line["ac"] for line in evidence["data"]["records"] if line["outcome"] == "passed" and line["assertion_executed"]}
    ensure(set(acs) <= expected, "root AC bundle is incomplete", "not_ready")
    sample_refs = evidence["data"]["samples"] if set(acs) & set(root["data"]["sample_consumers"]) else []
    design_ref = bindings.event_ref(view.get(root["data"]["design"], "design"))
    manifest = {"requirements": bindings.event_ref(view.requirements), "root_candidate": bindings.event_ref(root),
                "root_evidence": bindings.event_ref(evidence), "acs": [{"ac": ac, "design": design_ref,
                "candidate": bindings.event_ref(root), "case": bindings.event_ref(case), "test": bindings.event_ref(test)} for ac in acs]}
    if sample_refs:
        manifest["samples"] = [{name: item[name] for name in ("source_id", "project", "spec", "manifest_sha256")} for item in sample_refs]
    return manifest, sample_refs


def _grant(profile, project, view, selected, data):
    ensure(data.get("requested_target") == selected["approved_target"], "release target differs from the authorized target", "scope")
    ensure("grant" in data, "actual isolation approval is required", "untrusted")
    approval, provenance = trust.verify(profile, data["grant"], trust.RELEASE, project["id"], view.spec, data["scope"])
    shape(approval, ("permission", "scope", "target", "requirements", "design", "manifest_sha256", "ac_set",
                     "issued_at", "expires_at", "issuer_source"))
    now = int(time.time())
    ensure(provenance["key_id"] in selected["approver_key_ids"] and approval["permission"] == "isolated_marker"
           and approval["scope"] == data["scope"] and approval["target"] == selected["approved_target"]
           and approval["ac_set"] == selected["ac_set"] and type(approval["issued_at"]) is int and type(approval["expires_at"]) is int
           and approval["issued_at"] <= now < approval["expires_at"], "release grant does not authorize the entire current scope", "untrusted")
    source = approval["issuer_source"]
    shape(source, ("project", "sha256"))
    ensure(source["project"] == project["id"], "approval source is outside the permitted scope", "scope")
    return approval, provenance


def delivery(store, project, view, data):
    shape(data, ("mode", "scope"), ("requested_target", "grant", "checks", "checkpoint"))
    mode = choices(data["mode"], ("handoff", "isolated"), "delivery mode")
    scope = key(data["scope"], "delivery scope")
    if mode == "handoff":
        ensure(not data.keys() & {"grant", "requested_target", "checkpoint"}, "handoff cannot claim a deployment effect", "scope")
        ensure("checks" not in data or data["checks"] == sorted(view.acs), "handoff cannot select convenient ACs", "scope")
        try:
            manifest, samples = _current_delivery(store, project, view, sorted(view.acs))
            if samples:
                bindings.verify_sample_refs(store, project, view, samples)
            ready, gaps = True, []
        except Rejected as error:
            manifest, ready, gaps = None, False, [{"code": error.code, "reason": str(error)}]
        return {"mode": mode, "scope": scope, "ready": ready, "manifest": manifest, "gaps": gaps,
                "manifest_sha256": digest(canonical(manifest).encode("utf-8")) if manifest else None,
                "production_deployed": False, "user_approved": None, "isolation_executed": False}
    profile = trust.load(store)
    selected = release_scope(profile, project, view, scope)
    ensure("checks" not in data or data["checks"] == selected["ac_set"], "release check subset is not authorized", "scope")
    approval, provenance = _grant(profile, project, view, selected, data)
    origin = approval["issuer_source"]
    ensure(digest(store.blob(project["id"], origin["sha256"])) == origin["sha256"], "grant source is unavailable", "reference")
    manifest, samples = _current_delivery(store, project, view, selected["ac_set"])
    manifest_sha = digest(canonical(manifest).encode("utf-8"))
    designs = list({item["design"]["event"]: item["design"] for item in manifest["acs"]}.values())
    approval_design = designs[0] if len(designs) == 1 else sorted(designs, key=lambda value: value["event"])
    ensure(approval["requirements"] == manifest["requirements"] and approval["design"] == approval_design
           and approval["manifest_sha256"] == manifest_sha, "grant names a different actual release version", "stale")
    if samples:
        ensure(hasattr(store, "hold"), "sample commit guard is unavailable", "source_snapshot_unverified")
        store.hold(bindings.sample_effect_guard(store, project, view, samples))
    release_identity = {name: value for name, value in manifest.items() if name != "root_evidence"}
    effect_key = digest(canonical([profile["installation"], scope, release_identity, selected["executor"],
                                   selected["approved_target"]]).encode("utf-8"))
    original = next((row for row in view.select("delivery", effect_key=effect_key) if not row["data"]["effect_reused"]), None)
    return {"mode": mode, "scope": scope, "target": selected["approved_target"], "ready": True, "manifest": manifest,
            "manifest_sha256": manifest_sha, "gaps": [], "isolation_executed": original is None, "effect_key": effect_key,
            "effect_reused": original is not None, **({"effect_event": bindings.event_ref(original)} if original else {}),
            "provenance": provenance, "grant": data["grant"], "production_deployed": False, "user_approved": None}


def _reference(store, project, view, incoming):
    if isinstance(incoming, dict) and "event" in incoming:
        shape(incoming, ("event", "version"))
        row = view.get(incoming["event"])
        ensure(incoming == bindings.event_ref(row), "event provenance is not exact", "reference")
        return incoming
    return store.freeze(project, incoming)


def retrospective(store, project, view, data):
    shape(data, ("delivery", "problem", "impact", "classification", "decision", "owner", "verification"),
          ("sources", "asset_search", "disposition", "selected_asset", "reuse", "trial", "authorization_needed"))
    released = view.get(data["delivery"], "delivery")
    ensure(released["data"]["ready"], "retrospective needs a completed technical handoff", "not_ready")
    for name in ("problem", "impact", "owner", "verification"):
        text(data[name], name)
    choices(data["classification"], ("skill", "mcp", "cli", "plugin", "project_knowledge"), "asset classification")
    decision = choices(data["decision"], ("reuse", "revise", "propose", "defer"), "retrospective decision")
    sources = data.get("sources", [])
    ensure(isinstance(sources, list) and len(sources) <= 16 and (decision == "defer" or sources),
           "a decision requires actual sources", "not_ready")
    source_refs = [_reference(store, project, view, item) for item in sources]
    search = data.get("asset_search")
    if search is None:
        ensure(decision == "defer", "actual asset search is required", "not_ready")
        return {**data, "sources": source_refs, "state": "pending_authorization" if data.get("authorization_needed") else "pending_evidence",
                "trial_performed": False, "enabled": None, "gain": None}
    shape(search, ("registry_sources", "query_scope", "queries", "completed_at", "checked"), ("empty_basis",))
    text(search["query_scope"], "search scope")
    unique(search["queries"], "actual asset query", text)
    text(search["completed_at"], "actual search completion")
    registry = [_reference(store, project, view, item) for item in search["registry_sources"]]
    ensure(registry and isinstance(search["checked"], list) and len(search["checked"]) <= 64,
           "asset search requires authoritative inventory evidence", "not_ready")
    checked = {}
    for item in search["checked"]:
        shape(item, ("type", "ref", "version", "applicability", "overlap", "fit_evidence"))
        ref = _reference(store, project, view, item["ref"])
        version = text(item["version"], "asset version")
        ensure(version in (ref.get("version"), ref.get("sha256")), "asset version does not match its original", "reference")
        identifier = canonical([ref, version])
        ensure(identifier not in checked, "duplicate checked asset", "reference")
        choices(item["applicability"], ("equivalent", "extendable", "unsuitable", "unknown"), "asset suitability")
        text(item["overlap"], "actual overlap")
        ensure(isinstance(item["fit_evidence"], list) and item["fit_evidence"], "asset suitability has no evidence", "not_ready")
        checked[identifier] = {**item, "ref": ref, "fit_evidence": [_reference(store, project, view, proof) for proof in item["fit_evidence"]]}
    if not checked and decision != "defer":
        ensure(isinstance(search.get("empty_basis"), list) and search["empty_basis"], "empty inventory search has no observed result", "not_ready")
        for original in search["empty_basis"]:
            _reference(store, project, view, original)
    dispositions = {}
    for entry in data.get("disposition", []):
        shape(entry, ("ref", "version", "decision", "reason"), ("evidence",))
        identifier = canonical([entry["ref"], entry["version"]])
        ensure(identifier in checked and identifier not in dispositions, "asset disposition lacks exact checked source", "reference")
        choices(entry["decision"], ("reuse", "extend", "decline"), "asset disposition")
        text(entry["reason"], "asset disposition reason")
        dispositions[identifier] = {**entry, "evidence": [_reference(store, project, view, item) for item in entry.get("evidence", [])]}
    if decision == "propose":
        for identifier, item in checked.items():
            if item["applicability"] in ("equivalent", "extendable"):
                disposition = dispositions.get(identifier, {})
                reviewed = [ref for ref in disposition.get("evidence", []) if "event" in ref
                            and view.get(ref["event"])["kind"] == "review" and view.get(ref["event"])["data"]["conclusion"] == "passed"]
                ensure(disposition.get("decision") == "decline" and reviewed, "an applicable asset already exists", "asset_conflict")
    if decision != "defer":
        ensure(dispositions.keys() == checked.keys(), "decision lacks evidence-based disposition for every asset", "not_ready")
    if decision in ("reuse", "revise"):
        selected = data.get("selected_asset", {})
        identifier = canonical([selected.get("ref"), selected.get("version")])
        ensure(identifier in checked, "decision does not identify the actually reused asset", "reference")
        _reference(store, project, view, data.get("reuse"))
    trial = data.get("trial")
    if trial is not None:
        shape(trial, ("authorization", "before", "after", "outcome", "same_context"))
        authorization = _reference(store, project, view, trial["authorization"])
        ensure("event" in authorization and view.get(authorization["event"], "delivery")["data"].get("mode") == "isolated"
               and trial["same_context"] is True, "trial lacks real isolation authorization or comparable context", "not_ready")
        for item in ("before", "after", "outcome"):
            _reference(store, project, view, trial[item])
    return {**data, "sources": source_refs, "asset_search": {**search, "registry_sources": registry, "checked": list(checked.values())},
            "disposition": list(dispositions.values()), "state": ("pending_authorization" if data.get("authorization_needed") else "pending_evidence")
            if decision == "defer" else "recorded", "trial_performed": trial is not None, "enabled": None,
            "gain": trial["outcome"] if trial else None}


def shared_revision(store, project, view, data):
    shape(data, ("key", "owner", "original"), ("prev",))
    identity = key(data["key"], "shared original key")
    profile = trust.load(store)
    approved = profile.get("shared_publishers", {}).get(identity, {})
    owner = text(data["owner"], "shared owner")
    ensure(approved.get("project") == project["id"] and approved.get("spec") == view.spec and approved.get("owner") == owner,
           "shared original publisher is outside the fixed scope", "role")
    ensure(view.requirements and view.passed(view.requirements) and any(
        (view.route(ac) or {}).get("data", {}).get("shared_originals", {}).get(identity) == owner for ac in view.acs
    ), "no reviewed route consumes this shared original", "not_ready")
    previous = next((row for row in reversed(view.project_events) if row["kind"] == "shared_revision" and row["data"]["key"] == identity), None)
    ensure(data.get("prev") == (previous["id"] if previous else None), "previous shared revision differs", "stale")
    original = store.freeze(project, data["original"])
    ensure(original["sha256"] in approved.get("allowed_sha256", ()),
           "shared original does not have fixed publication authority", "untrusted")
    ensure(not previous or previous["data"]["original"]["sha256"] != original["sha256"], "unchanged shared original", "duplicate")
    return {**data, "original": original}


HOST_KINDS = ("started", "completed", "interacted")
HOST_OPERATION_KINDS = ("commandExecution", "mcpToolCall")
HOST_STATES = ("inProgress", "pending", "completed", "failed", "interrupted", "cancelled", "unknown")
HOST_ACTIVE_STATES = ("pending", "inProgress", "unknown")
HOST_GAPS = ("host_unavailable", "not_authorized", "turn_unavailable", "host_mismatch", "limit_reached",
             "task_causality_unavailable", "operation_causality_unavailable")


def _opaque(value, label):
    ensure(isinstance(value, str) and 0 < len(value) <= 128 and not any(ord(char) < 32 for char in value),
           f"invalid {label}")
    return value


def _host_event(view, reference, op):
    row = view.get(reference, "host_capture")
    ensure(row["data"]["op"] == op, f"expected a host {op} event", "reference")
    return row["data"]


def _host_trust(store, project, view, data, run, host_id, *, domain=trust.HOST_OBSERVATION, challenge=None):
    body = {name: value for name, value in data.items() if name != "envelope"}
    if "envelope" not in data:
        return {"trust": "reported", "provenance": None}, None
    profile = trust.load(store)
    signed, signer = trust.verify(profile, data["envelope"], domain, project["id"], view.spec, run, host_id=host_id)
    if challenge is None:
        ensure(canonical(signed) == canonical(body), "signed host value differs from received facts", "untrusted")
        return {"trust": "trusted_supervised", "provenance": signer}, profile
    shape(signed, ("input", "proof"))
    proof = signed["proof"]
    shape(proof, ("method", "challenge", "observation_sha256"), ("handoff",))
    ensure(canonical(signed["input"]) == canonical(body) and proof["challenge"] == challenge,
           "causal proof does not match the single-use intent", "untrusted")
    method = choices(proof["method"], ("supervised", "automation"), "host observer method")
    if method == "automation":
        ensure(profile["keys"][signer["key_id"]].get("automation") is True, "signer lacks automated authority", "untrusted")
    if "handoff" in proof:
        shape(proof["handoff"], ("original_started_item",))
        ensure(data["op"] == "link", "task handoff proof has the wrong purpose", "untrusted")
        _opaque(proof["handoff"]["original_started_item"], "original started item")
    return {"trust": "trusted_supervised" if method == "supervised" else "trusted_unsupervised",
            "provenance": {**signer, "observation_sha256": sha256(proof["observation_sha256"]),
                           **({"handoff": proof["handoff"]} if "handoff" in proof else {})}}, profile


def _host_bind(store, project, view, data):
    shape(data, ("op", "run", "requirements_event", "root"), ("basis", "envelope"))
    run = key(data["run"], "host run")
    root = data["root"]
    shape(root, ("host_id", "thread_id", "turn_ids"))
    _opaque(root["host_id"], "root host")
    _opaque(root["thread_id"], "root thread")
    turns = unique(root["turn_ids"], "root turn", _opaque)
    ensure(len(turns) <= 8, "host turn budget exceeded")
    if data["requirements_event"] is not None:
        ensure(view.requirements and view.requirements["id"] == event_id(data["requirements_event"]),
               "bind does not refer to current requirements", "stale")
    else:
        ensure("basis" in data, "a predemand host binding needs a frozen intake original", "not_ready")
    if "basis" in data:
        store.freeze(project, data["basis"])
    proof, profile = _host_trust(store, project, view, data, run, root["host_id"])
    if profile is not None:
        entries = profile.get("root_bindings", [])
        ensure(any((item.get("project"), item.get("spec"), item.get("run")) == (project["id"], view.spec, run)
                   and item.get("root", {}).get("host_id") == root["host_id"]
                   and item.get("root", {}).get("thread_id") == root["thread_id"]
                   and set(turns) <= set(item.get("root", {}).get("turn_ids", ())) for item in entries),
               "actual root thread or turn falls outside fixed authorization", "scope")
    prior = view.select("host_capture", op="bind", run=run)
    trusted = [row for row in prior if row["data"]["trust"] != "reported"]
    primary = next((row for row in trusted if row["data"].get("binding_role", "primary") == "primary"), None)
    if profile is None:
        existing = primary or (prior[0] if prior else None)
        ensure(not existing or _same_root(existing["data"]["root"], root),
               "reported bindings cannot add an independent root", "conflict")
        return {**data, **proof}
    identity = (root["host_id"], root["thread_id"])
    for row in trusted:
        previous_root = row["data"]["root"]
        if (previous_root["host_id"], previous_root["thread_id"]) == identity:
            ensure(_same_root(previous_root, root), "the exact turns of a bound session cannot be replaced", "conflict")
    if not primary:
        return {**data, **proof, "binding_role": "primary"}
    ensure(primary["data"]["requirements_event"] == data["requirements_event"]
           and primary["data"].get("basis") == data.get("basis"), "session does not use the same bound run version", "scope")
    role = "primary" if _same_root(primary["data"]["root"], root) else "resume_session"
    return {**data, **proof, "binding_role": role, "primary_binding": bindings.event_ref(primary)}


def _same_root(first, second):
    return ((first["host_id"], first["thread_id"]) == (second["host_id"], second["thread_id"])
            and set(first["turn_ids"]) == set(second["turn_ids"]))


def _seen_observation(view, binding, thread, turn, *, trusted=False, packet_sha256=None):
    for row in reversed(view.select("host_capture", op="observe", binding=binding, thread_id=thread)):
        if trusted and row["data"]["trust"] == "reported":
            continue
        if packet_sha256 is not None and (row["data"].get("provenance") or {}).get("packet_sha256") != packet_sha256:
            continue
        for item in row["data"]["turns"]:
            if item["turn_id"] == turn:
                return row, item
    return None


def _seen_turn(view, binding, thread, turn, *, trusted=False):
    observation = _seen_observation(view, binding, thread, turn, trusted=trusted)
    return observation[1] if observation else None


def _host_intent(store, project, view, data):
    shape(data, ("op", "binding", "parent", "assignment"), ("operation",))
    bind = _host_event(view, data["binding"], "bind")
    parent = data["parent"]
    shape(parent, ("thread_id", "turn_id"))
    _opaque(parent["thread_id"], "dispatch parent thread")
    _opaque(parent["turn_id"], "dispatch parent turn")
    root = bind["root"]
    ensure((parent["thread_id"] == root["thread_id"] and parent["turn_id"] in root["turn_ids"])
           or _seen_turn(view, data["binding"], parent["thread_id"], parent["turn_id"], trusted=bind["trust"] != "reported"),
           "intent parent turn is outside the authorized binding", "scope")
    ensure(bind.get("binding_role") != "resume_session" or "operation" in data,
           "independent resume sessions do not inherit primary dispatch duties", "role")
    assignment = data["assignment"]
    if isinstance(assignment, dict) and "task_plan_event" in assignment:
        shape(assignment, ("task_plan_event", "task_id"))
        plan = view.get(assignment["task_plan_event"], "task_plan")
        ensure(plan["id"] in flow.active_plans(store, project), "host intent uses an obsolete plan", "stale")
        task = next((item for item in plan["data"]["tasks"] if item["id"] == assignment["task_id"]), None)
        ensure(task, "intent task is outside the actual plan", "reference")
        normalized = {**assignment, "version": plan["version"], "role": task["role"],
                      "actor": task["actor"], "ac_ids": [plan["data"]["ac"]]}
    else:
        shape(assignment, ("brief", "role", "ac_ids"))
        ref = store.freeze(project, assignment["brief"])
        key(assignment["role"], "assignment role")
        ensure(set(unique(assignment["ac_ids"], "assignment AC", empty=view.requirements is None)) <= view.acs.keys(),
               "intent AC outside the current scope", "reference")
        normalized = {**assignment, "brief": ref}
    checkpoint_ref = None
    if "operation" in data:
        operation = data["operation"]
        shape(operation, ("original_request", "fingerprint", "action"), ("checkpoint",))
        key(operation["original_request"], "original operation request")
        sha256(operation["fingerprint"])
        choices(operation["action"], ("check", "task_done", "resume", "reconcile", "delivery"), "observed operation")
        original = store.request(project["id"], operation["original_request"])
        if operation["action"] in ("resume", "reconcile"):
            ensure(original and original["fingerprint"] == operation["fingerprint"],
                   "recovery intent must name the existing original request", "reference")
        elif original:
            ensure(original["fingerprint"] == operation["fingerprint"] and not original["launched"]
                   and original["result"] is None, "initial observation intent must precede the original effect", "stale")
        if "checkpoint" in operation:
            checkpoint_ref = bindings.event_ref(view.get(operation["checkpoint"], "checkpoint"))
        if bind.get("binding_role") == "resume_session":
            ensure(checkpoint_ref and operation["action"] in ("resume", "reconcile"),
                   "independent resume session requires an exact recovery checkpoint", "scope")
    return {**data, "assignment": normalized, "run": bind["run"], "challenge": secrets.token_urlsafe(32),
            **({"operation_checkpoint": checkpoint_ref} if checkpoint_ref else {}),
            "requirements_version": view.requirements["version"] if view.requirements else None,
            "expires_at": int(time.time()) + 600}


def _host_bounds(view, binding, root, child, *, trusted=False):
    known = {root: 0}
    for _ in range(2):
        for row in view.select("host_capture", op="observe", binding=binding):
            observed = row["data"]
            if trusted and observed["trust"] == "reported":
                continue
            thread = observed["thread_id"]
            if thread not in known or known[thread] == 2:
                continue
            for turn in observed["turns"]:
                for fact in turn["activities"]:
                    if fact["kind"] == "started":
                        endpoint = fact["child_thread_id"]
                        known[endpoint] = min(known[thread] + 1, known.get(endpoint, 2))
    return child in known and len(known) <= 8


def _second(value):
    return value is None or type(value) is int and value >= 0


def _host_observe(store, project, view, data):
    shape(data, ("op", "binding", "schema", "host_id", "thread_id", "turns", "coverage"), ("envelope",))
    bind = _host_event(view, data["binding"], "bind")
    root = bind["root"]
    ensure(type(data["schema"]) is int and data["schema"] == 1 and data["host_id"] == root["host_id"],
           "host observation has a different bound identity", "scope")
    thread = _opaque(data["thread_id"], "observed thread")
    proof, _ = _host_trust(store, project, view, data, bind["run"], root["host_id"])
    signed = proof["trust"] != "reported"
    ensure(not signed or bind["trust"] != "reported", "trusted host facts need a trusted root", "untrusted")
    ensure(_host_bounds(view, data["binding"], root["thread_id"], thread, trusted=signed),
           "observed thread falls outside the measured child scope", "scope")
    coverage = data["coverage"]
    shape(coverage, ("pages", "gaps", "requested_turn_ids"))
    ensure(type(coverage["pages"]) is int and 0 <= coverage["pages"] <= 4, "host page budget exceeded")
    gaps = unique(coverage["gaps"], "host collection gap", empty=True)
    ensure(set(gaps) <= set(HOST_GAPS), "invalid host collection gap")
    requested = unique(coverage["requested_turn_ids"], "requested exact turn", _opaque)
    ensure(len(requested) <= 8 and (thread != root["thread_id"] or set(requested) <= set(root["turn_ids"])),
           "root turn falls outside authorized list", "scope")
    turns = data["turns"]
    ensure(isinstance(turns, list) and len(turns) <= min(8, coverage["pages"] * 2)
           and len(canonical(turns).encode("utf-8")) <= 4 * 128 * 1024, "host cleanup payload too large")
    seen = set()
    for turn in turns:
        shape(turn, ("turn_id", "status", "started_at", "completed_at", "activities"), ("operation_items",))
        token = _opaque(turn["turn_id"], "observed turn")
        ensure(token in requested and token not in seen, "observation turn is not in the actual collection request", "scope")
        seen.add(token)
        ensure(turn["status"] in HOST_STATES
               and _second(turn["started_at"]) and _second(turn["completed_at"])
               and (turn["started_at"] is None or turn["completed_at"] is None or turn["started_at"] <= turn["completed_at"]),
               "invalid actual host time or phase")
        ensure(isinstance(turn["activities"], list) and len(turn["activities"]) <= 128, "host activity limit exceeded")
        identities = set()
        for item in turn["activities"]:
            shape(item, ("item_id", "kind", "child_thread_id", "agent_path"))
            token = _opaque(item["item_id"], "observed item")
            choices(item["kind"], HOST_KINDS, "agent activity")
            child = _opaque(item["child_thread_id"], "observed child thread")
            path = item["agent_path"]
            ensure(token not in identities and (item["kind"] != "started" or child != thread) and isinstance(path, str)
                   and len(path) <= 256 and not any(ord(char) < 32 for char in path), "invalid or duplicate host item")
            identities.add(token)
        operations = turn.get("operation_items", [])
        ensure(isinstance(operations, list) and len(turn["activities"]) + len(operations) <= 128,
               "host operation item limit exceeded")
        for item in operations:
            shape(item, ("item_id", "kind", "status"), ("exit_code",))
            token = _opaque(item["item_id"], "observed operation item")
            choices(item["kind"], HOST_OPERATION_KINDS, "host operation item kind")
            choices(item["status"], HOST_STATES, "host operation status")
            ensure(token not in identities and ("exit_code" not in item or item["kind"] == "commandExecution"
                   and type(item["exit_code"]) is int), "invalid or duplicate host operation item")
            identities.add(token)
        # An unverified state cannot overrule the same independently observed fact.
        old = _seen_turn(view, data["binding"], thread, turn["turn_id"], trusted=signed)
        if old:
            ensure(all(old[name] is None or turn[name] is None or old[name] == turn[name]
                       for name in ("started_at", "completed_at")) and (
                           old["status"] in HOST_ACTIVE_STATES or old["status"] == turn["status"]
                       ), "conflicting time or final status for an existing host turn", "conflict")
            items = {item["item_id"]: item for item in old["activities"]}
            ensure(all(items.get(item["item_id"], item) == item for item in turn["activities"]),
                   "conflicting host activity for an existing item", "conflict")
            known_operations = {item["item_id"]: item for item in old.get("operation_items", [])}
            for item in operations:
                previous = known_operations.get(item["item_id"])
                ensure(item["item_id"] not in items and (previous is None or (
                    previous["kind"] == item["kind"] and (previous["status"] in HOST_ACTIVE_STATES or previous["status"] == item["status"])
                    and ("exit_code" not in previous or item.get("exit_code", previous["exit_code"]) == previous["exit_code"])
                )), "conflicting host operation for an existing item", "conflict")
            ensure(not known_operations.keys() & {item["item_id"] for item in turn["activities"]},
                   "host item changed from operation to activity", "conflict")
    return {**data, **proof}


def _unused_intent(view, data, bind):
    intent = _host_event(view, data["intent_event"], "intent")
    ensure(intent["binding"] == data["binding"] and intent["run"] == bind["run"], "intent belongs to another binding", "scope")
    ensure(int(time.time()) <= intent["expires_at"] and intent["requirements_version"] == (
        view.requirements["version"] if view.requirements else None), "host challenge has expired or its version changed", "stale")
    ensure(not any(row["data"].get("intent_event") == data["intent_event"] and row["data"].get("trust") != "reported"
                   for row in view.select("host_capture") if row["data"]["op"] in ("link", "operation")),
           "host challenge was already used", "conflict")
    return intent


def _host_link(store, project, view, data):
    shape(data, ("op", "binding", "intent_event", "dispatch", "child_turn_id", "stage", "role", "ac_ids",
                 "assignment_source", "mode"), ("task_plan_event", "task_id", "envelope"))
    bind = _host_event(view, data["binding"], "bind")
    intent = _unused_intent(view, data, bind)
    ensure("operation" not in intent, "operation intent cannot certify a task dispatch", "scope")
    dispatch = data["dispatch"]
    shape(dispatch, ("parent_thread_id", "parent_turn_id", "item_id"))
    ensure((dispatch["parent_thread_id"], dispatch["parent_turn_id"]) == (intent["parent"]["thread_id"], intent["parent"]["turn_id"]),
           "host dispatch is not from the exact intent parent", "scope")
    _opaque(dispatch["item_id"], "dispatch item")
    _opaque(data["child_turn_id"], "dispatch child turn")
    choices(data["mode"], ("native", "relayed"), "dispatch mode")
    _opaque(data["stage"], "dispatch stage")
    _opaque(data["assignment_source"], "logical assignment source")
    assignment = intent["assignment"]
    ensure(data.get("task_plan_event") == assignment.get("task_plan_event") and data.get("task_id") == assignment.get("task_id")
           and data["role"] == assignment["role"] and data["ac_ids"] == assignment["ac_ids"],
           "dispatched task is not the frozen intent", "scope")
    if "task_plan_event" in assignment:
        ensure(assignment["task_plan_event"] in flow.active_plans(store, project), "assigned plan was replaced", "stale")
    proof, _ = _host_trust(store, project, view, data, bind["run"], bind["root"]["host_id"], challenge=intent["challenge"])
    if proof["trust"] == "reported":
        return {**data, **proof, "gap": "task_causality_unavailable"}
    ensure(bind["trust"] != "reported", "trusted dispatch needs a trusted root binding", "untrusted")
    parent = _seen_turn(view, data["binding"], dispatch["parent_thread_id"], dispatch["parent_turn_id"], trusted=True)
    item = next((item for item in parent["activities"] if item["item_id"] == dispatch["item_id"]), None) if parent else None
    if item and item["kind"] == "interacted":
        source = proof["provenance"].get("handoff", {}).get("original_started_item")
        actual = any(previous["data"].get("child_thread_id") == item["child_thread_id"]
                     and previous["data"]["dispatch"]["parent_thread_id"] == dispatch["parent_thread_id"]
                     and previous["data"]["dispatch"]["item_id"] == source
                     and previous["data"]["trust"] != "reported"
                     and "handoff" not in previous["data"]["provenance"]
                     for previous in view.select("host_capture", op="link", binding=data["binding"]))
        ensure(actual, "reused thread lacks a prior real edge and actual supervised handoff", "task_causality_unavailable")
    else:
        ensure(item and item["kind"] == "started" and "handoff" not in proof["provenance"],
               "new task lacks an actual started activity", "task_causality_unavailable")
    ensure(item and _seen_turn(view, data["binding"], item["child_thread_id"], data["child_turn_id"], trusted=True),
           "no actual started edge and exact child turn were observed", "task_causality_unavailable")
    reused = any(row["data"].get("dispatch") == dispatch and row["data"]["trust"] != "reported"
                 for row in view.select("host_capture", op="link", binding=data["binding"]))
    ensure(not reused, "an old started item cannot be used for a new task", "conflict")
    ensure(data["mode"] != "relayed" or dispatch["parent_thread_id"] == bind["root"]["thread_id"],
           "a relay must record the actual root dispatch", "scope")
    return {**data, **proof, "child_thread_id": item["child_thread_id"], "logical_actor": assignment.get("actor")}


def _host_operation(store, project, view, data):
    shape(data, ("op", "binding", "intent_event", "thread_id", "turn_id", "item_id", "original_request", "fingerprint", "phase"),
          ("checkpoint", "envelope"))
    bind = _host_event(view, data["binding"], "bind")
    intent = _unused_intent(view, data, bind)
    operation = intent.get("operation")
    ensure(operation and all(data.get(name) == operation.get(name) for name in ("original_request", "fingerprint", "checkpoint")),
           "observed action differs from the frozen original", "scope")
    choices(data["phase"], ("intent", "launch", "result", "resume", "reconcile"), "observed host action phase")
    for name in ("thread_id", "turn_id", "item_id"):
        _opaque(data[name], name)
    proof, _ = _host_trust(store, project, view, data, bind["run"], bind["root"]["host_id"], domain=trust.HOST_OPERATION,
                           challenge=intent["challenge"])
    if proof["trust"] == "reported":
        return {**data, **proof, "gap": "operation_causality_unavailable"}
    ensure((data["thread_id"], data["turn_id"]) == (intent["parent"]["thread_id"], intent["parent"]["turn_id"]),
           "operation does not occur in its exact intent turn", "operation_causality_unavailable")
    observed = _seen_observation(view, data["binding"], data["thread_id"], data["turn_id"], trusted=True,
                                 packet_sha256=proof["provenance"]["observation_sha256"])
    original = store.request(project["id"], data["original_request"])
    ensure(bind["trust"] != "reported" and observed and original and original["fingerprint"] == data["fingerprint"],
           "actual host turn or original receipt fingerprint is missing", "operation_causality_unavailable")
    observation_row, turn = observed
    item = next((item for item in turn.get("operation_items", []) if item["item_id"] == data["item_id"]), None)
    ensure(item and observation_row["id"] > data["intent_event"],
           "no actual operation item was observed after this intent", "operation_causality_unavailable")
    reused = any(row["data"].get("trust") != "reported" and row["data"].get("host_id") == bind["root"]["host_id"]
                 and all(row["data"][name] == data[name] for name in ("thread_id", "turn_id", "item_id"))
                 for row in view.select("host_capture", op="operation"))
    ensure(not reused, "the exact host operation has already been recorded", "conflict")
    request = json.loads(original["payload"])
    phase = data["phase"]
    request_action = request.get("kind") if request["action"] == "record" else request["action"]
    expected_action = phase if phase in ("resume", "reconcile") else request_action
    ensure(request.get("spec") == view.spec and request_action in ("check", "task_done", "delivery")
           and operation["action"] == expected_action and digest(canonical(request).encode("utf-8")) == data["fingerprint"]
           and (phase != "launch" or original["launched"])
           and (phase not in ("result", "reconcile") or original["result"] is not None)
           and (phase not in ("resume", "reconcile") or item["status"] == "completed"
                and (item["kind"] != "commandExecution" or item.get("exit_code") == 0)),
           "actual recorded operation is outside the scope or phase", "operation_causality_unavailable")
    _validate_operation_checkpoint(view, data, intent, bind, request)
    predecessor = None
    if bind.get("binding_role") == "resume_session":
        primary = view.get(bind["primary_binding"]["event"], "host_capture")
        ensure(bind["primary_binding"] == bindings.event_ref(primary) and primary["data"]["op"] == "bind"
               and primary["data"]["trust"] != "reported" and primary["data"]["run"] == bind["run"],
               "recovery session does not belong to the original trusted run", "scope")
        for row in reversed(view.select("host_capture", op="operation", original_request=data["original_request"],
                                        fingerprint=data["fingerprint"])):
            other = row["data"]
            if (other.get("operation_observation") and other["trust"] != "reported" and other["phase"] in ("intent", "launch", "result")
                    and (other.get("checkpoint") is None or other["checkpoint"] == data["checkpoint"])):
                old_binding = _host_event(view, other["binding"], "bind")
                primary_ref = old_binding.get("primary_binding", {"event": other["binding"]})
                if old_binding["run"] == bind["run"] and primary_ref["event"] == primary["id"] and (
                        (other["host_id"], other["thread_id"]) != (bind["root"]["host_id"], data["thread_id"])):
                    predecessor = bindings.event_ref(row)
                    break
        ensure(predecessor, "recovery lacks a verified original operation in a different session", "operation_causality_unavailable")
    return {**data, **proof, "host_id": bind["root"]["host_id"], "operation_observation": bindings.event_ref(observation_row),
            **({"preceding_operation": predecessor} if predecessor else {}),
            "actual_launched": bool(original["launched"]), "actual_complete": original["result"] is not None}


def _validate_operation_checkpoint(view, data, intent, bind, request):
    ref = data.get("checkpoint")
    if ref is None:
        ensure(data["phase"] not in ("resume", "reconcile"), "recovery requires an exact checkpoint", "scope")
        return
    checkpoint = view.get(ref, "checkpoint")
    body = checkpoint["data"]
    ensure(bindings.event_ref(checkpoint) == intent.get("operation_checkpoint") and body["run"] == bind["run"]
           and body["requirements"] == bind["requirements_event"], "checkpoint does not belong to the same run and version", "scope")
    if "host_binding" in body:
        owner = _host_event(view, body["host_binding"], "bind")
        primary = bind.get("primary_binding", {"event": data["binding"]})["event"]
        owner_primary = owner.get("primary_binding", {"event": body["host_binding"]})["event"]
        ensure(owner["trust"] != "reported" and owner_primary == primary,
               "checkpoint has a different primary host binding", "scope")
    ensure(request["data"].get("checkpoint") == ref or any(item["request_id"] == data["original_request"]
           and item["fingerprint"] == data["fingerprint"] and item["project"] == checkpoint["project"]
           and item["spec"] == checkpoint["spec"] for item in body["pending"]),
           "checkpoint does not record this original request", "scope")


def host_capture(store, project, view, data):
    handlers = {"bind": _host_bind, "intent": _host_intent, "observe": _host_observe,
                "link": _host_link, "operation": _host_operation}
    operation = choices(data.get("op"), handlers, "host capture operation")
    return handlers[operation](store, project, view, data)


def host_overlap(view, binding):
    """Report only proven strictly overlapping windows of different child threads."""
    links = [row for row in view.select("host_capture", op="link", binding=binding)
             if row["data"]["trust"] != "reported" and row["data"]["child_thread_id"]]
    windows = []
    for row in links:
        body = row["data"]
        identity = body["child_thread_id"]
        turn = _seen_turn(view, binding, identity, body["child_turn_id"], trusted=True)
        if not turn or turn["started_at"] is None or turn["completed_at"] is None:
            continue
        windows.append((identity, turn["started_at"], turn["completed_at"], row["id"]))
    overlaps = []
    for position, (identity, start, end, ref) in enumerate(windows):
        for other, other_start, other_end, other_ref in windows[position + 1:]:
            if identity != other and max(start, other_start) < min(end, other_end):
                overlaps.append({"first": ref, "second": other_ref, "start": max(start, other_start), "end": min(end, other_end)})
    return overlaps
