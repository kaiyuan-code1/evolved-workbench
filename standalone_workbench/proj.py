"""Read-only projection of the standalone delivery log."""

from bisect import bisect_left
from collections import defaultdict
from datetime import datetime

from . import feature_history
from .store import ensure, key, sha256
from .workflow import View


DOCUMENT_LABELS = {
    "requirements": "需求", "route": "路由", "design": "设计", "review": "评审报告",
    "case": "测试用例", "task_plan": "任务计划", "task_done": "任务交付",
    "candidate": "候选", "handoff": "实现交接", "test": "验收记录",
}


def project_label(project, display_name=None):
    label = {name: project[name] for name in ("id", "code", "name")}
    if display_name is not None:
        label["display_name"] = display_name
    return label


def feature_key(identity):
    return ":".join(identity) if identity is not None else None


def criteria(acs):
    return {ac["id"]: (*tuple(ac[name] for name in ("title", "given", "when", "then")),
                       ac.get("branch", "main"), tuple(ac.get("related_acs", []))) for ac in acs}


def raw_refs(value):
    if isinstance(value, dict):
        if value.keys() == {"project", "path", "sha256"}:
            yield value
        else:
            for item in value.values():
                yield from raw_refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from raw_refs(item)


def refs(row, label, iteration, value=None):
    return [{"label": label, "sha256": ref["sha256"], "event": row["id"],
             "iteration": iteration, "path": ref["path"]}
            for ref in raw_refs(row["data"] if value is None else value) if ref["project"] == row["project"]]


def document_refs(row, iteration):
    label = DOCUMENT_LABELS.get(row["kind"], row["kind"])
    if row["data"].get("ac"):
        label += " · " + row["data"]["ac"]
    seen = set()
    for ref in refs(row, label, iteration):
        identity = (ref["path"], ref["sha256"])
        if identity not in seen:
            seen.add(identity)
            yield {**ref, "kind": row["kind"]}


def prototype(row, item, iteration):
    value = item.get("prototype")
    if value is None:
        return None
    image = row["data"]["sources"].get(value.get("source"))
    return {"location": value.get("location"),
            "image": refs(row, "原型位置截图", iteration, image)[0] if image else None}


def timestamp(value):
    try:
        result = datetime.fromisoformat(value)
        return result if result.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def test_summary(row, iteration):
    if row is None:
        return None
    body = row["data"]
    image = body.get("screenshot")
    return {name: body[name] for name in ("ac", "candidate", "case", "case_id", "sha", "mode",
                                        "passed", "return_to", "assertion_executed", "reason")} | {
        "event": row["id"], "recorded_at": row["recorded_at"], "spec": row["spec"],
        "refs": refs(row, "测试原件", iteration),
        "screenshot": refs(row, "验收截图", iteration, image)[0] if image else None,
    }


class Timeline:
    def __init__(self, store, project, display_name=None):
        self.project = project_label(project, display_name)
        self.events = store.events(project["id"])
        self.ids = [event["id"] for event in self.events]
        self.index = {event["id"]: event for event in self.events}
        self.iterations = [event for event in self.events if event["kind"] == "requirements"]
        self.iteration_ids = [event["id"] for event in self.iterations]
        self.spec_requirements = defaultdict(list)
        for item in self.iterations:
            self.spec_requirements[item["spec"]].append(item["id"])
        self.requests = store.requests(project["id"])
        self.views = {}

    def selection(self, requested):
        if requested is None:
            return (self.iteration_ids[-1] if self.iteration_ids else None), None
        index = bisect_left(self.iteration_ids, requested)
        ensure(index < len(self.iteration_ids) and self.iteration_ids[index] == requested,
               "iteration is not registered for this project", "reference")
        return requested, self.iteration_ids[index + 1] if index + 1 < len(self.iteration_ids) else None

    def before(self, end):
        return self.events if end is None else self.events[:bisect_left(self.ids, end)]

    def interval_end(self, item, end):
        own = self.spec_requirements[item["spec"]]
        next_position = bisect_left(own, item["id"] + 1)
        following = own[next_position] if next_position < len(own) else None
        return min(end, following) if end is not None and following is not None else end or following

    def pending(self, spec, end):
        boundary = timestamp(self.index[end]["recorded_at"]) if end is not None else None
        result = []
        for row in self.requests:
            request = row["payload"]
            if request.get("spec") != spec or request["action"] != "check":
                continue
            if end is None:
                if row["result"] is not None:
                    continue
                known = True
            else:
                start, complete = timestamp(row["recorded_at"]), timestamp(row["completed_at"])
                if start and boundary and start > boundary:
                    continue
                if complete and boundary and complete < boundary:
                    continue
                known = bool(start and boundary and start < boundary)
            data = request["data"]
            result.append({"candidate": data.get("candidate"), "case": data.get("case"),
                           "request_id": row["request_id"] if known else None,
                           "recorded_at": row["recorded_at"] if known else None})
        return result

    def view(self, spec, end):
        marker = (spec, end)
        if marker not in self.views:
            events = self.before(end)
            pending = self.pending(spec, end)
            view = View([item for item in events if item["spec"] == spec], events, spec)
            snapshot = view.current(pending)
            by_ac = {item["id"]: item for item in snapshot["acs"]} if snapshot else {}
            self.views[marker] = view, by_ac, pending
        return self.views[marker]

    def artifact(self, store, digest, iteration):
        _, end = self.selection(iteration)
        digest = sha256(digest)
        ensure(any(ref["project"] == self.project["id"] and ref["sha256"] == digest
                   for row in self.before(end) for ref in raw_refs(row["data"])),
               "artifact is not registered in this project snapshot", "reference")
        return {**store.artifact(self.project["id"], digest), "iteration": iteration}

    def documents(self, selected, end, after=False):
        spec = self.index[selected]["spec"]
        if after:
            rows = self.events[bisect_left(self.ids, end):] if end is not None else ()
        else:
            rows = self.before(end)
        return {"project": self.project["id"], "spec": spec, "iteration": selected, "after": after,
                "refs": [ref for row in rows if row["spec"] == spec for ref in document_refs(row, selected)]}

    def document(self, store, selected, event, digest, after):
        _, end = self.selection(selected)
        spec = self.index[selected]["spec"]
        row = self.index.get(event)
        digest = sha256(digest)
        in_range = (end is not None and event >= end) if after else (end is None or event < end)
        ensure(row and row["spec"] == spec and in_range and
               any(ref["sha256"] == digest for ref in document_refs(row, selected)),
               "document is outside the selected Spec and cutoff", "reference")
        return {**store.artifact(self.project["id"], digest), "iteration": selected,
                "spec": spec, "event": event, "after": after}

    def received(self, spec=None, candidate=None, case=None):
        if spec is not None:
            key(spec, "spec")
            ensure(spec in self.spec_requirements, "spec is not registered for this project", "reference")
        chosen = []
        for event_id, kind in ((candidate, "candidate"), (case, "case")):
            if event_id is not None:
                row = self.index.get(event_id)
                ensure(row and row["kind"] == kind and (spec is None or row["spec"] == spec),
                       "candidate or case is outside the selected project or Spec", "reference")
                chosen.append(row)
        if len(chosen) == 2:
            left, right = chosen
            ensure(left["spec"] == right["spec"] and all(left["data"][field] == right["data"][field]
                   for field in ("design", "ac")), "candidate and case do not match", "reference")
        result = []
        for row in reversed(self.events):
            if row["kind"] != "test" or spec is not None and row["spec"] != spec:
                continue
            body = row["data"]
            if (candidate is not None and body["candidate"] != candidate
                    or case is not None and body["case"] != case):
                continue
            earliest = max(body["candidate"], body["case"])
            cutoffs = self.iteration_ids[bisect_left(self.iteration_ids, earliest + 1):
                                         bisect_left(self.iteration_ids, row["id"] + 1)]
            for end in cutoffs:
                view, _, _ = self.view(row["spec"], end)
                ac = body["ac"]
                if ac not in view.acs:
                    continue
                design = view.design(ac)
                old_candidate, old_case = view.candidate(ac, design), view.case(ac, design, body["mode"])
                if (old_candidate and old_case and old_candidate["id"] == body["candidate"]
                        and old_case["id"] == body["case"]):
                    iteration = self.iteration_ids[bisect_left(self.iteration_ids, end) - 1]
                    result.append({**test_summary(row, None), "iteration": iteration})
                    break
        return {"project": self.project, "results": result}

    def iteration_detail(self, selected, eligible):
        if selected is None:
            return None
        revision = self.index[selected]
        spec = revision["spec"]
        reviews = []
        for row in eligible:
            if row["kind"] != "review" or row["spec"] != spec:
                continue
            body = row["data"]
            subject = self.index[body["subject"]]
            definition = subject
            if definition["kind"] == "candidate":
                definition = self.index[definition["data"]["design"]]
            if definition["kind"] == "design":
                definition = self.index[definition["data"]["requirements"]]
            reviews.append({
                "event": row["id"], "requirements": definition["id"],
                "subject": subject["id"], "subject_version": subject["version"],
                **{field: body[field] for field in ("stage", "reviewer", "round", "conclusion")},
                "refs": refs(row, "评审报告", selected, body["report"]),
            })
        return {
            "spec": spec, "requirements": selected, "version": revision["version"],
            "title": revision["data"]["title"],
            "prd": refs(revision, "PRD", selected, revision["data"]["prd"]),
            "reviews": reviews,
        }

    def tree(self, requested):
        selected, end = self.selection(requested)
        eligible = self.before(end)
        chains = defaultdict(list)
        for identity, parent, event, feature in feature_history.definitions(eligible):
            chains[identity].append((parent, event, feature))
        nodes = []
        retired = feature_history.retired(eligible)
        for stable, chain in chains.items():
            if stable in retired:
                continue
            parent, row, feature = chain[-1]
            bound = self.interval_end(row, end)
            view, states, pending = self.view(row["spec"], bound)
            acs = [describe_ac(view, states[ac], pending, selected, bound is None)
                   for ac, data in view.acs.items() if feature["id"] in data["features"]]
            previous = None
            change = "new"
            if len(chain) > 1:
                old_parent, earlier, old_feature = chain[-2]
                old_view, old_states, _ = self.view(earlier["spec"], self.interval_end(earlier, row["id"]))
                old_acs = []
                for ac, data in old_view.acs.items():
                    if old_feature["id"] not in data["features"]:
                        continue
                    candidate = old_view.index.get(old_states[ac]["candidate"])
                    old_acs.append({name: data[name] for name in ("id", "title", "given", "when", "then")} |
                                   {"candidate_sha": candidate["data"]["sha"] if candidate else None,
                                    "branch": data.get("branch", "main"), "related_acs": data.get("related_acs", [])})
                previous = {"requirements": earlier["id"], "iteration": earlier["id"], "title": old_feature["title"],
                            "change": old_feature["change"], "acs": old_acs}
                change = feature["change"]
                if change == "new":
                    # Legacy/manual requests can redeclare the same parent to attach a child.
                    changed = (parent, feature["title"], feature["branch"], criteria(acs)) != (
                        old_parent, old_feature["title"], old_feature["branch"], criteria(old_acs))
                    change = "requirements" if changed else "retained"
            nodes.append({"key": feature_key(stable), "parent": feature_key(parent), "spec": row["spec"],
                          "local_id": feature["id"], "requirements": row["id"], "iteration": row["id"],
                          "title": feature["title"], "branch": feature["branch"], "change": change,
                          "recorded_change": feature["change"],
                          "previous": previous, "acs": acs, "prototype": prototype(row, feature, selected)})
        cutoff = {"event": eligible[-1]["id"], "recorded_at": eligible[-1]["recorded_at"]} if eligible else None
        iterations = [{"id": row["id"], "spec": row["spec"], "label": row["data"]["iteration"]}
                      for row in self.iterations]
        documents = self.documents(selected, end) if selected is not None else None
        if documents is not None:
            documents["has_cutoff"] = end is not None
        return {"project": self.project, "iterations": iterations, "selected": selected, "cutoff": cutoff,
                "nodes": nodes, "iteration_detail": self.iteration_detail(selected, eligible), "documents": documents}


def review_refs(view, subject, iteration):
    return [ref for row in view.select("review", subject=subject["id"])
            for ref in refs(row, "独立评审", iteration)]


def task_rows(view, ac, design, candidate):
    if not design:
        return []
    index = {row["id"]: row for row in view.project_events}
    primary = view.last("task_plan", ac=ac, design=design["id"])
    versions = candidate["data"].get("task_versions", {}) if candidate else {}
    if not versions and primary:
        versions = {str(primary["id"]): {}}
    result = []
    for plan_id, done in versions.items():
        plan = index[int(plan_id)]
        for task in plan["data"]["tasks"]:
            completion = index.get(done.get(task["id"]))
            if completion is None and not candidate:
                completion = view.last("task_done", plan=plan["id"], task=task["id"])
            observed = None if completion is None else {
                "event": completion["id"], "sha": completion["data"]["sha"],
                "consumed": completion["data"]["consumed"],
            }
            result.append({**task, "plan": plan["id"], "spec": plan["spec"], "completed": observed})
    return result


def describe_ac(view, current, pending, iteration, live):
    ac = current["id"]
    data = view.acs[ac]
    requirement = view.requirements
    route, design, candidate, case, test = (view.index.get(current[field])
                                              for field in ("route", "design", "candidate", "case", "test"))
    stub_case = view.case(ac, design, "stub")
    stub = view.last("test", candidate=candidate["id"], case=stub_case["id"]) if candidate and stub_case else None
    originals = {stage: [] for stage in ("requirements", "design", "cases", "implementation", "verification")}
    originals["requirements"] = refs(requirement, "需求文档", iteration, requirement["data"]["prd"])
    for name in data["sources"]:
        originals["requirements"].extend(refs(requirement, f"来源 · {name}", iteration,
                                               requirement["data"]["sources"][name]))
    originals["requirements"].extend(review_refs(view, requirement, iteration))
    if route:
        originals["design"].extend(refs(route, "路由配置", iteration))
    if design:
        originals["design"].extend(refs(design, "设计文档", iteration))
        originals["design"].extend(review_refs(view, design, iteration))
    cases = []
    for planned in (case, stub_case):
        if planned:
            body = planned["data"]
            recipe = body["recipe"]
            cases.append({name: recipe[name] for name in ("id", "mode", "entry")} |
                         {"event": planned["id"], "author": body["author"], "version": planned["version"],
                          "scenario": recipe.get("scenario")})
            originals["cases"].extend(refs(planned, f"用例 · {recipe['mode']}", iteration))
    if candidate:
        originals["implementation"].extend(review_refs(view, candidate, iteration))
    test, stub = test_summary(test, iteration), test_summary(stub, iteration)
    history = []
    for result in view.select("test", ac=ac):
        tested = view.index[result["data"]["candidate"]]
        tested_design = view.index[tested["data"]["design"]]
        if tested_design["data"]["requirements"] == requirement["id"]:
            history.append(test_summary(result, iteration))
    originals["verification"] = [ref for value in (test, stub) if value for ref in value["refs"]]
    handoff = view.last("handoff", candidate=candidate["id"]) if candidate else None
    if handoff:
        saved = handoff["data"]
        captured = next((row["id"] for row in reversed(view.select("case", ac=ac, mode="real",
                                                                   design=candidate["data"]["design"]))
                         if row["id"] < handoff["id"]), None)
        handoff = {"project": requirement["project"], "spec": requirement["spec"], "handoff": handoff["id"],
                   "candidate": candidate["id"], "case": captured, "sha": candidate["data"]["sha"],
                   "entry": candidate["data"]["test_entry"], "worktree": saved["worktree"],
                   "owner": saved["owner"], "next": saved["next"], "current": live and captured == current["case"],
                   "branch": saved["git_snapshot"]["branch"], "base": saved["base"]}
    route_value = None if route is None else {
        "event": route["id"], **{key: route["data"][key] for key in ("owner", "roles", "dependencies", "checks")},
    }
    design_value = None if design is None else {
        "event": design["id"], "author": design["data"]["author"], "reviewed": view.passed(design),
        "required_outputs": design["data"].get("required_outputs", {}).get(ac),
        "detail": design["data"].get("ac_details", {}).get(ac),
    }
    candidate_value = None if candidate is None else {
        "event": candidate["id"], **{key: candidate["data"][key] for key in ("sha", "author", "test_entry")},
        "reviewed": view.passed(candidate), "contributors": candidate["data"].get("contributors", []),
    }
    pair = (current["candidate"], current["case"])
    attempts = [item for item in pending if all(pair) and (item["candidate"], item["case"]) == pair]
    return {name: data[name] for name in ("id", "title", "given", "when", "then")} | {
        "branch": data.get("branch", "main"), "related_acs": data.get("related_acs", []),
        "state": current["state"], "stale": current["stale"], "stub": stub, "refs": originals, "handoff": handoff,
        "route": route_value, "design": design_value, "cases": cases, "candidate": candidate_value,
        "prototype": prototype(requirement, data, iteration),
        "tasks": task_rows(view, ac, design, candidate), "test": test, "history": history, "pending": attempts,
    }
