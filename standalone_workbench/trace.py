"""Point-in-time acceptance and process views over the existing ledger."""

import base64
import hmac
import json
import re
import sqlite3

from .proj import raw_refs
from .store import LIMIT, Rejected, canonical, digest, ensure, key, text
from .workflow import View


FILTERS = ("stage", "role", "actor", "task")
STAGES = {
    "requirements": "requirements", "route": "design", "design": "design",
    "task_plan": "implementation", "task_done": "implementation",
    "candidate": "implementation", "candidate_projection": "implementation",
    "root_candidate": "implementation", "case": "verification", "test": "verification",
    "root_evidence": "verification", "checkpoint": "recovery", "handoff": "delivery",
    "host_capture": "dispatch", "shared_revision": "implementation",
    "delivery": "delivery", "retrospective": "retrospective",
}
VERSION_KINDS = set(STAGES) - {"host_capture", "checkpoint", "retrospective"}
DESIGN_EXCERPT_LINES = 80
DESIGN_EXCERPT_CHARS = 8000
MARKDOWN_FENCE = re.compile(r"^ {0,3}(~{3,}|\x60{3,})(.*)$")
MARKDOWN_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
QUALITY_HEADING = re.compile(r"质量.{0,8}驱动.{0,16}架构设计|quality[\s\-–—]+driven.*\barchitecture\b", re.IGNORECASE)
MARKDOWN_ID = re.compile(r"[A-Za-z0-9_.-]+")


def _encode(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode(value):
    raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    ensure(_encode(raw) == value, "history cursor uses noncanonical encoding", "reference")
    return raw


def _token(secret, body):
    if secret is None:
        return None
    raw = canonical(body).encode("utf-8")
    return "v1." + _encode(raw) + "." + _encode(hmac.digest(secret, raw, "sha256"))


def _open(secret, token, kind, scope, latest):
    ensure(secret is not None, "this ledger has no authenticated history cursor", "reference")
    ensure(isinstance(token, str) and 0 < len(token) <= 8192, "invalid history cursor")
    try:
        version, payload, signature = token.split(".")
        raw = _decode(payload)
        supplied = _decode(signature)
        ensure(version == "v1" and hmac.compare_digest(supplied, hmac.digest(secret, raw, "sha256")),
               "history cursor cannot be authenticated", "reference")
        body = json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise Rejected("reference", "history cursor cannot be authenticated") from error
    ensure(isinstance(body, dict) and body.get("kind") == kind and body.get("scope") == scope
           and type(body.get("cut")) is int and 0 <= body["cut"] <= latest,
           "history cursor has the wrong scope or cut", "reference")
    return body


def _event_ref(row):
    if row is None:
        return None
    return {"project": row["project"], "spec": row["spec"], "event": row["id"], "version": row["version"]}


def _refs(row, value=None):
    source = row["data"] if value is None else value
    found = {}
    for ref in raw_refs(source):
        if ref["project"] == row["project"]:
            found[(ref["path"], ref["sha256"])] = {**ref, "event": row["id"], "version": row["version"]}
    return list(found.values())[:32]


def _gap(state, reason):
    return {"state": state, "reason": reason, "actor": None, "occurred_at": None}


def _markdown_headings(lines):
    fence = None
    comment = False
    for index, original in enumerate(lines):
        line = original.rstrip("\r\n")
        marker = MARKDOWN_FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
            continue
        if comment or line.lstrip().startswith("<!--"):
            comment = "-->" not in line
            continue
        if marker:
            fence = marker[1]
            continue
        heading = MARKDOWN_HEADING.match(line)
        if heading:
            yield index, len(heading[1]), heading[2]


def _design_section(lines, ac, all_acs):
    headings = list(_markdown_headings(lines))

    def span(heading):
        start, level, title = heading
        end = next((index for index, depth, _ in headings if index > start and depth <= level), len(lines))
        return start, end, title

    quality = [row for row in headings if QUALITY_HEADING.search(row[2])]
    known = set(all_acs) | {ac}
    precise = [row for row in headings if known.intersection(MARKDOWN_ID.findall(row[2])) == {ac}]
    chapter = None
    if len(quality) == 1:
        chapter = span(quality[0])
        within = [item for item in precise if chapter[0] < item[0] < chapter[1]]
        if len(within) == 1:
            return span(within[0]), "该 AC 的明确标题"
    if len(precise) == 1:
        return span(precise[0]), "该 AC 的明确标题"
    if chapter:
        return chapter, "通用质量章节，未定位到该 AC 的独立段落"
    return None, None


def _legacy_design_excerpt(store, row, ac):
    ref = row["data"].get("document")
    if not ref or ref.get("project") != row["project"]:
        return None, "没有登记同项目的冻结设计原件"
    if not ref["path"].casefold().endswith((".md", ".markdown")):
        return None, "冻结设计原件不是可定位的 Markdown"
    try:
        raw = store.blob(row["project"], ref["sha256"])
    except Rejected:
        return None, "没有找到所选设计版本的冻结原件"
    if len(raw) > LIMIT or digest(raw) != ref["sha256"]:
        return None, "冻结设计原件未通过大小或摘要核验"
    try:
        lines = raw.decode("utf-8-sig").splitlines(keepends=True)
    except UnicodeDecodeError:
        return None, "无法解码所选版本的设计原件"
    section, basis = _design_section(lines, ac, row["data"].get("routes", {}))
    if section is None:
        return None, "冻结设计原件中无法可靠定位该 AC 或质量驱动架构设计章节"
    start, end, title = section
    size = 0
    stop = start
    for line in lines[start:min(end, start + DESIGN_EXCERPT_LINES)]:
        size += len(line)
        if size > DESIGN_EXCERPT_CHARS:
            break
        stop += 1
    if stop <= start + 1 or not any(line.strip() for line in lines[start + 1:stop]):
        return None, "定位到的冻结设计章节没有可展示的有界正文"
    return {"原件 SHA-256": ref["sha256"], "段落": title, "行范围": f"{start + 1}–{stop}",
            "定位依据": basis, "原文": "".join(lines[start:stop]), "摘录已截断": stop < end}, None


def _test_state(test):
    if test is None:
        return "not_run"
    body = test["data"]
    if body.get("adopted") is False:
        return "stale"
    if body.get("mode") != "real":
        return "not_run"
    if body.get("phase") == "setup" or body.get("return_to") == "environment":
        return "environment_blocked"
    if body.get("assertion_executed") is not True:
        return "not_run"
    return "passed" if body.get("passed") is True else "assertion_failed"


class _Graph:
    def __init__(self, scope):
        self.scope = scope
        self.nodes = {}
        self.edges = []

    def add(self, kind, title, row=None, *, identity=None, owner=None, state="recorded",
            text=None, rationale=None, values=None, refs=None, gaps=None):
        source = _event_ref(row)
        project, spec, _ = self.scope
        if source is not None:
            project, spec = source["project"], source["spec"]
        node = f"{project}:{spec}:{kind}:{identity or (row['id'] if row else 'missing')}"
        self.nodes[node] = {
            "id": node, "kind": kind, "title": title, "state": state, "project": project, "spec": spec,
            "event": row["id"] if row else None, "version": row["version"] if row else None,
            "owner": owner, "text": text, "rationale": rationale, "values": values or {},
            "refs": _refs(row) if refs is None and row else refs or [], "gaps": gaps or [],
        }
        return node

    def edge(self, start, end, relation):
        if start is None or end is None:
            return
        source, target = self.nodes[start], self.nodes[end]
        edge = {"from": start, "to": end, "relation": relation}
        if (source["project"], source["spec"]) != (target["project"], target["spec"]):
            for name, node in (("from_scope", source), ("to_scope", target)):
                edge[name] = {field: node[field] for field in ("project", "spec", "event", "version")}
        if edge not in self.edges:
            self.edges.append(edge)


class _Trace:
    def __init__(self, store, project, spec, ac, cut, historical, bindings, observations=None):
        self.store = store
        self.project = project
        self.ac = ac
        self.cut = cut
        self.historical = historical
        self.bindings = bindings
        self.observations = observations
        self.scope = [project["id"], spec, ac]
        self.gaps = []
        self.views = {}
        self.view = self._view(project["id"], spec)
        self.requirement = self.view.requirements
        self.criterion = self.view.acs.get(ac)
        ensure(self.criterion is not None, "AC is unavailable at this registered scope and cut", "reference")
        self.route = self.view.route(ac)
        self.design = self.view.design(ac, self.route)
        self.candidate = self.view.candidate(ac, self.design)
        self.case = self.view.case(ac, self.design)
        self.root_candidate = self._root_candidate()
        self.root_evidence = (self.view.last("root_evidence", root_candidate=self.root_candidate["id"])
                              if self.root_candidate else None)
        self.source_view = None
        self.source_candidate = None
        self.source_case = None
        self.source_test = None
        self.source_outcome = None
        self.sample_clip = None
        self.sample_snapshot = None
        self.source_stale = self._source()
        self.test = self._test()

    def _view(self, project, spec):
        identity = (project, spec)
        if identity not in self.views:
            events = self.store.events_at(project, None, self.cut)
            self.views[identity] = View([row for row in events if row["spec"] == spec], events, spec)
        return self.views[identity]

    def _root_candidate(self):
        if self.design is None:
            return None
        candidate = self.view.last("root_candidate", requirements=self.requirement["id"], design=self.design["id"])
        return candidate if candidate and self.ac in candidate["data"].get("coverage", {}) else None

    @staticmethod
    def _exact(view, ref, kind, version=None):
        if ref is None:
            return None
        row = view.index.get(ref)
        return row if row and row["kind"] == kind and (version is None or row["version"] == version) else None

    def _source(self):
        if not self.root_candidate:
            return False
        source = self.root_candidate["data"]["source"]
        self.source_view = self._view(source["project"], source["spec"])
        self.source_candidate = self._exact(self.source_view, source["candidate"], "candidate", source.get("version"))
        if not self.source_candidate:
            self.gaps.append(_gap("dependency_unverified", "the bound source candidate is unavailable at this cut"))
            return True
        data = self.source_candidate["data"]
        design = self.source_view.design(data["ac"])
        approved = self.source_view.candidate(data["ac"], design)
        stale = approved != self.source_candidate or not self.source_view.passed(self.source_candidate)
        if not self.root_evidence:
            return stale
        observed = self.root_evidence["data"]
        pointer = observed["source"]
        if (pointer["project"], pointer["spec"]) != (source["project"], source["spec"]):
            return True
        self.source_case = self._exact(self.source_view, pointer["case"], "case", pointer.get("case_version"))
        self.source_test = self._exact(self.source_view, pointer["test"], "test", pointer.get("test_version"))
        current_case = self.source_view.case(data["ac"], design)
        latest = (self.source_view.last("test", candidate=self.source_candidate["id"], case=current_case["id"])
                  if current_case else None)
        if (not self.source_case or not self.source_test or not latest
                or latest != self.source_test or current_case != self.source_case):
            stale = True
        records = observed.get("records", [])
        self.source_outcome = next((item for item in records if item.get("ac") == self.ac), None)
        return stale

    def _test(self):
        if not (self.candidate and self.case):
            return None
        return self.view.last("test", candidate=self.candidate["id"], case=self.case["id"], mode="real")

    def _pending(self, project, spec):
        values = self.store.pending_at(project, spec, self.cut)
        if self.historical or not self.store.legacy_history(project, spec):
            return values
        known = {row["request_id"] for row in values}
        # Mutable legacy requests are observable only at the live snapshot.
        query = self.store.db.execute("SELECT request_id,payload,context,launched FROM requests"
                                      " WHERE project=? AND result IS NULL", (project,))
        for row in query:
            payload = json.loads(row["payload"])
            if payload.get("spec") == spec and row["request_id"] not in known:
                if row["context"]:
                    context = json.loads(row["context"])
                    payload["data"].update({field: context[field] for field in ("candidate", "case")})
                values.append({"request_id": row["request_id"], "request": payload, "launched": bool(row["launched"])})
        return values

    def _exact_pending(self, source=False):
        candidate, case = ((self.source_candidate, self.source_case) if source else (self.candidate, self.case))
        if not (candidate and case):
            return False
        pair = candidate["id"], case["id"]
        return any(req["action"] == "check" and
                   (req["data"].get("candidate"), req["data"].get("case")) == pair
                   for item in self._pending(candidate["project"], candidate["spec"]) if (req := item["request"]))

    def samples(self, locked_clip=None, fixed=False):
        samples = self.root_evidence["data"].get("samples", []) if self.root_evidence else []
        consumers = self.root_candidate["data"].get("sample_consumers", []) if self.root_candidate else []
        if self.ac not in consumers:
            ensure(locked_clip is None, "sample cursor is outside the selected AC scope", "reference")
            return False
        if fixed and locked_clip is None:
            self.gaps.append(_gap("sample_source_unavailable", "no sample observation belongs to this cursor"))
            return bool(samples)
        if self.historical and locked_clip is None and not samples:
            self.gaps.append(_gap("legacy_history_unavailable", "no historical sample clip was captured"))
            return False
        clip = locked_clip if locked_clip is not None else (samples[0]["clip"] if self.historical and samples else None)
        if not self.bindings:
            self.gaps.append(_gap("sample_source_unavailable", "the registered sample reader is unavailable"))
            return bool(samples)
        try:
            snapshot = self.bindings.sample_snapshot(self.store, self.project, self.view, clip)
            self.sample_clip = snapshot["clip"]
            if clip is not None:
                ensure(self.sample_clip == clip, "sample cursor no longer points to the same observed source", "reference")
        except (Rejected, OSError, sqlite3.Error):
            self.sample_clip = clip
            self.gaps.append(_gap("sample_source_unavailable", "the bound sample observation is unavailable"))
            return bool(samples)
        self.sample_snapshot = snapshot
        self.gaps.extend({**_gap(item["code"], item["reason"]), "sample": item["sample"]}
                         for item in snapshot.get("gaps", []))
        actual = {row["manifest"]["project"]: row["manifest_sha256"] for row in snapshot["samples"] if row.get("manifest")}
        return bool(samples and any(actual.get(row["project"]) != row["manifest_sha256"] for row in samples))

    def _declared_stale(self):
        for view, name, ref in self._shared_refs():
            last = view.last("shared_revision", key=name)
            if last is not None and last["id"] != ref["revision_event"]:
                return True
        return False

    def _shared_refs(self):
        if self.design:
            refs = self.design["data"].get("shared_revisions", {}).get(self.ac, {})
            yield from ((self.view, name, ref) for name, ref in refs.items())
        for row in (self.candidate, self.case, self.root_candidate, self.root_evidence):
            if row is not None:
                yield from ((self.view, name, ref) for name, ref in row["data"].get("shared_revisions", {}).items())
        for row in (self.source_candidate, self.source_case):
            if row is not None:
                yield from ((self.source_view, name, ref) for name, ref in row["data"].get("shared_revisions", {}).items())

    def _related_pending(self, exact, test):
        if not test or self.observations is None:
            return False
        project, spec = test["project"], test["spec"]
        rows = self.store.journal_rows(project, spec, self.cut)
        target = next((row["data"]["effect_scope"] for row in reversed(rows)
                       if row["request_id"] == test["request_id"] and "effect_scope" in row["data"]), None)
        if target is None:
            return False
        for row in self.store.pending_at(project, None, self.cut):
            other, data = row.get("effect_scope"), row["request"]["data"]
            if (other is not None and (data.get("candidate"), data.get("case")) != exact
                    and self.observations._conflicts(target, other)):
                return True
        return False

    def state(self, sample_stale):
        if not (self.route and self.route["data"].get("owner") and
                self.view.passed(self.requirement) and self.view.passed(self.design)):
            return "not_ready"
        if self.candidate and not self.view.passed(self.candidate):
            return "not_ready"
        if self._exact_pending() or self._exact_pending(source=True):
            return "pending"
        test = self.test or self.source_test
        if test and self._related_pending((test["data"]["candidate"], test["data"]["case"]), test):
            self.gaps.append(_gap("related_unknown", "another unresolved execution has a recorded dependency"))
        if self.source_stale or sample_stale or self._declared_stale():
            return "stale"
        if self.root_candidate:
            state = _test_state(self.source_test)
            if self.source_outcome is not None and state in {"passed", "assertion_failed"}:
                return self.source_outcome["outcome"]
            return state
        if not self.test and self.view.select("test", ac=self.ac, mode="real"):
            return "stale"
        return _test_state(self.test)

    def graph(self, state):
        graph = _Graph(self.scope)
        requirement, body = self.requirement, self.criterion
        ac = graph.add("ac", body["title"], requirement, identity=self.ac,
                       owner=requirement["data"].get("author"), state=state, text=body["then"],
                       values={field: body.get(field) for field in ("given", "when", "then", "branch", "related_acs")},
                       refs=_refs(requirement, requirement["data"]["prd"]))
        for name in body["sources"]:
            original = requirement["data"]["sources"].get(name)
            if original:
                source = graph.add("source", name, requirement, identity=name, text=original["path"],
                                   refs=_refs(requirement, original))
                graph.edge(source, ac, "traces_to")
        route_node = ac
        if self.route is not None:
            route = self.route["data"]
            route_node = graph.add("route", "交付路由", self.route, owner=route.get("owner"),
                                   rationale=route.get("reason"), values={name: route.get(name)
                                   for name in ("roles", "dependencies", "checks", "scope_modules")})
            graph.edge(ac, route_node, "routes_to")
        design_node = route_node
        if self.design:
            design = self.design["data"]
            detail = design.get("ac_details", {}).get(self.ac)
            decisions = design.get("ac_decisions", {}).get(self.ac, [])
            values = {"decisions": decisions}
            gaps = []
            if not decisions:
                values["设计理由形态"] = "未结构化"
                excerpt, missing = _legacy_design_excerpt(self.store, self.design, self.ac)
                if excerpt is None:
                    gaps.append(_gap("missing_rationale", missing))
                else:
                    values["旧设计原文"] = excerpt
            design_node = graph.add("design", "设计方案", self.design, owner=design["author"],
                                    state="reviewed" if self.view.passed(self.design) else "not_ready",
                                    text=detail if decisions else None, rationale=detail, values=values, gaps=gaps)
            graph.edge(route_node, design_node, "designed_by")
            for decision in decisions:
                item = graph.add("decision", decision["title"], self.design, identity=decision["id"],
                                 owner=design["author"], text=decision["mechanism"],
                                 rationale=decision["rationale"], values=decision)
                graph.edge(design_node, item, "explained_by")
        candidate = self.candidate or self.root_candidate
        physical = self.source_candidate if self.root_candidate else self._physical_candidate()
        if candidate:
            source = self.source_candidate or physical
            coverage = self.root_candidate["data"]["coverage"][self.ac] if self.root_candidate else {}
            candidate_node = graph.add("candidate", "候选版本", candidate,
                                       owner=candidate["data"].get("author") or (self.route or {"data": {}})["data"].get("owner"),
                                       state=state, rationale=coverage.get("reason"),
                                       values={"sha": source["data"].get("sha") if source else None,
                                                            "source": _event_ref(source) if source != candidate else None,
                                                            "kind": candidate["kind"]})
            graph.edge(design_node, candidate_node, "implemented_by")
            if source and source != candidate:
                source_node = graph.add("source_candidate", "实际源码候选", source,
                                        owner=source["data"].get("author"), values={"sha": source["data"].get("sha")})
                graph.edge(source_node, candidate_node, "supplies")
        else:
            implementation_state = "not_ready" if state == "not_ready" else "not_run"
            reason = ("该截点尚未满足实施门禁，无法核验同版候选"
                      if implementation_state == "not_ready" else "该截点没有可用的同版候选")
            outputs = self.design["data"].get("required_outputs", {}).get(self.ac, {}) if self.design else {}
            candidate_node = graph.add("implementation", "实施与候选", state=implementation_state,
                                       values={"required_outputs": outputs},
                                       gaps=[_gap(implementation_state, reason)])
            graph.edge(design_node, candidate_node, "implemented_by")
        for plan, task, completion in self._tasks(physical):
            data = completion["data"] if completion else {}
            implementation = data.get("implementation") or {}
            task_node = graph.add(
                "task", task["id"], completion or plan, identity=f"{plan['id']}:{task['id']}", owner=task.get("actor"),
                state="completed" if completion else "pending", text=implementation.get("summary"),
                rationale=implementation.get("rationale"), values={"role": task.get("role"), "sha": data.get("sha"),
                "writes": data.get("writes", {}), "locations": implementation.get("locations", []),
                "plan": _event_ref(plan)},
                gaps=[] if implementation.get("rationale") or not completion else [_gap("unknown", "未登记实际实现理由")],
            )
            graph.edge(design_node, task_node, "assigned_to")
            graph.edge(task_node, candidate_node, "implements")
        case = self.case or self.source_case
        case_node = None
        if case:
            recipe = case["data"]["recipe"]
            case_node = graph.add("case", "独立用例", case, owner=case["data"]["author"],
                                  values={name: recipe.get(name) for name in ("id", "mode", "scenario", "entry")})
            graph.edge(candidate_node, case_node, "verified_by")
        test = self.test or self.source_test
        test_node = None
        if test:
            data = test["data"]
            assertion = self.source_outcome or {}
            test_state = _test_state(test)
            if assertion and test_state in {"passed", "assertion_failed"}:
                test_state = assertion["outcome"]
            test_node = graph.add("test", "实测结果", test, state=test_state,
                                  owner=data.get("actor"), text=assertion.get("reason") or data.get("reason"),
                                  values={name: data.get(name) for name in ("phase", "mode", "assertion_executed",
                                          "return_to", "environment", "case_id", "sha", "adopted")} |
                                  {"case_key": assertion.get("case_key"), "observations": assertion.get("observations")})
            graph.edge(case_node or candidate_node, test_node, "observed_as")
        else:
            test_node = graph.add("test", "实测结果", state="not_run", gaps=[_gap("not_run", "缺少同版独立实测")])
            graph.edge(case_node or candidate_node or design_node, test_node, "observed_as")
        if self.root_evidence:
            root_result = graph.add("root_evidence", "候选证据关联", self.root_evidence,
                                    values={"bundle_passed": self.root_evidence["data"].get("bundle_passed"),
                                            "source": _event_ref(self.source_test)})
            graph.edge(test_node, root_result, "bound_by")
            self._sample_nodes(graph, root_result)
        self._delivery_nodes(graph, test_node, candidate, test)
        return {"nodes": list(graph.nodes.values()), "edges": graph.edges, "state": state}

    def _physical_candidate(self):
        if not self.candidate or self.candidate["kind"] != "candidate_projection":
            return self.candidate
        pointer = self.candidate["data"]["source_candidate"]
        event = pointer["event"] if isinstance(pointer, dict) else pointer
        return self._exact(self.view, event, "candidate")

    def _tasks(self, physical):
        view = self.source_view if self.root_candidate else self.view
        if view is None:
            return []
        index = {row["id"]: row for row in view.project_events}
        versions = physical["data"].get("task_versions", {}) if physical else {}
        target = (self.root_candidate["data"]["coverage"][self.ac]["task_done"]
                  if self.root_candidate else None)
        if not physical and not self.root_candidate and self.design:
            plan = view.last("task_plan", ac=self.ac, design=self.design["id"])
            if plan:
                versions = {str(plan["id"]): {task["id"]: (view.last("task_done", plan=plan["id"], task=task["id"])
                            or {}).get("id") for task in plan["data"]["tasks"]}}
        target_ids = {ref["event"] if isinstance(ref, dict) else ref for ref in target} if target is not None else None
        result = []
        for plan_id, done in versions.items():
            plan = index.get(int(plan_id))
            if plan:
                for task in plan["data"]["tasks"]:
                    completion = index.get(done.get(task["id"]))
                    if target_ids is None or completion and completion["id"] in target_ids:
                        result.append((plan, task, completion))
        return result

    def _delivery_nodes(self, graph, test_node, candidate, test):
        deliveries = [row for row in self.view.select("delivery")
                      if candidate is not None and self._delivery_matches(row, candidate, test)]
        if candidate and not deliveries:
            old = self.view.last("handoff", candidate=candidate["id"])
            if old:
                deliveries.append(old)
        if not deliveries:
            item = graph.add("delivery", "交付状态", state="not_run", gaps=[_gap("not_run", "尚无同版交付回执")])
            graph.edge(test_node, item, "delivered_as")
        for row in deliveries[-8:]:
            data = row["data"]
            values = {name: data.get(name) for name in ("mode", "scope", "ready", "manifest_sha256", "effect_key",
                                                       "effect_event", "effect_reused", "target", "production_deployed")}
            delivery_state = "passed" if data.get("ready") is True else "not_ready" if data.get("ready") is False else "recorded"
            item = graph.add("delivery", "交付状态", row, owner=data.get("owner"), state=delivery_state,
                             text=data.get("reason"), values=values, gaps=data.get("gaps", []))
            graph.edge(test_node, item, "delivered_as")
            if data.get("production_deployed") is False and data.get("mode") in {"handoff", "isolated"}:
                production = graph.add("production", "生产部署", row, state="not_applicable",
                                       text="该回执的受控交付范围是隔离验收")
                graph.edge(item, production, "scope")

    def _sample_nodes(self, graph, root_result):
        if not self.sample_snapshot:
            return
        evidence = self.root_evidence
        bound = {item["project"]: item["manifest_sha256"] for item in evidence["data"].get("samples", [])}
        for row in self.sample_snapshot["samples"]:
            manifest = row.get("manifest")
            if not manifest:
                continue
            sample, project = row["label"], manifest["project"]
            matches = bound.get(project) == row["manifest_sha256"]
            refs = []
            if matches:
                for result in manifest["ac_rows"]:
                    for field in ("oracle_sha256", "producer_sha256", "stdout_sha256"):
                        refs.append({"project": project, "spec": manifest["spec"], "sha256": result[field],
                                     "sample": sample, "root_evidence": evidence["id"], "ac": result["ac"], "kind": field})
            item = graph.add("sample", sample, evidence, identity=sample, refs=refs,
                             state="passed" if matches else "stale",
                             values={"source": manifest["source_id"], "project": project, "spec": manifest["spec"],
                                     "manifest_sha256": row["manifest_sha256"], "clip": self.sample_clip,
                                     "ac_rows": manifest["ac_rows"]})
            graph.edge(root_result, item, "consumes")

    def _delivery_matches(self, row, candidate, test):
        data = row["data"]
        manifest = data.get("manifest") or data.get("release_manifest") or {}
        root = data.get("root_candidate") or manifest.get("root_candidate")
        if isinstance(root, dict):
            root = root.get("event")
        if candidate["kind"] == "root_candidate":
            evidence = manifest.get("root_evidence")
            if isinstance(evidence, dict):
                evidence = evidence.get("event")
            return (root == candidate["id"] and self.root_evidence is not None
                    and evidence == self.root_evidence["id"])
        if data.get("candidate") == candidate["id"]:
            return True
        checks = manifest.get("acs") or manifest.get("checks") or data.get("checks") or []
        entries = checks.values() if isinstance(checks, dict) else checks
        for entry in entries:
            if isinstance(entry, dict) and entry.get("ac") == self.ac:
                ref, run = entry.get("candidate"), entry.get("test")
                if isinstance(ref, dict):
                    ref = ref.get("event")
                if isinstance(run, dict):
                    run = run.get("event")
                if ref == candidate["id"] and (test is None or run == test["id"]):
                    return True
        return False

    def relevant(self, row):
        data = row["data"]
        kind = row["kind"]
        if "ac" in data:
            return data["ac"] == self.ac
        if kind == "requirements":
            return any(item["id"] == self.ac for item in data["acs"])
        if kind in {"design", "root_candidate"}:
            return self.ac in data.get("routes", data.get("coverage", {}))
        if kind == "review":
            subject = self.view.index.get(data.get("subject"))
            return bool(subject and self.relevant(subject))
        if kind in {"task_done", "root_evidence", "handoff"}:
            owner = self.view.index.get(data.get("plan") or data.get("root_candidate") or data.get("candidate"))
            return bool(owner and self.relevant(owner))
        if kind == "host_capture":
            direct = self.ac in data.get("ac_ids", []) or self.ac in (data.get("assignment") or {}).get("ac_ids", [])
            intent = self.view.index.get(data.get("intent_event"))
            return direct or bool(intent and intent["id"] < row["id"] and self.relevant(intent))
        if kind == "checkpoint":
            return (data.get("next") or {}).get("ac") == self.ac
        if kind == "delivery":
            candidate = self.candidate or self.root_candidate
            return bool(candidate and self._delivery_matches(row, candidate, self.test or self.source_test))
        if kind == "retrospective":
            delivery = self.view.index.get(data.get("delivery"))
            return bool(delivery and self.relevant(delivery))
        if kind == "shared_revision":
            return any(name == data["key"] and view is self.view for view, name, _ in self._shared_refs())
        return False

    @staticmethod
    def _stage(row):
        if row["kind"] == "review":
            return {"implementation": "implementation", "design": "design", "requirements": "requirements"}.get(
                row["data"].get("stage"), "review")
        return STAGES.get(row["kind"], row["kind"])

    def _process_scope(self, view, events, project, spec):
        rows = self.store.journal_rows(project, spec, self.cut)
        facts = {row["event_id"]: row["seq"] for row in rows if row["event_id"] is not None}
        intents = {row["request_id"]: row["data"] for row in rows if row["phase"] == "reserve"}
        derived = {}
        output = []
        project, spec, ac = self.scope
        included = {row["id"] for row in events}
        for row in events:
            data = row["data"]
            actor = next((data[field] for field in ("actor", "owner", "author", "reviewer") if data.get(field)), None)
            roles = data.get("roles", [])
            role = data.get("role")
            if role is None and row["kind"] == "task_done":
                plan = next((item for item in view.project_events if item["id"] == data.get("plan")), None)
                role = next((item["role"] for item in plan["data"]["tasks"] if item["id"] == data.get("task")), None) if plan else None
            stage = self._stage(row)
            if role is None and row["kind"] in {"requirements", "design", "review", "case", "test"}:
                role = {"requirements": "product", "design": "design", "review": "reviewer", "case": "tester", "test": "tester"}[row["kind"]]
            fact = {"seq": facts.get(row["id"], row["id"]), "project": project, "spec": spec, "ac": ac,
                    "event": row["id"], "version": row["version"], "stage": stage, "role": role, "roles": roles,
                    "actor": actor, "task": data.get("task") or data.get("task_id"), "kind": row["kind"],
                    "recorded_at": row["recorded_at"], "occurred_at": None, "refs": _refs(row),
                    "state": _test_state(row) if row["kind"] == "test" else data.get("state", "recorded")}
            if (row["project"], row["spec"]) != (project, spec):
                fact["origin"] = _event_ref(row)
            derived[row["request_id"]] = fact
            output.append(fact)
        for row in rows:
            if row["phase"] == "event":
                continue
            rid, phase = row["request_id"], row["phase"]
            intent = intents.get(rid, {})
            data = intent.get("data", {})
            ref = data.get("candidate") or data.get("case") or data.get("plan")
            matches = rid in derived or ref in included or view is self.view and data.get("ac") == ac
            if not matches:
                continue
            fact = derived.get(rid, {})
            output.append({"seq": row["seq"], "project": project, "spec": spec, "ac": ac, "request_id": rid,
                           "kind": phase, "stage": fact.get("stage", "verification" if intent.get("action") == "check" else
                                                          STAGES.get(intent.get("kind"), "process")),
                           "actor": fact.get("actor") or data.get("actor"), "role": fact.get("role"),
                           "roles": fact.get("roles", []), "task": fact.get("task") or data.get("task"),
                           "recorded_at": row["recorded_at"], "occurred_at": None, "refs": fact.get("refs", []),
                           "state": ("passed" if row["data"].get("ok") is True else "failed") if phase == "finish" else phase,
                           "result_code": row["data"].get("code"), "result": row["data"].get("event"),
                           **({"origin": fact["origin"]} if "origin" in fact else {})})
        return output

    def process(self, filters, position, limit):
        project, spec, _ = self.scope
        output = self._process_scope(self.view, [row for row in self.view.events if self.relevant(row)], project, spec)
        if self.source_view and self.source_candidate:
            source = self.source_candidate
            covered = {row["id"]: row for row in (source, self.source_case, self.source_test) if row is not None}
            for plan, _, completion in self._tasks(source):
                covered[plan["id"]] = plan
                if completion:
                    covered[completion["id"]] = completion
            covered.update({row["id"]: row for row in self.source_view.select("review", subject=source["id"])})
            # A consumed predecessor may live in a different Spec of the same enrolled Git root.
            for source_spec in sorted({row["spec"] for row in covered.values()}):
                rows = [row for row in covered.values() if row["spec"] == source_spec]
                output.extend(self._process_scope(self._view(source["project"], source_spec), rows,
                                                  source["project"], source_spec))
        matching = sorted((row for row in output if row["seq"] > position and all(
            value == row.get(name) or name == "role" and value in row.get("roles", [])
            for name, value in filters.items())), key=lambda row: row["seq"])
        for item in matching:
            if filters.get("role") in item["roles"]:
                item["role"] = filters["role"]
        return matching[:limit], len(matching) > limit

    def option(self, at, current):
        candidate = self.root_candidate or self.candidate
        parts = {"requirements": _event_ref(self.requirement), "design": _event_ref(self.design),
                 "candidate": _event_ref(candidate), "case": _event_ref(self.case or self.source_case),
                 "source": _event_ref(self.source_candidate), "test": _event_ref(self.test or self.source_test)}
        labels = [f"{title} {parts[name]['event']}" for name, title in
                  (("requirements", "需求"), ("design", "设计"), ("candidate", "候选"), ("case", "用例"), ("test", "实测"))
                  if parts[name] is not None]
        return {"at": at, "label": " · ".join(labels), "current": current, **parts}


def read(store, project, payload, bindings=None, observations=None):
    """Read an AC, its process and history at a single authenticated observation point."""
    spec, ac = payload["spec"], key(payload["ac"], "AC")
    scope = [project["id"], spec, ac]
    limit = payload.get("limit", 40)
    ensure(type(limit) is int and 1 <= limit <= 100, "trace limit must be between 1 and 100")
    filters = {name: text(payload[name], name) for name in FILTERS if name in payload}
    secret, latest = store.cursor_key(), store.journal_cut()
    at = payload.get("at")
    process_cursor = (_open(secret, payload["after"], "process", scope, latest) if "after" in payload else None)
    version_cursor = (_open(secret, payload["versions_after"], "versions", scope, latest)
                      if "versions_after" in payload else None)
    requested = None
    if at is not None:
        if type(at) is int:
            requested = {"cut": store.event_cut(project["id"], spec, at), "historical": True, "sample_clip": None}
        else:
            requested = _open(secret, at, "cut", scope, latest)
    anchor = process_cursor or version_cursor or requested or {"cut": latest, "historical": False}
    for cursor in (process_cursor, version_cursor):
        if cursor:
            ensure(cursor["cut"] == anchor["cut"] and cursor["historical"] == anchor["historical"]
                   and cursor.get("sample_clip") == anchor.get("sample_clip")
                   and cursor["filters"] == filters and cursor["limit"] == limit,
                   "cursor conflicts with selected cut, filters or limit", "reference")
    if requested:
        ensure(requested["cut"] == anchor["cut"], "cursor conflicts with selected cut", "reference")
        if isinstance(at, str) and (process_cursor or version_cursor):
            ensure(requested.get("sample_clip") == anchor.get("sample_clip"), "cursor conflicts with sample cut", "reference")
    selected = _Trace(store, project, spec, ac, anchor["cut"], anchor["historical"], bindings, observations)
    if store.legacy_history(project["id"], spec, selected.cut if selected.historical else None):
        selected.gaps.append(_gap("legacy_history_unavailable", "旧账本未捕获当时的请求状态"))
    sample_stale = selected.samples(anchor.get("sample_clip"), fixed=bool(process_cursor or version_cursor or isinstance(at, str)))
    state = selected.state(sample_stale)
    if not any(row["kind"] == "host_capture" and selected.relevant(row) for row in selected.view.events):
        selected.gaps.append(_gap("unknown", "未登记与该 AC 有确切关系的宿主观察"))
    cut_data = {"scope": scope, "cut": selected.cut, "historical": selected.historical,
                "sample_clip": selected.sample_clip}
    selected_at = at if type(at) is int else _token(secret, {**cut_data, "kind": "cut", "historical": True})
    current = selected.option(selected_at, not selected.historical)
    process, more = selected.process(filters, process_cursor["position"] if process_cursor else 0, limit)
    page = {"limit": limit}
    cursor_data = {**cut_data, "filters": filters, "limit": limit}
    if more and secret is not None:
        page["after"] = _token(secret, {**cursor_data, "kind": "process", "position": process[-1]["seq"]})
    if more and secret is None:
        selected.gaps.append(_gap("legacy_history_unavailable", "旧账本没有分页认证信息"))
    versions = {"selected": current, "items": [] if version_cursor else [current]}
    before = version_cursor["position"] if version_cursor else selected.cut
    seen = {selected.cut}
    previous_identity = [current[name] for name in ("requirements", "design", "candidate", "case", "source", "test")]
    for row in reversed(selected.view.events):
        if row["kind"] not in VERSION_KINDS and row["kind"] != "review" or not selected.relevant(row):
            continue
        cut = store.event_cut(project["id"], spec, row["id"])
        if cut >= before or cut in seen:
            continue
        seen.add(cut)
        historic = _Trace(store, project, spec, ac, cut, True, bindings)
        option = historic.option(row["id"], False)
        identity = [option[name] for name in ("requirements", "design", "candidate", "case", "source", "test")]
        if identity == previous_identity:
            continue
        if len(versions["items"]) == 20:
            if secret is not None:
                versions["after"] = _token(secret, {**cursor_data, "kind": "versions", "position": last_position})
            break
        versions["items"].append(option)
        previous_identity, last_position = identity, cut
    return {"scope": {"project": scope[0], "spec": spec, "ac": ac, "at": selected_at,
                      "cut": selected.cut, "sample_clip": selected.sample_clip, "historical": selected.historical},
            "graph": selected.graph(state), "process": process, "paging": page,
            "coverage": {"state": state, "gaps": selected.gaps}, "versions": versions}
