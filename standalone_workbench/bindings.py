"""Bind provenance across independently reviewed candidates and fixed sample ledgers."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from . import flow, gitops, trust
from .store import Rejected, Store, canonical, digest, ensure, key, shape, sha256, text, unique
from .wire import decode_json


SAMPLE_SOURCE = "spec050-dogfood"
SAMPLES = (("layout", "spec050-layout", "SPEC-050-LAYOUT", 3),
           ("orders", "spec050-orders", "SPEC-050-ORDERS", 6))
BUNDLE_KEYS = [f"AC-050-{index:02d}" for index in range(1, 19)]


def event_ref(row):
    return {"event": row["id"], "version": row["version"]}


def scoped_view(store, project, spec, cut=None):
    from .workflow import View

    rows = store.events(project) if cut is None else store.events_at(project, None, cut)
    return View([row for row in rows if row["spec"] == spec], rows, spec)


def candidate_projection(store, project, view, data):
    from .workflow import approved_design, checked_plan

    shape(data, ("requirements", "design", "group", "ac", "source_candidate"))
    ac = view.ac(data["ac"])
    design = approved_design(view, data["design"], ac)
    group_id, group = flow.group_for(design, ac)
    ensure(view.requirements["id"] == data["requirements"] and group and group_id == data["group"]
           and ac != group["anchor"], "invalid delivery group member", "reference")
    anchor = view.get(data["source_candidate"], "candidate")
    ensure(view.candidate(group["anchor"], design) == anchor and view.passed(anchor),
           "projection requires the current approved anchor", "not_ready")
    body = anchor["data"]
    checked_plan(store, project, view, body)
    plan = view.get(body["task_plan"], "task_plan")
    repo, actual = project["repo"], body["sha"]
    base = plan["data"]["base"]
    outputs = design["data"]["required_outputs"][ac]
    if outputs:
        changes = set(flow.changed_paths(repo, base, actual))
        for path, state in outputs.items():
            ensure(path in changes and (flow.tree_value(repo, actual, path) is not None) == (state == "present"),
                   f"projected output does not match: {path}", "dependency")
    else:
        for path, oid in group["outputs"][ac]["preserve"].items():
            original = flow.tree_value(repo, base, path)
            ensure(original and original.rsplit(":", 1)[1] == oid and flow.tree_value(repo, actual, path) == original,
                   f"the reviewed baseline file is not preserved: {path}", "dependency")
    route = view.route(ac)["data"]
    ensure(route["test_entry"] == body["test_entry"], "member test entry differs from source candidate", "test_plan")
    flow.check_independence(route, body, route["test_actor"])
    existing = view.candidate(ac, design)
    projected = {**data, "source_candidate": event_ref(anchor), "sha": actual, "author": body["author"],
                 "test_entry": body["test_entry"], "contributors": body["contributors"], "task_versions": body["task_versions"]}
    if existing and existing["data"] == projected:
        raise Rejected("duplicate", "the current projection already exists", event_ref(existing))
    return projected


def _git_identity(project, expected):
    snapshot = gitops.snapshot(project["repo"])
    observed = {name: snapshot[name] for name in ("repo", "git")}
    ensure(observed == {name: expected.get(name) for name in observed} and observed["git"] == project["git"],
           "registered Git identity differs from the fixed scope", "scope")
    return observed


def _enrolled(store, project, view, enrollment_id, profile):
    enrolled = profile.get("enrollments", {}).get(enrollment_id)
    ensure(isinstance(enrolled, dict), "root/source enrollment is not trusted", "scope")
    root, source = enrolled["root"], enrolled["source"]
    ensure((root["project"], root["spec"]) == (project["id"], view.spec), "enrollment belongs to another root", "scope")
    _git_identity(project, root)
    source_project = store.project(source["project"])
    _git_identity(source_project, source)
    return enrolled, source_project


def _source_candidate(store, source_project, source_view, candidate_ref):
    from .workflow import approved_design, checked_plan

    candidate = source_view.get(candidate_ref, "candidate")
    body = candidate["data"]
    design = approved_design(source_view, body["design"], body["ac"])
    ensure(source_view.candidate(body["ac"], design) == candidate and source_view.passed(candidate),
           "source candidate is not current and independently reviewed", "not_ready")
    checked_plan(store, source_project, source_view, body)
    return candidate


def root_candidate(store, project, view, data):
    from .workflow import approved_design

    shape(data, ("requirements", "design", "enrollment", "source", "coverage"))
    shape(data["source"], ("project", "spec", "candidate"))
    profile = trust.load(store)
    enrolled, source_project = _enrolled(store, project, view, key(data["enrollment"], "enrollment"), profile)
    source_ref = data["source"]
    ensure((source_ref["project"], source_ref["spec"]) == (source_project["id"], enrolled["source"]["spec"]),
           "wrong enrolled source scope", "scope")
    ensure(view.requirements and view.requirements["id"] == data["requirements"] and view.passed(view.requirements)
           and isinstance(data["coverage"], dict) and data["coverage"].keys() == view.acs.keys(),
           "root coverage must describe the current reviewed AC set", "not_ready")
    source_view = scoped_view(store, source_project["id"], source_ref["spec"])
    source = _source_candidate(store, source_project, source_view, source_ref["candidate"])
    body = source["data"]
    primary = source_view.get(body["task_plan"], "task_plan")
    repo, candidate_sha = source_project["repo"], body["sha"]
    ensure(gitops.contains(repo, primary["data"]["base"], enrolled["source"]["baseline"]),
           "candidate is outside the enrolled Git baseline", "reference")
    changes = set(flow.changed_paths(repo, primary["data"]["base"], candidate_sha))
    completions = {event for plan in body["task_versions"].values() for event in plan.values()}
    coverage = {}
    for ac, entry in data["coverage"].items():
        shape(entry, ("task_done", "decisions", "outputs", "reason"))
        design = approved_design(view, data["design"], ac)
        ensure(view.route(ac)["data"]["owner"] == body["author"], "source candidate author lacks root route ownership", "role")
        required = design["data"]["required_outputs"][ac]
        ensure(entry["outputs"] == required, "coverage output set differs from the reviewed design", "dependency")
        permitted = {item["id"] for item in design["data"].get("ac_decisions", {}).get(ac, [])}
        decisions = unique(entry["decisions"], "covered decision", empty=not permitted)
        ensure(set(decisions) <= permitted, "decision is not from the reviewed AC", "reference")
        refs = unique(entry["task_done"], "covered task completion", lambda value, _: source_view.get(value, "task_done")["id"])
        ensure(set(refs) <= completions, "coverage requires consumed task completions", "dependency")
        tasks = [source_view.get(ref, "task_done") for ref in refs]
        output_blobs = {}
        for path, state in required.items():
            actual = flow.tree_value(repo, candidate_sha, path)
            ensure(path in changes and (actual is not None) == (state == "present") and any(
                path in row["data"]["writes"] and row["data"]["writes"][path] == actual for row in tasks
            ), f"output is not an actual consumed change: {path}", "dependency")
            output_blobs[path] = actual
        coverage[ac] = {**entry, "reason": text(entry["reason"], "coverage reason"),
                        "output_blobs": output_blobs, "task_versions": [event_ref(row) for row in tasks]}
    return {**data, "source": {**source_ref, "version": source["version"], "sha": candidate_sha,
                              "reviews": [event_ref(row) for row in source_view.select("review", subject=source["id"])]},
            "coverage": coverage, "sample_consumers": enrolled.get("sample_consumers", [])}


def current_root(store, project, view, candidate_id, *, profile=None):
    from .workflow import approved_design

    root = view.get(candidate_id, "root_candidate")
    body = root["data"]
    ensure(view.requirements and view.requirements["id"] == body["requirements"] and view.passed(view.requirements)
           and view.last("root_candidate", requirements=body["requirements"], design=body["design"]) == root,
           "root candidate is no longer current", "stale")
    for ac in body["coverage"]:
        approved_design(view, body["design"], ac)
    profile = profile or trust.load(store)
    enrolled, source_project = _enrolled(store, project, view, body["enrollment"], profile)
    source_ref = body["source"]
    source_view = scoped_view(store, source_project["id"], enrolled["source"]["spec"])
    source = _source_candidate(store, source_project, source_view, source_ref["candidate"])
    ensure(source_ref["version"] == source["version"] and source_ref["sha"] == source["data"]["sha"],
           "source candidate version changed", "stale")
    return root, source, source_view, enrolled


def _frozen_artifact(store, project, ref):
    ensure(isinstance(ref, dict) and ref.get("project") == project, "producer artifact is outside scope", "evidence_mismatch")
    raw = store.blob(project, ref.get("sha256"))
    ensure(digest(raw) == ref["sha256"], "producer artifact bytes differ", "evidence_mismatch")
    return raw


def producer_evidence(store, candidate, case, test):
    body = test["data"]
    project, spec = test["project"], test["spec"]
    ensure(body.get("adopted") is not False and body["candidate"] == candidate["id"] and body["case"] == case["id"]
           and body.get("candidate_version") == candidate["version"] and body["case_version"] == case["version"]
           and body["mode"] == "real" and body["phase"] == "execution", "test is not exact real evidence", "evidence_mismatch")
    row = store.request(project, test["request_id"])
    ensure(row and row["launched"] and row["context"], "no actual launch for this producer", "evidence_mismatch")
    payload, context = json.loads(row["payload"]), json.loads(row["context"])
    receipt_bytes = _frozen_artifact(store, project, body.get("receipt"))
    evidence = decode_json(receipt_bytes)
    stdout = _frozen_artifact(store, project, body.get("stdout"))
    runtime_ref = body.get("execution", {}).get("runtime.json")
    runtime = decode_json(_frozen_artifact(store, project, runtime_ref))
    ensure(payload.get("action") == "check" and payload.get("project") == project and payload.get("spec") == spec
           and payload.get("data", {}).get("candidate") == candidate["id"] and payload.get("data", {}).get("case") == case["id"]
           and digest(canonical(payload).encode("utf-8")) == row["fingerprint"] == evidence.get("fingerprint")
           and evidence.get("context_sha256") == digest(canonical(context).encode("utf-8"))
           and evidence.get("context") == {name: value for name, value in context.items() if name not in ("args", "environment")}
           and context.get("sha") == candidate["data"]["sha"]
           and context.get("candidate_version") == candidate["version"]
           and context.get("case_id") == case["data"]["recipe"]["id"] and context.get("actor") == body["actor"]
           and evidence.get("returncode") == 0 and not evidence.get("execution_error") and evidence.get("phase") == "execution"
           and not evidence.get("stdout_overflow") and not evidence.get("stderr_overflow")
           and evidence.get("runtime") == runtime and evidence.get("runtime_sha256") == runtime_ref["sha256"]
           and runtime.get("oracle_stdout_sha256") == evidence.get("stdout_sha256") == digest(stdout)
           and evidence.get("passed") is body["passed"] and evidence.get("assertion_executed") is body["assertion_executed"]
           and evidence.get("return_to") == body["return_to"], "producer does not match its original context or verdict", "evidence_mismatch")
    return evidence, stdout


def _bundle_result(root, source, case, evidence, stdout, sample_refs):
    try:
        reply = decode_json(stdout)
        shape(reply, ("case", "passed", "observed", "return_to"), ("assessment",))
        shape(reply["observed"], ("manifest", "records"))
        manifest, records = reply["observed"]["manifest"], reply["observed"]["records"]
        config = decode_json(case["data"]["recipe"]["args"][0].encode("utf-8"))
        shape(manifest, ("format", "bundle_id", "root_project", "root_spec", "requirements", "design", "source_candidate",
                         "case_keys", "assertions_completed"), ("samples",))
        identity = ["bundle_id", "root_project", "root_spec", "requirements", "design", "source_candidate"]
        ensure(all(manifest[name] == config[name] for name in identity)
               and reply["case"] == manifest["bundle_id"] == case["data"]["recipe"]["id"]
               and manifest["format"] == "spec050-bundle-v3" and manifest["case_keys"] == BUNDLE_KEYS
               and manifest["root_project"] == root["project"] and manifest["root_spec"] == root["spec"]
               and manifest["requirements"]["event"] == root["data"]["requirements"]
               and manifest["design"]["event"] == root["data"]["design"]
               and manifest["source_candidate"] == {**event_ref(source), "sha": source["data"]["sha"]}
               and manifest.get("samples", []) == config.get("samples", []) == sample_refs
               and isinstance(records, list) and len(records) == len(BUNDLE_KEYS), "invalid frozen bundle manifest", "evidence_mismatch")
        executed, failure = 0, None
        for ac, line in zip(BUNDLE_KEYS, records, strict=True):
            shape(line, ("ac", "case_key", "outcome", "assertion_executed", "observations", "return_to", "reason"))
            ensure(line["ac"] == line["case_key"] == ac and isinstance(line["observations"], list), "invalid case row", "evidence_mismatch")
            outcome = line["outcome"]
            if outcome == "not_run":
                ensure(line["assertion_executed"] is False and line["return_to"] is None and isinstance(line["reason"], str)
                       and line["reason"].strip(), "missing unexecuted reason", "evidence_mismatch")
                continue
            ensure(outcome in ("passed", "assertion_failed") and line["assertion_executed"] is True
                   and line["observations"], "invalid actual assertion", "evidence_mismatch")
            if outcome == "assertion_failed":
                ensure(line["return_to"] in ("requirements", "design", "implementation"), "invalid case return stage", "evidence_mismatch")
                failure = failure or line["return_to"]
            else:
                ensure(line["return_to"] is None, "passed assertion has a failure stage", "evidence_mismatch")
            executed += 1
        complete = executed == len(records)
        assert_envelope = bool(failure or complete)
        stage = failure if failure else (None if complete else "environment")
        passed = complete and not failure
        ensure(type(manifest["assertions_completed"]) is int and executed == manifest["assertions_completed"]
               and type(reply["passed"]) is bool and reply["passed"] == passed == evidence["passed"]
               and reply["return_to"] == stage == evidence["return_to"]
               and assert_envelope == evidence["assertion_executed"]
               and (reply.get("assessment") == "blocked" if not assert_envelope else "assessment" not in reply),
               "bundle assertion counts or verdict differ from the original producer", "evidence_mismatch")
        return manifest, records
    except (ValueError, TypeError, KeyError, IndexError) as error:
        raise Rejected("evidence_mismatch", f"frozen bundle evidence differs: {error}") from error


def root_evidence(store, project, view, data):
    shape(data, ("root_candidate", "source", "attestation"), ("samples",))
    shape(data["source"], ("project", "spec", "case", "test"))
    profile = trust.load(store)
    root, candidate, source_view, enrolled = current_root(store, project, view, data["root_candidate"], profile=profile)
    reference = data["source"]
    ensure((reference["project"], reference["spec"]) == (candidate["project"], candidate["spec"]), "wrong evidence source", "scope")
    case = source_view.get(reference["case"], "case")
    test = source_view.get(reference["test"], "test")
    source_design = source_view.get(candidate["data"]["design"], "design")
    ensure(case == source_view.case(candidate["data"]["ac"], source_design)
           and test == source_view.last("test", candidate=candidate["id"], case=case["id"]),
           "source check is no longer current", "stale")
    evidence, stdout = producer_evidence(store, candidate, case, test)
    samples = data.get("samples", [])
    if root["data"]["sample_consumers"]:
        verify_sample_refs(store, project, view, samples)
    else:
        ensure(not samples, "root has no reviewed sample consumption", "scope")
    manifest, records = _bundle_result(root, candidate, case, evidence, stdout, samples)
    requirements, design = view.requirements, view.get(root["data"]["design"], "design")
    ensure(manifest["requirements"] == event_ref(requirements) and manifest["design"] == event_ref(design),
           "oracle root versions differ", "evidence_mismatch")
    signer_body = {"root_candidate": event_ref(root), "requirements": event_ref(requirements), "design": event_ref(design),
                   "candidate": {**event_ref(candidate), "sha": candidate["data"]["sha"]},
                   "case": event_ref(case), "test": event_ref(test), "case_keys": manifest["case_keys"], "samples": samples,
                   "oracle_sha256": case["data"]["recipe"]["oracle"]["sha256"], "producer_sha256": test["data"]["receipt"]["sha256"],
                   "stdout_sha256": test["data"]["stdout"]["sha256"]}
    _, provenance = trust.verify(profile, data["attestation"], trust.BRIDGE, project["id"], view.spec,
                                 root["data"]["enrollment"], body=signer_body)
    actor = provenance["actor"]
    forbidden = {candidate["data"]["author"].casefold(), design["data"]["author"].casefold(),
                 *(author.casefold() for author in candidate["data"]["contributors"])}
    ensure(provenance["key_id"] in enrolled["test_key_ids"] and isinstance(actor, str) and actor.casefold() not in forbidden
           and actor == case["data"]["author"] == test["data"]["actor"], "bridge signer is not the independent configured tester", "role")
    source = {**reference, "case_version": case["version"], "test_version": test["version"], "candidate": candidate["id"],
              "version": candidate["version"], "sha": candidate["data"]["sha"]}
    return {**data, "source": source, "samples": samples, "manifest": manifest, "records": records,
            "provenance": provenance, "bundle_passed": evidence["passed"]}


def _approved_reviews(view, subject):
    ensure(view.passed(subject), "sample approval is incomplete", "not_ready")
    return [event_ref(row) for row in view.select("review", subject=subject["id"])]


def _sample_manifest(store, definition, label, project_id, spec, count, cut):
    from .workflow import approved_design, checked_plan

    project = store.project(project_id)
    expected_identity = definition["projects"][label]
    ensure(expected_identity["project"] == project_id and expected_identity["spec"] == spec,
           "fixed sample project identity has changed", "scope")
    git_identity = _git_identity(project, expected_identity)
    view = scoped_view(store, project_id, spec, cut)
    requirements = view.requirements
    required_acs = [f"AC-{index:02d}" for index in range(1, count + 1)]
    ensure(requirements and set(required_acs) == view.acs.keys(), "exact sample AC scope is unavailable", "not_ready")
    requirements_reviews = _approved_reviews(view, requirements)
    design = view.design(required_acs[0])
    ensure(design, "sample design is unavailable", "not_ready")
    design_reviews = _approved_reviews(view, design)
    group_id, group = flow.group_for(design, required_acs[0])
    ensure(group and set(group["members"]) == set(required_acs), "sample group does not cover every approved AC", "not_ready")
    anchor = view.candidate(group["anchor"], design)
    ensure(anchor, "sample candidate is unavailable", "not_ready")
    implementation_reviews = _approved_reviews(view, anchor)
    checked_plan(store, project, view, anchor["data"], historical=True)
    complete = sorted({ref for plan in anchor["data"]["task_versions"].values() for ref in plan.values()})
    pending = store.pending_at(project_id, spec, cut)
    sample_rows, release_acs = [], []
    for ac in required_acs:
        approved_design(view, design["id"], ac)
        candidate, case = view.candidate(ac, design), view.case(ac, design)
        ensure(candidate and case, f"sample {ac} has no current independent case/candidate", "not_ready")
        test = view.last("test", candidate=candidate["id"], case=case["id"])
        ensure(test is not None and test["data"]["passed"] and test["data"]["assertion_executed"],
               f"sample {ac} has no current real passing check", "not_ready")
        ensure(not any(_sample_pending(row, ac, candidate["id"], case["id"], anchor["id"]) for row in pending),
               f"sample {ac} has an unresolved action", "unknown")
        flow.check_independence(view.route(ac)["data"], candidate["data"], case["data"]["author"])
        flow.check_independence(view.route(ac)["data"], candidate["data"], test["data"]["actor"])
        evidence, _ = producer_evidence(store, candidate, case, test)
        ensure(evidence["assertion_executed"] is True and evidence["passed"] is True,
               "sample did not actually pass its independent assertion", "evidence_mismatch")
        release_acs.append({"ac": ac, "design": event_ref(design), "candidate": event_ref(candidate),
                            "case": event_ref(case), "test": event_ref(test)})
        sample_rows.append({"ac": ac, "route": event_ref(view.route(ac)),
                            **({"projection": event_ref(candidate)} if ac != group["anchor"] else {}),
                            "case": event_ref(case), "test": event_ref(test), "case_id": test["data"]["case_id"],
                            "actor": test["data"]["actor"], "oracle_sha256": case["data"]["recipe"]["oracle"]["sha256"],
                            "producer_sha256": test["data"]["receipt"]["sha256"], "stdout_sha256": test["data"]["stdout"]["sha256"]})
    handoff = next((row for row in reversed(view.select("delivery", mode="handoff"))
                    if row["data"].get("ready") and row["data"].get("manifest") == {
                        "requirements": event_ref(requirements), "acs": release_acs}), None)
    ensure(handoff, "sample lacks a current technical delivery handoff", "not_ready")
    return {"source_id": SAMPLE_SOURCE, "project": project_id, "spec": spec, "git_identity": git_identity,
            "requirements": event_ref(requirements), "requirements_reviews": requirements_reviews,
            "design": event_ref(design), "design_reviews": design_reviews, "group": group_id,
            "anchor": {**event_ref(anchor), "sha": anchor["data"]["sha"],
                       "consumed_task_done": [event_ref(view.get(ref, "task_done")) for ref in complete]},
            "implementation_reviews": implementation_reviews, "ac_rows": sample_rows,
            "technical_handoff": event_ref(handoff)}


def _sample_pending(row, ac, candidate, case, anchor):
    context = row.get("context") or {}
    if isinstance(context, str):
        context = json.loads(context)
    request = row.get("request") or row.get("payload") or {}
    if isinstance(request, str):
        request = json.loads(request)
    data = request.get("data", {})
    if request.get("action") == "check" or context.get("candidate") is not None:
        return any(item.get("candidate") in (candidate, anchor) or item.get("case") == case or item.get("ac") == ac
                   for item in (context, data))
    return request.get("kind") in ("delivery", "task_done") and data.get("ac", ac) == ac


@contextmanager
def _sample_source(store, project, view, *, for_effect=False):
    profile = trust.load(store)
    scope = (project["id"], view.spec)
    allowed = any((enrollment["root"]["project"], enrollment["root"]["spec"]) == scope
                  and enrollment.get("sample_consumers") for enrollment in profile.get("enrollments", {}).values())
    ensure(allowed, "this root has no fixed sample source", "scope")
    definition = profile.get("sample_source", {})
    ensure(definition.get("source_id") == SAMPLE_SOURCE, "sample source has no fixed enrollment", "sample_source_unavailable")
    try:
        path = Path(definition["store"])
        ensure(path.is_absolute() and path.name == "workbench.sqlite3" and path.resolve(strict=True) == path
               and path != store.directory / "workbench.sqlite3" and trust.identity(path) == definition["file_identity"],
               "sample source file identity differs", "sample_source_unavailable")
        with Store(path.parent) as sample, sample.transaction():
            # Reading a table establishes the rollback-journal shared reader lock.
            sample.db.execute("PRAGMA busy_timeout=5000")
            sample.db.execute("SELECT count(*) FROM projects").fetchone()
            if for_effect:
                mode = sample.db.execute("PRAGMA journal_mode").fetchone()[0].lower()
                ensure(mode in ("delete", "truncate", "persist"), "sample reader cannot hold a verified commit lock",
                       "source_snapshot_unverified")
            ensure(trust.identity(path) == definition["file_identity"], "sample file changed while opening snapshot", "sample_source_unavailable")
            yield sample, definition, sample.journal_cut()
    except (OSError, KeyError, sqlite3.Error) as error:
        code = "source_snapshot_unverified" if for_effect else "sample_source_unavailable"
        raise Rejected(code, "cannot verify the fixed sample database snapshot") from error


def _snapshot(sample, definition, latest, clip):
    pin = digest(canonical([definition["store"], definition["file_identity"]]).encode("utf-8"))
    current = {"source_id": SAMPLE_SOURCE, "identity_pin": pin, "cut": latest}
    if clip is not None:
        if type(clip) is int:
            clip = {**current, "cut": clip}
        shape(clip, ("source_id", "identity_pin", "cut"))
        ensure(clip["source_id"] == SAMPLE_SOURCE and clip["identity_pin"] == pin and type(clip["cut"]) is int
               and 0 <= clip["cut"] <= latest, "sample clip is outside the fixed scope or observed time", "reference")
    else:
        clip = current
    results, gaps = [], []
    for label, project, spec, count in SAMPLES:
        try:
            ensure(clip["cut"] > 0, "sample request history has no observed cut", "legacy_history_unavailable")
            manifest = _sample_manifest(sample, definition, label, project, spec, count, clip["cut"])
            results.append({"label": label, "manifest": manifest,
                            "manifest_sha256": digest(canonical(manifest).encode("utf-8"))})
        except (Rejected, ValueError, OSError) as error:
            gaps.append({"sample": label, "code": getattr(error, "code", "sample_source_unavailable"), "reason": str(error)})
    return {"source_id": SAMPLE_SOURCE, "clip": clip, "samples": results, "gaps": gaps}


def sample_snapshot(store, project, view, cut=None):
    with _sample_source(store, project, view) as (sample, definition, latest):
        return _snapshot(sample, definition, latest, cut)


def _compare_sample_refs(sample, definition, latest, references):
    ensure(isinstance(references, list) and len(references) == 2, "both independently verified samples are required", "not_ready")
    for ref in references:
        shape(ref, ("source_id", "project", "spec", "manifest_sha256", "clip"))
        sha256(ref["manifest_sha256"])
    clip = references[0]["clip"]
    ensure(clip == references[1]["clip"], "sample references use different cuts", "evidence_mismatch")
    previously = _snapshot(sample, definition, latest, clip)
    current = _snapshot(sample, definition, latest, None)
    for selection in (previously, current):
        ensure(not selection["gaps"], "sample completion is unavailable or stale", "dependency_unverified")
        expected = [{"source_id": SAMPLE_SOURCE, "project": item["manifest"]["project"], "spec": item["manifest"]["spec"],
                     "manifest_sha256": item["manifest_sha256"], "clip": clip} for item in selection["samples"]]
        ensure(references == expected, "sample scope or exact result versions differ", "stale")
    return current


def verify_sample_refs(store, project, view, references):
    with _sample_source(store, project, view) as (sample, definition, latest):
        return _compare_sample_refs(sample, definition, latest, references)


@contextmanager
def sample_effect_guard(store, project, view, references):
    with _sample_source(store, project, view, for_effect=True) as (sample, definition, latest):
        yield _compare_sample_refs(sample, definition, latest, references)


def sample_status(store, project, view, root_candidate):
    root, _, _, _ = current_root(store, project, view, root_candidate)
    ensure(root["data"]["sample_consumers"], "root candidate has no reviewed sample consumption", "scope")
    return sample_snapshot(store, project, view)


def _artifact_refs(value, project):
    if isinstance(value, dict):
        if value.get("project") == project and isinstance(value.get("sha256"), str) and isinstance(value.get("path"), str):
            yield value["sha256"]
        for item in value.values():
            yield from _artifact_refs(item, project)
    if isinstance(value, list):
        for item in value:
            yield from _artifact_refs(item, project)


def sample_artifact(store, project, view, root_evidence, sample, sha256_value):
    evidence = view.get(root_evidence, "root_evidence")
    which = next((row for row in SAMPLES if sample == row[0]), None)
    ensure(which, "sample does not exist in this scope", "reference")
    label, project_id, spec, count = which
    ref = next((item for item in evidence["data"].get("samples", []) if item["project"] == project_id and item["spec"] == spec), None)
    ensure(ref is not None, "sample is not bound by the root evidence", "reference")
    target = sha256(sha256_value)
    with _sample_source(store, project, view) as (source, definition, latest):
        archived = _snapshot(source, definition, latest, ref["clip"])
        item = next((item for item in archived["samples"] if item["label"] == label), None)
        ensure(item and item["manifest_sha256"] == ref["manifest_sha256"], "exact sample manifest is unavailable", "reference")
        manifest = item["manifest"]
        snapshot_view = scoped_view(source, project_id, spec, ref["clip"]["cut"])
        ids = {manifest[name]["event"] for name in ("requirements", "design", "anchor", "technical_handoff")}
        for name in ("requirements_reviews", "design_reviews", "implementation_reviews"):
            ids.update(row["event"] for row in manifest[name])
        ids.update(row["event"] for row in manifest["anchor"]["consumed_task_done"])
        for case in manifest["ac_rows"]:
            ids.update(case[name]["event"] for name in ("route", "case", "test", "projection") if name in case)
        ensure(any(target in _artifact_refs(snapshot_view.get(ref)["data"], project_id) for ref in ids),
               "artifact is not referenced by the selected frozen sample", "reference")
        return source.artifact(project_id, target)
