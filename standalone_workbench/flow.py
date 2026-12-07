"""Configured delivery routes, Git impact and explicit task handoff gates."""

from pathlib import Path

from . import gitops
from .store import Rejected, choices, ensure, event_id, key, relative, shape, text, unique
from .wire import decode_json


def names(value, label):
    ensure(isinstance(value, dict) and value and len(value) <= 256, f"{label} mapping required")
    for name in value:
        key(name, label)
    return value


def subset(values, available, label):
    ensure(set(values) <= available.keys(), f"unknown {label}", "reference")


def paths(value, empty=False):
    return unique(value, "path", lambda item, _: filename(item), empty=empty)


def filename(value):
    relative(value)
    ensure(not any(ord(char) < 32 for char in value), "control character in path", "scope")
    return value


def within(path, prefixes):
    return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


def closure(start, edges):
    reached = set()
    waiting = list(start)
    while waiting:
        current = waiting.pop()
        if current not in reached:
            reached.add(current)
            waiting.extend(edges[current])
    return reached


def acyclic(edges):
    ensure(not any(name in closure(deps, edges) for name, deps in edges.items()),
           "dependency graph contains a cycle", "dependency")


def config(store, project, ref):
    doc = decode_json(store.blob(project["id"], ref["sha256"]))
    shape(doc, ("roles", "modules", "checks", "shared_owners"), ("shared_sources",))
    roles, modules, checks = (names(doc[field], field) for field in ("roles", "modules", "checks"))
    for role, actor in roles.items():
        roles[role] = text(actor, role)
    shared = doc["shared_owners"]
    ensure(isinstance(shared, dict) and len(shared) <= 256, "shared owner mapping required")
    for resource, role in shared.items():
        key(resource, "shared resource")
        ensure(key(role, "shared owner role") in roles, "shared owner role is missing", "reference")
    sources = doc.get("shared_sources", {})
    ensure(isinstance(sources, dict) and sources.keys() <= shared.keys(), "invalid shared source mapping")
    for source in sources.values():
        choices(source, ("task", "original"), "shared source kind")
    for module in modules.values():
        shape(module, ("paths", "roles", "requires", "shared"))
        paths(module["paths"])
        subset(unique(module["roles"], "module role"), roles, "module role")
        subset(unique(module["requires"], "module dependency", empty=True), modules, "module dependency")
        subset(unique(module["shared"], "shared resource", empty=True), shared, "shared resource")
    acyclic({name: row["requires"] for name, row in modules.items()})
    for check in checks.values():
        shape(check, ("delivery_role", "test_role", "entry"))
        for field in ("delivery_role", "test_role"):
            ensure(key(check[field], field) in roles, f"unknown {field}", "reference")
        ensure(filename(check["entry"]).endswith(".py"), "configured entry must be a Python script")
    return doc


def configured(view):
    return bool(view.requirements and view.requirements["data"].get("delivery", "manual") == "configured")


def route(store, project, view, data):
    shape(data, ("requirements", "ac", "config", "modules", "check", "reason"))
    ac = view.ac(data["ac"])
    ensure(event_id(data["requirements"]) == view.requirements["id"] and view.passed(view.requirements),
           "current requirements need independent review", "not_ready")
    ref = store.freeze(project, data["config"])
    definition = config(store, project, ref)
    modules = definition["modules"]
    selected = unique(data["modules"], "selected module")
    subset(selected, modules, "module")
    selected_check = key(data["check"], "check")
    ensure(selected_check in definition["checks"], "unknown configured check", "reference")
    check = definition["checks"][selected_check]
    used = closure(selected, {name: row["requires"] for name, row in modules.items()})
    roles = {role for name in used for role in modules[name]["roles"]}
    roles.update((check["test_role"], check["delivery_role"]))
    originals = {name: definition["roles"][definition["shared_owners"][name]]
                 for name in resources(definition, used) if definition.get("shared_sources", {}).get(name) == "original"}
    return {**data, "ac": ac, "config": ref, "modules": selected, "scope_modules": sorted(used),
            **({"shared_originals": originals} if originals else {}),
            "owner": definition["roles"][check["delivery_role"]],
            "test_actor": definition["roles"][check["test_role"]], "test_entry": check["entry"],
            "roles": sorted(roles), "dependencies": sorted(used - set(selected)), "checks": [selected_check],
            "reason": text(data["reason"], "routing rationale")}


def changed_paths(repo, base, head):
    return [path for path in gitops.git(repo, "diff", "--name-only", "--no-renames", "-z", base, head, "--")
            .split("\x00") if path]


def matches(definition, filenames):
    return {name for name, module in definition["modules"].items()
            if any(within(filename, module["paths"]) for filename in filenames)}


def resources(definition, modules):
    return {resource for name in modules for resource in definition["modules"][name]["shared"]}


def impact(store, project, view, origin, base, head):
    origin = view.ac(origin)
    original_route = view.route(origin)
    ensure(configured(view) and original_route and "config" in original_route["data"],
           "origin AC has no configured route", "not_ready")
    repo = project["repo"]
    base, head = gitops.commit(repo, base), gitops.commit(repo, head)
    ensure(gitops.contains(repo, head, base), "impact base is not an ancestor", "reference")
    filenames = sorted(changed_paths(repo, base, head))
    original = config(store, project, original_route["data"]["config"])
    discovered = matches(original, filenames)
    discovered_shared = resources(original, discovered)
    unknown = [name for name in filenames if not matches(original, [name])]
    affected = []
    for ac in view.acs:
        current = view.route(ac)
        if not current or "config" not in current["data"]:
            continue
        details = current["data"]
        definition = config(store, project, details["config"])
        local_direct = matches(definition, filenames)
        direct = local_direct | (discovered & definition["modules"].keys())
        reverse = {name: [dep for dep, row in definition["modules"].items() if name in row["requires"]]
                   for name in definition["modules"]}
        cascade = closure(direct, reverse)
        scoped = set(details["scope_modules"])
        shared = (resources(definition, direct) | discovered_shared) & resources(definition, scoped)
        why = []
        if ac == origin and filenames:
            why.append("origin")
        if local_direct & scoped:
            why.append("path")
        if (direct - local_direct) & scoped:
            why.append("module")
        if (cascade - direct) & scoped:
            why.append("dependency")
        if shared:
            why.append("shared")
        if why:
            affected.append({"ac": ac, "route": current["id"], "via": why, "paths": filenames,
                             "modules": sorted(scoped | direct | discovered), "shared": sorted(shared)})
    return {"origin": origin, "base": base, "head": head, "changes": filenames, "unknown": unknown,
            "affected": affected}


def delivery_groups(value, required, routes):
    groups = names(value, "delivery group")
    ensure(isinstance(required, dict) and required.keys() == routes.keys()
           and all(isinstance(output, dict) for output in required.values()), "invalid required output mapping")
    consumed = set()
    for group in groups.values():
        shape(group, ("anchor", "members", "outputs", "reason"))
        members = set(unique(group["members"], "delivery group member"))
        anchor = key(group["anchor"], "delivery group anchor")
        ensure(len(members) >= 2 and anchor in members and members <= routes.keys()
               and not members & consumed, "delivery group requires distinct current ACs", "reference")
        ensure(isinstance(group["outputs"], dict) and group["outputs"].keys() == members,
               "delivery group must cover all member outcomes", "reference")
        text(group["reason"], "delivery group rationale")
        for member in members:
            ensure(set(routes[member]["data"]["scope_modules"]) <= set(routes[anchor]["data"]["scope_modules"]),
                   "anchor does not cover the member modules", "scope")
            output = group["outputs"][member]
            if required[member]:
                ensure(output == required[member] and all(required[anchor].get(path) == state
                       for path, state in output.items()), "anchor does not cover member outputs", "dependency")
            else:
                ensure(member != anchor, "the physical anchor must have a required change", "dependency")
                shape(output, ("preserve", "case_criterion"))
                preserve = output["preserve"]
                ensure(isinstance(preserve, dict) and 0 < len(preserve) <= 256,
                       "a preservation-only member needs explicit baseline files", "dependency")
                for path, oid in preserve.items():
                    filename(path)
                    ensure(isinstance(oid, str) and len(oid) in (40, 64)
                           and all(char in "0123456789abcdef" for char in oid), "expected a Git blob ID")
                text(output["case_criterion"], "preservation case criterion")
        consumed |= members
    return groups


def group_for(design, ac):
    return next(((name, group) for name, group in design["data"].get("delivery_groups", {}).items()
                 if ac in group["members"]), (None, None))


def original_versions(view, ac):
    route = view.route(ac)
    versions = {}
    for name in (route["data"].get("shared_originals", {}) if route else ()):
        revision = next((row for row in reversed(view.project_events) if row["kind"] == "shared_revision"
                         and row["data"]["key"] == name), None)
        ensure(revision is not None, f"missing shared original {name}", "not_ready")
        versions[name] = {"revision_event": revision["id"], "artifact_sha": revision["data"]["original"]["sha256"]}
    return versions


def design_outputs(value, routes, groups=None):
    names(value, "required output AC")
    ensure(value.keys() == routes.keys(), "required outputs must cover exactly the configured design ACs")
    members = {ac for group in (groups or {}).values() for ac in group["members"] if ac != group["anchor"]}
    for ac, mapping in value.items():
        ensure(isinstance(mapping, dict) and (mapping or ac in members) and len(mapping) <= 256,
               "at least one required output needed outside an approved preservation group")
        for path, state in mapping.items():
            filename(path)
            choices(state, ("present", "absent"), "required output state")
    return value


def plans_from_events(events):
    from .workflow import View

    specs = {}
    for event in events:
        specs.setdefault(event["spec"], []).append(event)
    current = {}
    for spec, records in specs.items():
        view = View(records, events, spec)
        if configured(view):
            for ac in view.acs:
                design = view.design(ac)
                plan = view.last("task_plan", ac=ac, design=design["id"]) if design else None
                if plan is None or not view.passed(design):
                    continue
                try:
                    if plan["data"].get("shared_revisions", {}) == original_versions(view, ac):
                        current[plan["id"]] = (spec, view, plan)
                except Rejected:
                    continue
    return current


def active_plans(store, project):
    return plans_from_events(store.events(project["id"]))


def latest_tasks(view, plan):
    return {task["id"]: view.last("task_done", plan=plan["id"], task=task["id"])
            for task in plan["data"]["tasks"]}


def _task_edges(plan):
    return {task["id"]: task["requires"] for task in plan["data"]["tasks"]}


def effective_tasks(view, plan):
    actual = latest_tasks(view, plan)
    edges = _task_edges(plan)
    for name, task in actual.items():
        ensure(task is not None, f"required task {name} has no completion", "dependency")
        for dep in edges[name]:
            row = actual[dep]
            ensure(row and task["data"]["consumed"].get(dep) == row["id"],
                   f"task {name} must consume the current {dep} result", "dependency")
    return actual


def tree_value(repo, sha, path):
    value = gitops.git(repo, "--literal-pathspecs", "ls-tree",
                       "--format=%(objectmode):%(objecttype):%(objectname)", sha, "--", path).strip()
    ensure("\n" not in value and (not value or value.split(":")[1] == "blob"),
           f"expected a tracked file at {path}", "reference")
    return value or None


def plan_overlap(a, b):
    return bool(same_paths(a, b) or set(a["resources"]) & set(b["resources"]))


def task_overlap(a, b):
    return bool(same_paths(a, b) or set(a["shared"]) & set(b["shared"]))


def same_paths(a, b):
    return {name.casefold() for name in a["paths"]} & {name.casefold() for name in b["paths"]}


def outputs(tasks):
    merged = {}
    for row in sorted(tasks.values(), key=lambda item: item["id"]):
        merged.update(row["data"]["writes"])
    return merged


def includes_plan(repo, head, view, plan):
    effective = effective_tasks(view, plan)
    for row in effective.values():
        ensure(gitops.contains(repo, head, row["data"]["sha"]),
               f"candidate is missing task {row['data']['task']} commit", "dependency")
    return effective


def task_plan(store, project, view, data):
    from .workflow import approved_design, worktree

    shape(data, ("design", "ac", "owner", "base", "tasks"), ("after_plans",))
    ensure(configured(view), "task plans require a configured spec", "profile")
    ac = view.ac(data["ac"])
    design = approved_design(view, data["design"], ac)
    _, group = group_for(design, ac)
    ensure(group is None or group["anchor"] == ac, "only the delivery group anchor has physical tasks", "role")
    route_data = view.route(ac)["data"]
    ensure(text(data["owner"], "delivery owner") == route_data["owner"], "wrong delivery owner", "role")
    cfg = config(store, project, route_data["config"])
    needed = design["data"]["required_outputs"][ac]
    repo = project["repo"]
    base = gitops.commit(repo, data["base"])
    supplied = data["tasks"]
    ensure(isinstance(supplied, list) and 0 < len(supplied) <= 64, "nonempty task list required")
    by_id = {}
    owners = {}
    spellings = {}
    for source in supplied:
        shape(source, ("id", "module", "role", "paths", "outputs", "requires", "worktree"))
        identity = key(source["id"], "task")
        ensure(identity not in by_id, "duplicate task", "dependency")
        module_name = key(source["module"], "module")
        ensure(module_name in route_data["scope_modules"], "task module is outside the route", "reference")
        module = cfg["modules"][module_name]
        role = key(source["role"], "role")
        ensure(role in module["roles"], "role cannot write this module", "role")
        declared = paths(source["paths"])
        ensure(all(within(name, module["paths"]) for name in declared), "task path is outside its module", "scope")
        for path in declared:
            ensure(spellings.setdefault(path.casefold(), path) == path,
                   f"inconsistent Git path spelling: {path}", "scope")
        final = paths(source["outputs"], empty=True)
        ensure(set(final) <= set(declared) and set(final) <= needed.keys() and not set(final) & owners.keys(),
               "task output must have exactly one approved owner", "dependency")
        owners.update({name: identity for name in final})
        seen = worktree(project, source["worktree"])
        ensure(seen["branch"] and gitops.contains(repo, seen["head"], base), "task worktree must descend from base", "reference")
        by_id[identity] = {**source, "paths": declared, "outputs": final, "actor": cfg["roles"][role],
                           "shared": module["shared"], "branch": seen["branch"], "worktree": seen["repo"],
                           "requires": unique(source["requires"], "task prerequisite", empty=True)}
    ensure(owners.keys() == needed.keys(), "task plan does not cover the reviewed necessary outputs", "dependency")
    edges = {name: row["requires"] for name, row in by_id.items()}
    for dependencies in edges.values():
        subset(dependencies, by_id, "task dependency")
    acyclic(edges)
    tasks = list(by_id.values())
    module_edges = {name: row["requires"] for name, row in cfg["modules"].items()}
    for i, a in enumerate(tasks):
        upstream = closure(module_edges[a["module"]], module_edges)
        required = closure(a["requires"], edges)
        for b in tasks:
            if b["module"] in upstream:
                ensure(b["id"] in required,
                       f"task {a['id']} must depend on {b['id']} from configured module {b['module']}", "dependency")
        ensure(all(owners.get(path, a["id"]) == a["id"] for path in a["paths"]),
               "another task owns a required output path", "dependency")
        for b in tasks[i + 1:]:
            ordered = a["id"] in closure(b["requires"], edges) or b["id"] in required
            if task_overlap(a, b):
                ensure(ordered, "overlapping tasks need an explicit dependency", "dependency")
                for resource in set(a["shared"]) & set(b["shared"]):
                    ensure(cfg["roles"][cfg["shared_owners"][resource]] in (a["actor"], b["actor"]),
                           "shared resource owner must participate in its writes", "role")
            elif not ordered:
                ensure(a["branch"] != b["branch"] and Path(a["worktree"]) != Path(b["worktree"]),
                       "parallel writes need different branches and worktrees", "dependency")
    shared_originals = original_versions(view, ac)
    plan_data = {**data, "base": base, "tasks": tasks, "required_outputs": needed,
                 **({"shared_revisions": shared_originals} if shared_originals else {}),
                 "paths": sorted({name for task in tasks for name in task["paths"]}),
                 "resources": sorted({item for task in tasks for item in task["shared"]})}
    candidates = active_plans(store, project)
    after = data.get("after_plans", [])
    ensure(isinstance(after, list) and len(after) <= 64, "after_plans must be an array")
    linked, inherited = {}, {}
    for item in after:
        shape(item, ("spec", "plan"))
        reference = event_id(item["plan"])
        found = candidates.get(reference)
        ensure(found and found[0] == item["spec"] and reference not in linked,
               "after_plans must refer to a current project plan", "reference")
        prior_spec, prior_view, prior_plan = found
        ensure((prior_spec, prior_plan["data"]["ac"]) != (view.requirements["spec"], ac),
               "a plan cannot replace and depend on itself", "dependency")
        effective = includes_plan(repo, base, prior_view, prior_plan)
        inherited[reference] = (prior_plan, effective)
        linked[reference] = {"spec": prior_spec, "plan": reference,
                             "done": {name: row["id"] for name, row in effective.items()}}
    for prior_spec, prior_view, other in candidates.values():
        if (prior_spec, other["data"]["ac"]) == (view.requirements["spec"], ac):
            ensure(not any(other["id"] in after_ids(row[2]) and plan_overlap(other["data"], row[2]["data"])
                           for row in candidates.values()), "an active successor holds this plan's outputs", "dependency")
        elif plan_overlap(plan_data, other["data"]):
            ensure(other["id"] in linked, f"overlapping active plan {other['id']} must complete first", "dependency")
            for resource in set(plan_data["resources"]) & set(other["data"]["resources"]):
                shared_actor = cfg["roles"][cfg["shared_owners"][resource]]
                ensure(any(task["actor"] == shared_actor for task in (*tasks, *other["data"]["tasks"])
                           if resource in task["shared"]), "shared resource owner must participate in its writes", "role")
    verify_outputs(repo, base, final_writes(with_predecessors(candidates, inherited)), candidates)
    return {**plan_data, "after_versions": list(linked.values())}


def after_ids(plan):
    return {item["plan"] for item in plan["data"].get("after_versions", [])}


def with_predecessors(plans, selected):
    result = dict(selected)
    pending, visited = [plan for plan, _ in selected.values()], set()
    while pending:
        current = pending.pop()
        if current["id"] in visited:
            continue
        visited.add(current["id"])
        for prior in current["data"].get("after_versions", []):
            active = plans.get(prior["plan"])
            ensure(active and active[0] == prior["spec"], "preceding plan is no longer current", "dependency")
            cached = result.get(prior["plan"])
            actual = cached[1] if cached else effective_tasks(active[1], active[2])
            ensure(prior["done"] == {name: row["id"] for name, row in actual.items()},
                   "preceding plan completion version changed", "dependency")
            if cached is None:
                result[prior["plan"]] = (active[2], actual)
                pending.append(active[2])
    return result


def task_done(store, project, view, data):
    from .workflow import worktree

    shape(data, ("plan", "task", "actor", "sha"), ("implementation", "checkpoint"))
    plan = view.get(data["plan"], "task_plan")
    all_plans = active_plans(store, project)
    ensure(plan["id"] in all_plans, "task plan is no longer current", "stale")
    inherited = with_predecessors(all_plans, {plan["id"]: (plan, {})})
    del inherited[plan["id"]]
    tasks = {row["id"]: row for row in plan["data"]["tasks"]}
    identity = key(data["task"], "task")
    ensure(identity in tasks, "task is absent from plan", "reference")
    task = tasks[identity]
    actor = text(data["actor"], "task actor")
    ensure(actor == task["actor"], "only the assigned task actor can hand off", "role")
    latest = latest_tasks(view, plan)
    edges = _task_edges(plan)
    depends = closure(task["requires"], edges)
    if latest[identity] is not None:
        for _, _, successor in all_plans.values():
            ensure(plan["id"] not in after_ids(successor) or not plan_overlap(plan["data"], successor["data"]),
                   "shared predecessor is locked by an active successor plan", "dependency")
        for other in tasks.values():
            if identity in closure(other["requires"], edges):
                ensure(not task_overlap(task, other), "shared task outputs already transferred to a successor", "dependency")
    repo = project["repo"]
    sha = gitops.commit(repo, data["sha"])
    git = worktree(project, task["worktree"])
    ensure(git["head"] == sha and git["branch"] == task["branch"], "task worktree no longer matches handoff", "stale")
    ensure(gitops.contains(repo, sha, plan["data"]["base"]), "task must descend from its baseline", "dependency")
    verify_required(repo, sha, final_writes(inherited))
    predecessors = {}
    for name in depends:
        item = latest[name]
        ensure(item and gitops.contains(repo, sha, item["data"]["sha"]),
               f"task has not consumed actual prerequisite {name}", "dependency")
        for dep, version in item["data"]["consumed"].items():
            ensure(latest[dep] and latest[dep]["id"] == version, "prerequisite completion is stale", "dependency")
        predecessors[name] = item
    owned = set(task["paths"])
    previous = outputs(predecessors)
    changed = set(changed_paths(repo, plan["data"]["base"], sha))
    ensure(changed <= owned | previous.keys(),
           "task contains unplanned changed paths", "scope")
    for path in previous.keys() - owned:
        ensure(tree_value(repo, sha, path) == previous[path],
               f"task changed a predecessor path it does not own: {path}", "scope")
    writes = {}
    for path in task["paths"]:
        expected = previous[path] if path in previous else tree_value(repo, plan["data"]["base"], path)
        actual = tree_value(repo, sha, path)
        if actual != expected:
            writes[path] = actual
        if path in task["outputs"]:
            present = plan["data"]["required_outputs"][path] == "present"
            ensure(path in writes and (actual is not None) == present,
                   f"task has not produced necessary output {path}", "dependency")
    ensure(writes, "task has no actual change in its own paths", "dependency")
    if "implementation" in data:
        detail = data["implementation"]
        shape(detail, ("summary", "rationale", "locations"))
        for name in ("summary", "rationale"):
            ensure(len(text(detail[name], name)) <= 2000, "implementation explanation exceeds its bound")
        ensure(isinstance(detail["locations"], list) and 0 < len(detail["locations"]) <= 32,
               "implementation locations must be nonempty and bounded")
        for location in detail["locations"]:
            shape(location, ("path",), ("locator",))
            ensure(filename(location["path"]) in writes, "implementation location is not an actual task write", "scope")
            if "locator" in location:
                ensure(len(text(location["locator"], "implementation location")) <= 2000, "locator exceeds its bound")
    return {**data, "sha": sha, "actor": actor, "branch": git["branch"], "worktree": git["repo"], "writes": writes,
            "consumed": {name: row["id"] for name, row in predecessors.items()},
            "consumed_sha": {name: row["data"]["sha"] for name, row in predecessors.items()}}


def chosen_plans(all_plans, body, spec):
    plan_ref = event_id(body["task_plan"])
    others = body.get("merge_plans", [])
    ensure(isinstance(others, list) and len(others) <= 64, "merge_plans must be an array")
    refs = [plan_ref, *(event_id(item) for item in others)]
    ensure(len(refs) == len(set(refs)), "duplicate candidate plan", "dependency")
    selected = {}
    for ref in refs:
        selected_plan = all_plans.get(ref)
        ensure(selected_plan and selected_plan[0] == spec,
               "candidate requires current plans from its own Spec", "dependency")
        _, scoped, plan = selected_plan
        if ref == plan_ref:
            ensure(plan["data"]["ac"] == body["ac"] and plan["data"]["design"] == body["design"],
                   "candidate primary plan must match its AC and design", "dependency")
        selected[ref] = (plan, effective_tasks(scoped, plan))
    return selected


def versions(selected):
    return {str(ref): {name: row["id"] for name, row in effective.items()}
            for ref, (_, effective) in selected.items()}


def plan_versions(all_plans, body, spec):
    return versions(with_predecessors(all_plans, chosen_plans(all_plans, body, spec)))


def final_writes(selected):
    return {ref: (plan, outputs(effective)) for ref, (plan, effective) in selected.items()}


def verify_required(repo, sha, selected):
    for plan, final in selected.values():
        for path in plan["data"]["required_outputs"]:
            ensure(path in final and tree_value(repo, sha, path) == final[path],
                   f"required output is not preserved: {path}", "dependency")


def verify_outputs(repo, sha, selected, all_plans):
    verify_required(repo, sha, selected)
    expected = {}
    for ref, (plan, final) in sorted(selected.items()):
        pending = list(after_ids(plan))
        predecessors = set()
        while pending:
            prior = pending.pop()
            if prior not in predecessors:
                predecessors.add(prior)
                pending.extend(after_ids(all_plans[prior][2]))
        for path, oid in final.items():
            ensure(path not in expected or expected[path][1] in predecessors,
                   f"unordered merged writes for {path}", "dependency")
            expected[path] = (oid, ref)
    for path, (oid, _) in expected.items():
        ensure(tree_value(repo, sha, path) == oid, f"recorded task output is not preserved: {path}", "dependency")
    return expected


def candidate_plan(store, project, view, body, *, historical=False):
    all_plans = plans_from_events(view.project_events) if historical else active_plans(store, project)
    selected = chosen_plans(all_plans, body, view.requirements["spec"])
    primary = selected[body["task_plan"]][0]
    expanded = with_predecessors(all_plans, selected)
    repo, sha = project["repo"], body["sha"]
    contributors = set()
    for _, effective in expanded.values():
        for row in effective.values():
            ensure(gitops.contains(repo, sha, row["data"]["sha"]),
                   f"candidate is missing task {row['data']['task']} commit", "dependency")
            contributors.add(row["data"]["actor"])
    verify_outputs(repo, sha, final_writes(expanded), all_plans)
    explicit_paths = {path for _, final in final_writes(selected).values() for path in final}
    ensure(gitops.contains(repo, sha, primary["data"]["base"]), "candidate is outside its plan baseline", "reference")
    ensure(set(changed_paths(repo, primary["data"]["base"], sha)) <= explicit_paths,
           "candidate has changed paths outside the included tasks", "scope")
    return {"task_versions": versions(expanded), "contributors": sorted(contributors)}


def check_independence(route_data, candidate_data, actor):
    actor = text(actor, "test actor")
    ensure(actor == route_data["test_actor"] and actor.casefold() != candidate_data["author"].casefold()
           and actor.casefold() not in {name.casefold() for name in candidate_data["contributors"]},
           "configured tester must be independent of actual contributors", "role")
