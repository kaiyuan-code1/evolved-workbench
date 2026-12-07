"""Project a frozen requirements tree with authoritative current AC states."""

from standalone_workbench import bindings, observations
from standalone_workbench.store import Store, ensure, key
from standalone_workbench.trace import _Trace
from standalone_workbench.workflow import View


def read_coverage(directory, project_id, spec):
    key(project_id, "project")
    key(spec, "spec")
    with Store(directory) as store, store.transaction():
        project = store.project(project_id)
        cut = store.journal_cut()
        events = store.events_at(project_id, None, cut)
        view = View([row for row in events if row["spec"] == spec], events, spec)
        requirements = view.requirements
        ensure(requirements is not None, "此 Spec 没有已登记的需求。", "reference")
        body = requirements["data"]
        rows = []
        for ac, criterion in view.acs.items():
            trace = _Trace(store, project, spec, ac, cut, False, bindings, observations)
            consumers = trace.root_candidate["data"].get("sample_consumers", []) if trace.root_candidate else []
            # These ACs validate external sample evidence through their exact trace.
            state = None if ac in consumers else trace.state(False)
            rows.append({**{field: criterion[field] for field in ("id", "title", "features")},
                         "branch": criterion.get("branch", "main"),
                         "related_acs": criterion.get("related_acs", []), "state": state})
        return {
            "scope": {"project": project_id, "spec": spec, "cut": cut},
            "requirements": {"event": requirements["id"], "version": requirements["version"],
                             "title": body["title"], "iteration": body["iteration"]},
            "features": [{field: feature[field] for field in ("id", "parent", "title")}
                         for feature in body["features"]],
            "acs": rows,
        }
