"""Frozen requirements-review evidence and coverage; never a semantic reviewer."""

import argparse
import json
from pathlib import Path

from .store import choices, ensure, key, relative, sha256, shape, text, unique
from .wire import decode_json


SCHEMA = "requirements-review-1"
KINDS = {"valid", "invalid", "transition", "compatibility"}


def load_plan(store, requirement):
    ref = requirement["data"].get("review_plan")
    return decode_json(store.blob(requirement["project"], ref["sha256"]), 256 * 1024) if ref else None


def indexed(items, label, *, empty=False, limit=64):
    ensure(isinstance(items, list) and (empty or items) and len(items) <= limit, f"invalid {label} list", "review_quality")
    result = {}
    for item in items:
        ensure(isinstance(item, dict), f"invalid {label}", "review_quality")
        name = key(item.get("id"), label)
        ensure(name not in result, f"duplicate {label} {name}", "review_quality")
        result[name] = item
    return result


def basis(store, project, values, sources):
    ensure(isinstance(values, list) and 0 < len(values) <= 64, "review basis required", "review_quality")
    allowed = {(ref["path"], ref["sha256"]) for ref in sources}
    for item in values:
        shape(item, ("file", "sha256", "locator"))
        relative(item["file"])
        sha256(item["sha256"])
        text(item["locator"], "review basis locator")
        ensure((item["file"], item["sha256"]) in allowed, "review basis is not a current frozen source", "review_quality")
        store.blob(project["id"], item["sha256"])


def scope_changes(old, new):
    if old is None:
        return []
    changes = []
    previous = {row["id"]: row for row in old["checks"]}
    current = {row["id"]: row for row in new["checks"]}
    for cid in sorted(previous.keys() | current.keys()):
        before, after = previous.get(cid), current.get(cid)
        if before != after:
            changes.append({"case_id": cid, "kind": "added" if before is None else "removed" if after is None else "modified",
                            "before": before, "after": after})
    for name in ("assignments", "exclusions"):
        if old[name] != new[name]:
            changes.append({"field": name, "kind": "modified", "before": old[name], "after": new[name]})
    return changes


def previous_requirement(view):
    return next((row for row in reversed(view.select("requirements")) if row != view.requirements), None)


def validate_plan(store, project, view, data, count):
    if "review_plan" not in data:
        ensure(not view.requirements or "review_plan" not in view.requirements["data"],
               "requirements review plan cannot be removed from this spec", "review_quality")
        return
    store.freeze(project, data["review_plan"])
    plan = decode_json(store.blob(project["id"], data["review_plan"]["sha256"]), 256 * 1024)
    shape(plan, ("schema", "stage", "checks", "exclusions", "assignments"), ("revision",))
    ensure(plan["schema"] == SCHEMA and plan["stage"] == "requirements", "invalid requirements review plan", "review_quality")
    checks = indexed(plan["checks"], "review check")
    acs = {row["id"] for row in data["acs"]}
    accepted = {row["id"]: row for row in data["items"] if row["status"] == "accepted"}
    covered_items, covered_acs, kinds = set(), set(), set()
    sources = [data["prd"], *data["sources"].values()]
    for check in checks.values():
        shape(check, ("id", "contract", "kind", "priority", "item_ids", "ac_ids", "expected", "basis"))
        text(check["contract"], "review contract")
        text(check["expected"], "review expected result")
        kinds.add(choices(check["kind"], tuple(KINDS), "review kind"))
        choices(check["priority"], ("high", "normal"), "review priority")
        item_ids = set(unique(check["item_ids"], "review item"))
        ac_ids = set(unique(check["ac_ids"], "review AC"))
        ensure(item_ids <= accepted.keys() and ac_ids <= acs, "review check has a missing item or AC", "review_quality")
        ensure(all(ac_ids.intersection(accepted[name]["acs"]) for name in item_ids)
               and ac_ids <= {ac for name in item_ids for ac in accepted[name]["acs"]},
               "review item and AC relations do not match", "review_quality")
        basis(store, project, check["basis"], sources)
        covered_items.update(item_ids)
        covered_acs.update(ac_ids)
    ensure(covered_items == accepted.keys() and covered_acs == acs, "review plan leaves an accepted item or AC uncovered", "review_quality")
    exclusions = plan["exclusions"]
    ensure(isinstance(exclusions, dict) and exclusions.keys() == KINDS - kinds,
           "review kinds require checks or explicit exclusions", "review_quality")
    for reason in exclusions.values():
        text(reason, "review exclusion reason")
    assignments = plan["assignments"]
    ensure(isinstance(assignments, list) and len(assignments) == count, "review assignments differ from the declared size", "review_quality")
    reviewers, assigned = set(), set()
    for assignment in assignments:
        shape(assignment, ("reviewer", "focus", "check_ids"))
        who = text(assignment["reviewer"], "assigned reviewer").casefold()
        ensure(who != data["author"].casefold() and who not in reviewers, "review assignment is not independent and unique", "review_quality")
        text(assignment["focus"], "review focus")
        ids = set(unique(assignment["check_ids"], "assigned check"))
        ensure(ids <= checks.keys(), "assigned check does not exist", "review_quality")
        reviewers.add(who)
        assigned.update(ids)
    ensure(assigned == checks.keys(), "review check has no responsible reviewer", "review_quality")
    prior = load_plan(store, view.requirements) if view.requirements else None
    changed = scope_changes(prior, plan)
    ensure(not changed or "revision" in plan, "review scope revision explanation required", "review_quality")
    if "revision" in plan:
        shape(plan.get("revision"), ("reason", "impact", "basis"))
        text(plan["revision"]["reason"], "review scope revision reason")
        text(plan["revision"]["impact"], "review scope revision impact")
        basis(store, project, plan["revision"]["basis"], sources)


class Evidence:
    def __init__(self, store, project):
        self.store, self.project = store, project
        self.files = {}

    def freeze(self, values, *, required=False):
        ensure(isinstance(values, list) and len(values) <= 64 and (values or not required),
               "actual review evidence required", "review_quality")
        for value in values:
            shape(value, ("file", "sha256", "locator"))
            relative(value["file"])
            sha256(value["sha256"])
            text(value["locator"], "review evidence locator")
            name = (value["file"], value["sha256"])
            if name not in self.files:
                ensure(len(self.files) < 64, "review evidence file budget exceeded", "review_quality")
                self.store.freeze(self.project, {"project": self.project["id"], "path": value["file"], "sha256": value["sha256"]})
                size = len(self.store.blob(self.project["id"], value["sha256"]))
                ensure(sum(self.files.values()) + size <= 8 * 1024 * 1024, "review evidence byte budget exceeded", "review_quality")
                self.files[name] = size


def report_value(store, row):
    return decode_json(store.blob(row["project"], row["data"]["report"]["sha256"]))


def history(store, view):
    ledger = {}
    for row in view.select("review", stage="requirements"):
        if row["data"]["subject"] == view.requirements["id"]:
            continue
        for finding in report_value(store, row).get("findings", []):
            ensure(isinstance(finding.get("id"), str), "legacy finding needs an explicit stable identity", "review_quality")
            ledger[finding["id"]] = {**finding, "class_id": finding.get("class_id") or finding["id"],
                                     "disposition": finding.get("disposition", "open")}
    return ledger


def validate_report(store, project, view, report, count):
    plan = load_plan(store, view.requirements)
    if plan is None:
        return
    quality = report.get("quality")
    shape(quality, ("plan_sha256", "limitations", "checks", "exclusions_confirmed"), ("scope_change_confirmed",))
    ensure(quality["plan_sha256"] == view.requirements["data"]["review_plan"]["sha256"], "review plan version differs", "review_quality")
    text(quality["limitations"], "review limitations")
    ensure(set(unique(quality["exclusions_confirmed"], "confirmed exclusion", empty=True)) == plan["exclusions"].keys(),
           "review exclusions have not been confirmed", "review_quality")
    if "scope_change_confirmed" in quality:
        ensure(type(quality["scope_change_confirmed"]) is bool, "invalid scope confirmation", "review_quality")
    prior = previous_requirement(view)
    changed = scope_changes(load_plan(store, prior) if prior else None, plan)
    if changed and report["conclusion"] == "passed":
        ensure(quality.get("scope_change_confirmed") is True, "review scope change has not been confirmed", "review_quality")
    assigned = next((set(row["check_ids"]) for row in plan["assignments"]
                     if row["reviewer"].casefold() == report["reviewer"].casefold()), None)
    ensure(assigned is not None, "reviewer is not assigned in the frozen plan", "review_quality")
    checks = {row["id"]: row for row in plan["checks"]}
    findings = indexed(report.get("findings", []), "finding", empty=True, limit=256)
    ledger = history(store, view)
    evidence = Evidence(store, project)
    for fid, finding in findings.items():
        text(finding.get("class_id"), "finding class")
        choices(finding.get("severity"), ("Minor", "Major", "Critical"), "finding severity")
        choices(finding.get("disposition"), ("open", "fixed", "accepted"), "finding disposition")
        ensure(type(finding.get("critical_unknown")) is bool, "finding critical_unknown must be boolean", "review_quality")
        if fid in ledger:
            ensure(finding["class_id"] == ledger[fid]["class_id"], "historical finding class changed", "review_quality")
        if finding["disposition"] != "open":
            text(finding.get("resolution"), "finding resolution")
        if finding["disposition"] == "accepted":
            text(finding.get("owner"), "accepted risk owner")
            ensure(finding["severity"] != "Critical" and not finding["critical_unknown"], "critical finding cannot be accepted", "review_quality")
        evidence.freeze(finding.get("evidence", []))
    if any(f["critical_unknown"] and f["disposition"] != "fixed" for f in findings.values()):
        ensure(report["conclusion"] == "needs_clarification", "critical unknown requires clarification", "review_quality")
    actual = quality["checks"]
    ensure(isinstance(actual, list) and 0 < len(actual) <= 64, "actual review checks required", "review_quality")
    seen, independent = set(), False
    regressions = {}
    for check in actual:
        shape(check, ("case_id", "method", "result", "reason", "evidence", "finding_ids"), ("regression",))
        cid = key(check["case_id"], "review case")
        ensure(cid in checks and cid not in seen, "invalid or repeated actual review case", "review_quality")
        seen.add(cid)
        method = choices(check["method"], ("independent", "author_replay"), "review method")
        result = choices(check["result"], ("supported", "counterexample", "unknown", "not_checked"), "review result")
        text(check["reason"], "actual review reason")
        independent |= method == "independent" and result != "not_checked"
        evidence.freeze(check["evidence"], required=result in ("supported", "counterexample"))
        ids = set(unique(check["finding_ids"], "check finding", empty=True))
        ensure(ids <= findings.keys(), "review finding reference is missing from this report", "review_quality")
        if result in ("counterexample", "unknown"):
            ensure(ids and any(findings[fid]["disposition"] != "fixed" for fid in ids), "counterexample or unknown needs a non-fixed finding", "review_quality")
        if report["conclusion"] == "passed" and cid in assigned:
            ensure(result == "supported" and (checks[cid]["priority"] != "high" or method == "independent"),
                   "passed review has an unsupported or non-independent responsibility", "review_quality")
        if "regression" in check:
            regression = shape(check["regression"], ("finding_id", "kind"))
            fid = regression["finding_id"]
            ensure(fid in ids, "regression finding is not linked", "review_quality")
            kind = choices(regression["kind"], ("original", "sibling", "preserved"), "regression kind")
            ensure(result == "supported", "fixed finding regression is not supported", "review_quality")
            regressions.setdefault(fid, set()).add(kind)
    ensure(assigned <= seen and independent, "assigned checks and an actual independent check required", "review_quality")
    for fid, finding in findings.items():
        if finding["disposition"] == "fixed":
            ensure({"original", "sibling"} <= regressions.get(fid, set()), "fixed finding needs original and sibling supported evidence", "review_quality")
    current = [report_value(store, row) for row in view.select("review", subject=view.requirements["id"])] + [report]
    if len(current) == count:
        dispositions = {}
        for item in current:
            for finding in item.get("findings", []):
                fid = finding["id"]
                state = tuple(finding[field] for field in ("class_id", "severity", "disposition", "critical_unknown"))
                ensure(fid not in dispositions or dispositions[fid] == state, "review group has conflicting finding dispositions", "review_quality")
                dispositions[fid] = state
        ensure({fid for fid, f in ledger.items() if f["disposition"] == "open"} <= dispositions.keys(),
               "historical open finding disappeared from the group", "review_quality")
        if all(item["conclusion"] == "passed" for item in current):
            ensure(all(c["result"] == "supported" for item in current for c in item["quality"]["checks"]),
                   "review group has conflicting or incomplete check results", "review_quality")


def coverage(store, view):
    requirement = view.requirements
    base = {"requirements": requirement["id"], "version": requirement["version"], "plan_sha256": None,
            "state": "legacy", "coverage": {"numerator": None, "denominator": None},
            "high_coverage": {"numerator": None, "denominator": None}, "checks": [], "gaps": [], "limitations": []}
    plan = load_plan(store, requirement)
    if plan is None:
        return base
    reports = [report_value(store, row) for row in view.select("review", subject=requirement["id"])]
    by_reviewer = {r["reviewer"].casefold(): r for r in reports}
    checks, gaps, complete, high_complete = [], [], 0, 0
    for check in plan["checks"]:
        obligations = []
        for assignment in plan["assignments"]:
            if check["id"] not in assignment["check_ids"]:
                continue
            report = by_reviewer.get(assignment["reviewer"].casefold())
            actual = next((c for c in report["quality"]["checks"] if c["case_id"] == check["id"]), None) if report else None
            fulfilled = bool(actual and actual["result"] == "supported" and
                             (check["priority"] != "high" or actual["method"] == "independent"))
            row = {"reviewer": assignment["reviewer"], "result": actual["result"] if actual else "missing_report",
                   "method": actual["method"] if actual else None, "reason": actual["reason"] if actual else "No current review registered",
                   "fulfilled": fulfilled}
            obligations.append(row)
            if not fulfilled:
                gaps.append({"case_id": check["id"], "priority": check["priority"], **row})
        done = all(row["fulfilled"] for row in obligations)
        complete += done
        high_complete += done and check["priority"] == "high"
        checks.append({**check, "responsibilities": obligations, "complete": done})
    state = "planned" if not reports else "in_progress"
    conclusions = {r["conclusion"] for r in reports}
    if "needs_clarification" in conclusions:
        state = "needs_clarification"
    elif "needs_revision" in conclusions:
        state = "needs_revision"
    elif view.passed(requirement):
        state = "passed"
    previous = previous_requirement(view)
    old_plan = load_plan(store, previous) if previous else None
    return {**base, "plan_sha256": requirement["data"]["review_plan"]["sha256"], "state": state,
            "coverage": {"numerator": complete, "denominator": len(checks)},
            "high_coverage": {"numerator": high_complete, "denominator": sum(c["priority"] == "high" for c in checks)},
            "checks": checks, "gaps": gaps, "exclusions": plan["exclusions"],
            "scope_changes": scope_changes(old_plan, plan), "revision": plan.get("revision"),
            "previous_plan_sha256": previous["data"].get("review_plan", {}).get("sha256") if previous else None,
            "limitations": [r["quality"]["limitations"] for r in reports],
            "meaning": "Registered evidence and responsibilities only; semantic sufficiency remains the independent reviewers' judgment."}


def markdown(result):
    lines = ["# Requirements review coverage", "", f"State: {result['state']}",
             f"Requirements: {result['requirements']} / {result['version']}", f"Plan SHA256: {result['plan_sha256']}", ""]
    lines.append(f"Previous plan SHA256: {result.get('previous_plan_sha256')}")
    for name in ("coverage", "high_coverage"):
        value = result[name]
        lines.append(f"{name}: {value['numerator']}/{value['denominator']} (counts; no probability of correctness)")
    lines.extend(["", "## Responsibilities and gaps", ""])
    for check in result["checks"]:
        lines.extend([f"- {check['id']} [{check['priority']}]: {check['contract']}", f"  Expected: {check['expected']}"])
        lines.extend(f"  - {r['reviewer']}: {r['result']} / {r['method']}; {r['reason']}" for r in check["responsibilities"])
    if not result["checks"]:
        lines.append("Legacy: no frozen plan; coverage is undefined.")
    lines.extend(["", "## Scope changes", "", json.dumps({"changes": result.get("scope_changes", []), "revision": result.get("revision"),
                                                        "exclusions": result.get("exclusions", {})}, ensure_ascii=False, indent=2),
                  "", "## Limitations", "", *result["limitations"], "", result.get("meaning", "Legacy contract only.")])
    return "\n".join(lines) + "\n"


def main():
    from .command import status
    from .store import Store

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with Store(args.store) as store, store.transaction():
        current = status(store, store.project(args.project), args.spec)["current"]
        ensure(len(current) == 1, "requirements review is not registered", "reference")
        rendered = markdown(current[0]["requirements_review"])
    target = args.output.parent.resolve(strict=True) / args.output.name
    resolved = target.resolve(strict=False)
    ensure(target.suffix.lower() == ".md" and not resolved.is_relative_to(args.store.resolve())
           and not target.exists() and not target.is_symlink(), "report output must be a new Markdown file outside the store", "scope")
    with target.open("x", encoding="utf-8", newline="\n") as output:
        output.write(rendered)
    print(json.dumps({"output": str(target), "requirements": current[0]["requirements_review"]["requirements"]}))


if __name__ == "__main__":
    main()
