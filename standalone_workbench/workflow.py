"""Delivery transitions and the current view derived from immutable records."""

from pathlib import Path, PurePosixPath

from . import bindings, feature_history, flow, gitops, observations, review_quality
from .store import Rejected, choices, ensure, event_id, key, raster_extension, relative, shape, text, unique
from .wire import decode_json


SIZES = {"small": 1, "medium": 2, "large": 3}
REVIEW_STAGES = {"requirements": "requirements", "design": "design", "candidate": "implementation"}
BRANCHES = ("main", "exception", "resource", "performance")


class View:
    def __init__(self, events, project_events=None, spec=None):
        self.events = events
        self.index = {row["id"]: row for row in events}
        self.requirements = self.last("requirements")
        self.acs = {row["id"]: row for row in self.requirements["data"]["acs"]} if self.requirements else {}
        self.project_events = events if project_events is None else project_events
        self.spec = spec if spec is not None else (events[0]["spec"] if events else None)
        self._plans = None

    def select(self, kind, **fields):
        return [row for row in self.events if row["kind"] == kind
                and all(row["data"].get(name) == value for name, value in fields.items())]

    def last(self, kind, **fields):
        return next((row for row in reversed(self.events) if row["kind"] == kind
                     and all(row["data"].get(name) == value for name, value in fields.items())), None)

    def get(self, ref, kind=None):
        row = self.index.get(event_id(ref))
        ensure(row is not None and (kind is None or row["kind"] == kind),
               f"event {ref} has the wrong kind or scope", "reference")
        return row

    def ac(self, value):
        ac = key(value, "AC")
        ensure(ac in self.acs, f"AC {ac} is missing from the current requirement", "reference")
        return ac

    def route(self, ac):
        return self.last("route", requirements=self.requirements["id"], ac=ac)

    def design(self, ac, route=None):
        route = route or self.route(ac)
        if route is not None:
            return next((row for row in reversed(self.select("design", requirements=self.requirements["id"]))
                         if row["data"]["routes"].get(ac) == route["id"]), None)
        return None

    def candidate(self, ac, design):
        row = self.last("candidate", design=design["id"], ac=ac) if design else None
        if design:
            group_id, group = flow.group_for(design, ac)
            if group and ac != group["anchor"]:
                projection = self.last("candidate_projection", design=design["id"], ac=ac, group=group_id)
                anchor = self.candidate(group["anchor"], design)
                if (projection and anchor and self.passed(anchor)
                        and projection["data"]["source_candidate"] == {"event": anchor["id"], "version": anchor["version"]}):
                    return projection
                return None
        if row and flow.configured(self):
            if self._plans is None:
                self._plans = flow.plans_from_events(self.project_events)
            try:
                versions = flow.plan_versions(self._plans, row["data"], row["spec"])
            except Rejected:
                return None
            if versions != row["data"]["task_versions"]:
                return None
        if row:
            try:
                if row["data"].get("shared_revisions", {}) != flow.original_versions(self, ac):
                    return None
            except Rejected:
                return None
        return row

    def case(self, ac, design, mode="real"):
        return self.last("case", design=design["id"], ac=ac, mode=mode) if design else None

    def passed(self, subject):
        if subject is None:
            return False
        if subject["kind"] == "candidate_projection":
            source = subject["data"]["source_candidate"]
            anchor = self.get(source["event"], "candidate")
            return anchor["version"] == source["version"] and self.passed(anchor)
        reviews = self.select("review", subject=subject["id"])
        return (len(reviews) == SIZES[self.requirements["data"]["size"]]
                and all(row["data"]["conclusion"] == "passed" for row in reviews))

    def current(self, pending=()):
        if self.requirements is None:
            return None
        result = []
        for ac in self.acs:
            route = self.route(ac)
            design = self.design(ac, route)
            candidate = self.candidate(ac, design)
            case = self.case(ac, design)
            test = self.last("test", candidate=candidate["id"], case=case["id"]) if candidate and case else None
            current_ids = {
                name: row["id"] if row else None for name, row in
                (("route", route), ("design", design), ("candidate", candidate), ("case", case), ("test", test))
            }
            if not self.passed(self.requirements):
                state = "pending_review"
            elif not route or not route["data"]["owner"]:
                state = "missing_owner"
            elif not self.passed(design) or candidate and not self.passed(candidate):
                state = "pending_review"
            elif not case:
                state = "missing_case"
            elif not candidate:
                state = "pending_test"
            elif any((row.get("candidate"), row.get("case")) == (candidate["id"], case["id"]) for row in pending):
                state = "unknown"
            else:
                state = ("pending_test" if test is None or test["data"].get("adopted") is False
                         else "passed" if test["data"]["passed"] else "failed")
            stale = ((test is None or test["data"].get("adopted") is False)
                     and bool(self.select("test", ac=ac, mode="real")))
            result.append({"id": ac, **current_ids, "state": state, "stale": stale})
        return {"spec": self.requirements["spec"], "requirements": self.requirements["id"], "acs": result}


def rows(value, label):
    ensure(isinstance(value, list) and 0 < len(value) <= 256, f"nonempty {label} rows required")
    by_id = {}
    for row in value:
        ensure(isinstance(row, dict), f"{label} row must be an object")
        identity = key(row.get("id"), label)
        ensure(identity not in by_id, f"duplicate {label} {identity}")
        by_id[identity] = row
    return by_id


def prototype(store, project, item, sources):
    if "prototype" not in item:
        return
    value = item["prototype"]
    shape(value, (), ("location", "source"))
    ensure(value, "prototype requires a location or screenshot")
    if "location" in value:
        value["location"] = text(value["location"], "prototype location")
    if "source" in value:
        name = key(value["source"], "prototype source")
        ensure(name in sources and name in item.get("sources", sources), "prototype source is not linked", "reference")
        ensure(raster_extension(store.blob(project["id"], sources[name]["sha256"])),
               "prototype screenshot must be a decodable PNG or JPEG (see requirements-images.txt)", "artifact")


def requirements(store, project, view, data):
    shape(data, ("author", "title", "iteration", "size", "prd", "sources", "features", "items", "acs"),
          ("provenance", "delivery", "supersedes_features", "review_plan"))
    for name in ("author", "title", "iteration"):
        data[name] = text(data[name], name)
    choices(data["size"], SIZES, "review size")
    ensure(not view.requirements or view.requirements["data"]["size"] == data["size"],
           "review size is fixed for this spec", "budget")
    delivery = choices(data.get("delivery", "manual"), ("manual", "configured"), "delivery profile")
    ensure(not view.requirements or view.requirements["data"].get("delivery", "manual") == delivery,
           "delivery profile is fixed for this spec", "profile")
    store.freeze(project, data["prd"])
    if "provenance" in data:
        store.freeze(project, data["provenance"])
    sources = data["sources"]
    ensure(isinstance(sources, dict) and 0 < len(sources) <= 256, "source references required")
    for name, ref in sources.items():
        key(name, "source")
        store.freeze(project, ref)
    features = rows(data["features"], "feature")
    for node in features.values():
        shape(node, ("id", "title", "parent", "branch", "change"), ("continues", "prototype"))
        text(node["title"], "feature title")
        prototype(store, project, node, sources)
        choices(node["branch"], BRANCHES, "feature branch")
        choices(node["change"], ("new", "requirements", "optimization"), "feature change")
        parent = node["parent"]
        ensure(parent is None or key(parent, "parent feature") in features, "feature parent is missing", "reference")
    for feature in features:
        visited = set()
        node = feature
        while node is not None:
            ensure(node not in visited, "feature tree contains a cycle", "reference")
            visited.add(node)
            node = features[node]["parent"]
    acs = rows(data["acs"], "AC")
    for ac in acs.values():
        shape(ac, ("id", "title", "features", "sources", "given", "when", "then"),
              ("prototype", "branch", "related_acs"))
        choices(ac.get("branch", "main"), BRANCHES, "AC branch")
        for name in ("title", "given", "when", "then"):
            text(ac[name], name)
        ensure(set(unique(ac["features"], "AC feature")) <= features.keys(), "AC feature is missing", "reference")
        ensure(set(unique(ac["sources"], "AC source")) <= sources.keys(), "AC source is missing", "reference")
        prototype(store, project, ac, sources)
    for ac in acs.values():
        if ac.get("branch", "main") != "exception":
            ensure("related_acs" not in ac, "only exception ACs can declare related_acs", "trace")
            continue
        related = unique(ac.get("related_acs"), "related normal AC")
        coverage = set()
        for target in related:
            ensure(target != ac["id"] and target in acs and acs[target].get("branch", "main") == "main",
                   f"exception AC {ac['id']} needs a different current normal AC", "trace")
            shared = set(ac["features"]).intersection(acs[target]["features"])
            ensure(shared, f"exception AC {ac['id']} relates to an unrelated feature", "trace")
            coverage.update(shared)
        ensure(set(ac["features"]) <= coverage, f"exception AC {ac['id']} has unrelated features", "trace")
    linked = {ac: [] for ac in acs}
    for item in rows(data["items"], "requirement").values():
        shape(item, ("id", "source", "features", "acs", "status"), ("reason", "branch"))
        if "branch" in item:
            choices(item["branch"], BRANCHES, "requirement branch")
        ensure(key(item["source"], "requirement source") in sources, "requirement source is missing", "reference")
        status = choices(item["status"], ("accepted", "pending", "excluded"), "requirement status")
        feature_ids = set(unique(item["features"], "requirement feature", empty=status != "accepted"))
        ac_ids = unique(item["acs"], "requirement AC", empty=status != "accepted")
        ensure(feature_ids <= features.keys() and set(ac_ids) <= acs.keys(),
               f"requirement {item['id']} has an unresolved relation", "reference")
        if status != "accepted":
            text(item.get("reason"), "reason for unresolved or excluded requirement")
            continue
        coverage = set()
        for ac in ac_ids:
            shared = feature_ids.intersection(acs[ac]["features"])
            ensure(shared, f"requirement {item['id']} links AC {ac} through an unrelated feature", "trace")
            if "branch" in item:
                ensure(acs[ac].get("branch", "main") == item["branch"],
                       f"requirement {item['id']} branch does not match AC {ac}", "trace")
            coverage.update(shared)
            linked[ac].append(item)
        ensure(feature_ids <= coverage, f"requirement {item['id']} has uncovered features", "trace")
    for ac, items in linked.items():
        ensure(items and set(acs[ac]["features"]) <= {feature for row in items for feature in row["features"]}
               and {row["source"] for row in items} <= set(acs[ac]["sources"]),
               f"AC {ac} lacks an accepted requirement, related feature or source", "trace")
    feature_history.bind(view.project_events, view.spec, features)
    feature_history.supersede(view.project_events, view.spec, features, acs, data)
    review_quality.validate_plan(store, project, view, data, SIZES[data["size"]])
    return data


def route(store, project, view, data):
    if flow.configured(view):
        return flow.route(store, project, view, data)
    shape(data, ("requirements", "ac", "owner", "roles", "dependencies", "checks", "reason"))
    data["ac"] = view.ac(data["ac"])
    ensure(event_id(data["requirements"]) == view.requirements["id"] and view.passed(view.requirements),
           "current requirements need independent review", "not_ready")
    if data["owner"] is not None:
        data["owner"] = text(data["owner"], "owner")
    for name in ("roles", "dependencies", "checks"):
        data[name] = unique(data[name], name, text, empty=True)
    text(data["reason"], "routing rationale")
    return data


def design(store, project, view, data):
    configured_fields = ("required_outputs",) if flow.configured(view) else ()
    shape(data, ("requirements", "author", "document", "routes", *configured_fields),
          ("ac_details", "ac_decisions", "delivery_groups"))
    data["author"] = text(data["author"], "design author")
    ensure(view.requirements and event_id(data["requirements"]) == view.requirements["id"]
           and view.passed(view.requirements), "design requires current reviewed requirements", "not_ready")
    ensure(isinstance(data["routes"], dict) and data["routes"], "design must identify AC routes")
    routed = {}
    original_versions = {}
    for ac, ref in data["routes"].items():
        current = view.route(view.ac(ac))
        ensure(current and current["id"] == event_id(ref), f"current route for {ac} is missing", "reference")
        routed[ac] = current
        versions = flow.original_versions(view, ac)
        if versions:
            original_versions[ac] = versions
    if "ac_details" in data:
        details = data["ac_details"]
        ensure(isinstance(details, dict) and details.keys() <= data["routes"].keys(),
               "design details must match routed ACs", "reference")
        data["ac_details"] = {ac: text(detail, f"design detail for {ac}") for ac, detail in details.items()}
    if "ac_decisions" in data:
        decisions = data["ac_decisions"]
        ensure(isinstance(decisions, dict) and decisions.keys() <= routed.keys(), "decisions must match routed ACs")
        for items in decisions.values():
            ensure(isinstance(items, list) and 0 < len(items) <= 16, "AC decision list must be nonempty and bounded")
            seen = set()
            for item in items:
                shape(item, ("id", "title", "mechanism", "rationale", "locator"), ("tradeoff", "recovery"))
                decision_id = key(item["id"], "design decision")
                ensure(decision_id not in seen, "duplicate design decision")
                seen.add(decision_id)
                for field in item.keys() - {"id"}:
                    ensure(len(text(item[field], field)) <= 2000, "design decision text exceeds its bound")
    if "delivery_groups" in data:
        ensure(configured_fields, "delivery groups require configured routes", "profile")
        flow.delivery_groups(data["delivery_groups"], data["required_outputs"], routed)
    if configured_fields:
        flow.design_outputs(data["required_outputs"], data["routes"], data.get("delivery_groups"))
    document = store.freeze(project, data["document"])
    ensure(document["path"].casefold() != view.requirements["data"]["prd"]["path"].casefold(),
           "requirements and design require distinct original paths", "reference")
    return {**data, **({"shared_revisions": original_versions} if original_versions else {})}


def approved_design(view, ref, ac):
    row = view.get(ref, "design")
    current = view.design(ac)
    ensure(current and current["id"] == row["id"] and view.passed(row),
           f"{ac} requires current independently reviewed design", "not_ready")
    ensure(row["data"].get("shared_revisions", {}).get(ac, {}) == flow.original_versions(view, ac),
           "shared original version behind the design changed", "stale")
    return row


def review(store, project, view, data):
    shape(data, ("subject", "report"))
    subject = view.get(data["subject"])
    kind, body = subject["kind"], subject["data"]
    stage = REVIEW_STAGES.get(kind)
    ensure(stage is not None, "subject cannot be reviewed", "review")
    ac = body.get("ac")
    if kind == "requirements":
        current = subject == view.requirements
        primary = [body["prd"]]
    elif kind == "design":
        current = all(view.design(item) == subject for item in body["routes"] if item in view.acs)
        current = current and set(body["routes"]) <= view.acs.keys()
        primary = [view.requirements["data"]["prd"], body["document"]]
    else:
        current_design = view.design(ac) if ac in view.acs else None
        current = view.candidate(ac, current_design) == subject
        primary = [view.requirements["data"]["prd"], view.get(body["design"], "design")["data"]["document"]]
    ensure(current, "review subject is no longer current", "stale")
    ref = store.freeze(project, data["report"])
    report = decode_json(store.blob(project["id"], ref["sha256"]))
    ensure(isinstance(report, dict), "review report must be an object", "review")
    author = text(report.get("author"), "report author")
    reviewer = text(report.get("reviewer"), "reviewer")
    ensure(author == body["author"] and reviewer.casefold() != author.casefold(), "independent reviewer required", "review")
    primary_versions = {item["path"]: item["sha256"] for item in primary}
    ensure(len({name.casefold() for name in primary_versions}) == len(primary),
           "review originals overlap at one path", "review")
    ensure(report.get("stage") == stage and report.get("subject_sha256") == subject["version"]
           and report.get("reviewed_sha256") == primary_versions,
           "review report does not bind this complete subject and originals", "review")
    if kind == "candidate":
        ensure(report.get("candidate_sha") == body["sha"] and report.get("ac") == ac,
               "implementation report has wrong SHA or AC", "review")
        if flow.configured(view):
            checked_plan(store, project, view, body)
            ensure(reviewer.casefold() not in {actor.casefold() for actor in body["contributors"]},
                   "implementation reviewer must be independent of actual contributors", "review")
    conclusion = choices(report.get("conclusion"), ("passed", "needs_revision", "needs_clarification"), "review conclusion")
    findings = report.get("findings", [])
    ensure(isinstance(findings, list) and all(isinstance(item, dict) for item in findings), "invalid review findings", "review")
    ensure(conclusion != "passed" or not any(item.get("critical_unknown") or
           (item.get("severity") in ("Major", "Critical") and item.get("disposition") == "open")
           for item in findings), "a review cannot pass with a blocker", "review")
    group = view.select("review", subject=subject["id"])
    limit = SIZES[view.requirements["data"]["size"]]
    used = {row["data"]["subject"] for row in view.select("review", stage=stage, ac=ac)}
    round_number = group[0]["data"]["round"] if group else len(used) + 1
    ensure(round_number <= limit, "review rounds exhausted; hand off for a decision", "budget")
    ensure(len(group) < limit and all(row["data"]["reviewer"].casefold() != reviewer.casefold() for row in group),
           "review group full or reviewer already recorded", "review")
    ensure(type(report.get("round")) is int and report["round"] == round_number,
           f"report must be for review round {round_number}", "review")
    if kind == "requirements":
        review_quality.validate_report(store, project, view, report, limit)
    return {**data, "stage": stage, "ac": ac, "reviewer": reviewer, "round": round_number, "conclusion": conclusion}


def executable_path(path):
    relative(path)
    ensure(path.endswith(".py"), "the test profile requires a Python script")
    return path


def environment(value):
    shape(value, ("platform", "python"), ("product_imports", "tools"))
    for field in ("platform", "python"):
        text(value[field], field)
    imports = value.get("product_imports", {})
    tools = value.get("tools", {})
    ensure(isinstance(imports, dict) and isinstance(tools, dict), "module maps must be objects")
    for name in (*imports, *tools):
        ensure(isinstance(name, str) and name.isascii() and name.isidentifier(), "invalid top-level module")
    ensure(not imports.keys() & tools.keys(), "product and tool modules overlap")
    for source in imports.values():
        if source != ".":
            relative(source)
    for dependency in tools.values():
        shape(dependency, ("distribution", "version"))
        text(dependency["distribution"], "tool distribution")
        text(dependency["version"], "tool version")
    return value


def case(store, project, view, data):
    shape(data, ("design", "ac", "author", "plan"))
    ac = view.ac(data["ac"])
    current = approved_design(view, data["design"], ac)
    author = text(data["author"], "case author")
    ref = store.freeze(project, data["plan"])
    recipe = decode_json(store.blob(project["id"], ref["sha256"]))
    shape(recipe, ("id", "mode", "entry", "args", "environment", "oracle"), ("helpers", "scenario"))
    if "scenario" in recipe:
        scenario = recipe["scenario"]
        shape(scenario, ("given", "when", "then"))
        recipe["scenario"] = {field: text(value, f"case {field}") for field, value in scenario.items()}
    key(recipe["id"], "case")
    mode = choices(recipe["mode"], ("real", "stub"), "test mode")
    entry = executable_path(recipe["entry"])
    ensure(isinstance(recipe["args"], list) and len(recipe["args"]) <= 64
           and all(isinstance(arg, str) and len(arg) <= 8192 and "\x00" not in arg for arg in recipe["args"]),
           "invalid test arguments")
    environment(recipe["environment"])
    oracle = store.freeze(project, recipe["oracle"])
    ensure(oracle["path"] == entry, "test entry does not match independent oracle", "test_plan")
    helpers = recipe.get("helpers", [])
    ensure(isinstance(helpers, list) and len(helpers) <= 32, "invalid helper originals")
    paths = {entry.casefold()}
    for item in helpers:
        helper = store.freeze(project, item)
        path = helper["path"]
        ensure(PurePosixPath(path).parent == PurePosixPath(entry).parent and path.casefold() not in paths,
               "oracle helpers must have distinct paths in the oracle directory", "test_plan")
        paths.add(path.casefold())
    previous_candidate = view.candidate(ac, current)
    if flow.configured(view):
        configured_route = view.route(ac)["data"]
        ensure(author == configured_route["test_actor"], "case author must match the configured test actor", "role")
        ensure(mode != "real" or entry == configured_route["test_entry"],
               "real case entry must match the configured check", "test_plan")
        if previous_candidate:
            flow.check_independence(configured_route, previous_candidate["data"], author)
    if previous_candidate:
        check_pair(previous_candidate["data"], {"author": author, "recipe": recipe})
    used = flow.original_versions(view, ac)
    return {**data, "author": author, "mode": mode, "recipe": recipe,
            **({"shared_revisions": used} if used else {})}


def check_pair(candidate_data, case_data):
    recipe = case_data["recipe"]
    ensure(candidate_data["author"].casefold() != case_data["author"].casefold(),
           "candidate and test case must have independent authors", "test_plan")
    ensure(recipe["mode"] != "real" or recipe["entry"] == candidate_data["test_entry"],
           "real test plan entry differs from the candidate handoff", "test_plan")


def candidate(store, project, view, data):
    configured_fields = ("task_plan",) if flow.configured(view) else ()
    shape(data, ("design", "ac", "author", "sha", "test_entry", *configured_fields),
          ("merge_plans",) if configured_fields else ())
    ac = view.ac(data["ac"])
    current = approved_design(view, data["design"], ac)
    _, group = flow.group_for(current, ac)
    ensure(group is None or group["anchor"] == ac, "group member needs a projected candidate", "role")
    configured_route = view.route(ac)["data"]
    ensure(configured_route["owner"], "AC needs a delivery owner", "not_ready")
    data["author"] = text(data["author"], "candidate author")
    data["sha"] = gitops.commit(project["repo"], data["sha"])
    entry = executable_path(data["test_entry"])
    ensure(gitops.git(project["repo"], "cat-file", "-t", f"{data['sha']}:{entry}").strip() == "blob",
           "test entry is absent from the candidate", "test_plan")
    if configured_fields:
        ensure(entry == configured_route["test_entry"], "candidate must use the configured test entry", "test_plan")
        data.update(flow.candidate_plan(store, project, view, data))
        flow.check_independence(configured_route, data, configured_route["test_actor"])
    for mode in ("real", "stub"):
        planned = view.case(ac, current, mode)
        if planned:
            check_pair(data, planned["data"])
    used = flow.original_versions(view, ac)
    return {**data, **({"shared_revisions": used} if used else {})}


def checked_plan(store, project, view, data, *, historical=False):
    actual = flow.candidate_plan(store, project, view, data, historical=historical)
    ensure(all(data[field] == value for field, value in actual.items()),
           "candidate task completion versions have changed", "stale")


def worktree(project, location):
    ensure(isinstance(location, str) and Path(location).is_absolute(), "absolute Git worktree required")
    observed = gitops.snapshot(location)
    ensure(Path(observed["git"]) == Path(project["git"]), "worktree is in a different project", "scope")
    return observed


def handoff(store, project, view, data):
    shape(data, ("candidate", "owner", "worktree", "base", "next"))
    item = view.get(data["candidate"], "candidate")
    ac = view.ac(item["data"]["ac"])
    ensure(view.candidate(ac, view.design(ac)) == item, "handoff candidate is no longer current", "stale")
    text(data["owner"], "handoff owner")
    text(data["next"], "pending work")
    observed = worktree(project, data["worktree"])
    ensure(observed["head"] == item["data"]["sha"], "worktree HEAD differs from the candidate", "stale")
    data["base"] = gitops.commit(project["repo"], data["base"])
    ensure(gitops.contains(project["repo"], observed["head"], data["base"]),
           "handoff baseline must precede candidate", "reference")
    last = view.last("test", candidate=item["id"]) or view.last("review", subject=item["id"])
    return {**data, "worktree": observed["repo"], "git_snapshot": observed,
            "last_completed": (last or item)["id"]}


def resume(project, view, handoff_id):
    row = view.get(handoff_id, "handoff")
    saved = row["data"]
    candidate = view.get(saved["candidate"], "candidate")
    current = candidate["data"]["ac"]
    reasons = []
    try:
        actual = worktree(project, saved["worktree"])
    except (OSError, ValueError) as error:
        actual = None
        reasons.append(str(error))
    if current not in view.acs or view.candidate(current, view.design(current)) != candidate:
        reasons.append("candidate is no longer current")
    if actual is not None:
        for field in ("repo", "git", "head", "branch", "dirty"):
            if actual[field] != saved["git_snapshot"][field]:
                reasons.append(f"{field} has changed since handoff")
    return {"handoff": row, "actual": actual, "matches": not reasons, "differences": reasons}


RECORDS = {"requirements": requirements, "route": route, "design": design, "review": review,
           "case": case, "candidate": candidate, "handoff": handoff,
           "task_plan": flow.task_plan, "task_done": flow.task_done,
           "candidate_projection": bindings.candidate_projection, "root_candidate": bindings.root_candidate,
           "root_evidence": bindings.root_evidence, "host_capture": observations.host_capture,
           "checkpoint": observations.checkpoint, "delivery": observations.delivery,
           "retrospective": observations.retrospective, "shared_revision": observations.shared_revision}


def check_context(store, project, spec, view, data):
    shape(data, ("candidate", "case", "actor"), ("checkpoint",))
    proposed = view.get(data["candidate"])
    ensure(proposed["kind"] in ("candidate", "candidate_projection"), "check requires a candidate", "reference")
    body = proposed["data"]
    ac = view.ac(body["ac"])
    planned = view.get(data["case"], "case")
    recipe = planned["data"]["recipe"]
    current_design = approved_design(view, body["design"], ac)
    ensure(proposed == view.candidate(ac, current_design) and view.passed(proposed),
           "candidate must be current and independently reviewed", "not_ready")
    ensure(planned == view.case(ac, current_design, recipe["mode"]),
           "test plan is not current for this AC", "stale")
    ensure(planned["data"].get("shared_revisions", {}) == flow.original_versions(view, ac),
           "shared original version behind the case changed", "stale")
    check_pair(body, planned["data"])
    actor = text(data["actor"], "test actor")
    ensure(actor.casefold() != body["author"].casefold(), "independent test actor required", "test_plan")
    if flow.configured(view):
        configured_route = view.route(ac)["data"]
        if proposed["kind"] == "candidate_projection":
            source = view.get(body["source_candidate"]["event"], "candidate")
            checked_plan(store, project, view, source["data"])
        else:
            checked_plan(store, project, view, body)
        ensure(body["test_entry"] == configured_route["test_entry"], "configured test entry is stale", "test_plan")
        flow.check_independence(configured_route, body, planned["data"]["author"])
        flow.check_independence(configured_route, body, actor)
    return {"project": project["id"], "spec": spec, "candidate": proposed["id"], "case": planned["id"], "ac": ac,
            "candidate_version": proposed["version"],
            **({"source_candidate": body["source_candidate"]} if proposed["kind"] == "candidate_projection" else {}),
            "sha": body["sha"], "repo": project["repo"], "entry": recipe["entry"], "args": recipe["args"],
            "environment": recipe["environment"], "mode": recipe["mode"], "case_id": recipe["id"], "actor": actor,
            **({"delivery": "configured"} if flow.configured(view) else {}),
            "oracles": [recipe["oracle"], *recipe.get("helpers", [])]}
