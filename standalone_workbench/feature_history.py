"""Stable feature identities across the real requirement event history."""

from .store import ensure, key, shape, unique


def identity(spec, feature):
    saved = feature.get("identity")
    return (saved["spec"], saved["feature"]) if saved else (spec, feature["id"])


def definitions(events):
    for row in events:
        if row["kind"] != "requirements":
            continue
        spec = row["spec"]
        features = {node["id"]: node for node in row["data"]["features"]}
        for node in features.values():
            parent = node["parent"]
            yield identity(spec, node), identity(spec, features[parent]) if parent else None, row, node


def retired(events):
    """Retirement is cumulative, including declarations in superseded revisions."""
    return {(item["spec"], item["feature"]) for row in events if row["kind"] == "requirements"
            for item in row["data"].get("supersedes_features", [])}


def supersede(events, spec, features, acs, data):
    addresses, latest = {}, {}
    for stable, parent, event, node in definitions(events):
        addresses[(event["spec"], node["id"])] = stable
        latest[stable] = (parent, event, node)
    hidden = retired(events)
    current = {identity(spec, node) for node in features.values()}
    ensure(not current.intersection(hidden), "a retired feature cannot be redefined or continued", "trace")
    parents = {stable: parent for stable, (parent, _, _) in latest.items()}
    for node in features.values():
        parent = identity(spec, features[node["parent"]]) if node["parent"] else None
        ensure(parent not in hidden, "a retired feature cannot be a parent", "trace")
        parents[identity(spec, node)] = parent
    declarations = data.get("supersedes_features", [])
    ensure(isinstance(declarations, list) and len(declarations) <= 256, "invalid supersedes_features")
    normalized, seen = [], set()
    for item in declarations:
        shape(item, ("spec", "feature", "acs"))
        address = (key(item["spec"], "superseded spec"), key(item["feature"], "superseded feature"))
        ensure(address in addresses, "superseded feature is missing from this project", "reference")
        stable = addresses[address]
        ensure(stable not in hidden and stable not in seen and stable not in current,
               "superseded feature is retired, repeated or still defined", "trace")
        parent, event, old = latest[stable]
        ensure(old["branch"] == "exception" and parent is not None and stable not in parents.values(),
               "only a leaf exception feature with a parent can be superseded", "trace")
        replacements = unique(item["acs"], "replacement AC")
        covered = set()
        for name in replacements:
            ensure(name in acs and acs[name].get("branch", "main") == "exception",
                   "replacement must be a current exception AC", "trace")
            owners = {identity(spec, features[feature]) for feature in acs[name]["features"]}
            ensure(owners == {parent}, "replacement AC belongs to a different feature", "trace")
            covered.update(acs[name]["related_acs"])
        old_acs = {ac["id"] for ac in event["data"]["acs"] if old["id"] in ac["features"]}
        ensure(old_acs and old_acs <= covered, "replacement ACs do not cover the old feature's ACs", "trace")
        seen.add(stable)
        normalized.append({"spec": stable[0], "feature": stable[1], "acs": replacements})
    if "supersedes_features" in data:
        data["supersedes_features"] = normalized


def bind(events, spec, features):
    local, parents = {}, {}
    for stable, parent, event, node in definitions(events):
        address = (event["spec"], node["id"])
        local[address] = stable
        parents[stable] = parent
    used = set()
    previous = {stable: address for address, stable in local.items() if address[0] == spec}
    for name, node in features.items():
        address = (spec, name)
        stable = local.get(address, address)
        if "continues" in node:
            ensure(address not in local, "only a new local feature can declare a continuation", "trace")
            ref = shape(node["continues"], ("spec", "feature"))
            earlier = (key(ref["spec"], "previous spec"), key(ref["feature"], "previous feature"))
            ensure(earlier[0] != spec and earlier in local, "continued feature does not exist in this project", "reference")
            stable = local[earlier]
        ensure(stable not in used and previous.get(stable, address) == address,
               "duplicate definition of a continued feature", "trace")
        used.add(stable)
        if stable != address:
            node["identity"] = {"spec": stable[0], "feature": stable[1]}
    for node in features.values():
        parent = node["parent"]
        parents[identity(spec, node)] = identity(spec, features[parent]) if parent else None
    checked = set()
    for node in parents:
        path = set()
        while node is not None and node not in checked:
            ensure(node not in path, "cumulative feature tree contains a cycle", "trace")
            path.add(node)
            node = parents[node]
        checked.update(path)
