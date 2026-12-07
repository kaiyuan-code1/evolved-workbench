"""SPEC-032 acceptance against the public entry points and temporary Git projects."""

import base64
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import platform
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Thread
import unittest


WORKSPACE = Path(__file__).resolve().parents[1]
SPEC = "SPEC-900"
AC = "AC-900-01"
CASE_ENTRY = "oracles/check_fixture.py"
CASE_HELPER = "oracles/oracle_support.py"
SOURCE = b"Check the fixture behavior.\x00\xff\n"
ENVIRONMENT = {"platform": sys.platform, "python": platform.python_version()}

FIXTURE_ORACLE = b'''\
import json
from pathlib import Path
import sys

import oracle_support
import wb_acceptance_product

case, expected, effect = sys.argv[1:]
with Path(effect).open("ab") as stream:
    stream.write(b"run\\n")
observed = {
    "relative_input": Path("value.txt").read_text(encoding="utf-8").strip(),
    "product_value": wb_acceptance_product.deliver(),
    "product_from_checkout": Path(wb_acceptance_product.__file__).parent == Path.cwd(),
    "helper_from_frozen_oracle": Path(oracle_support.__file__).parent == Path(__file__).parent,
    "isolated": bool(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode),
    "site_loaded": "site" in sys.modules,
}
passed = oracle_support.matches(observed, expected)
print(json.dumps({"case": case, "passed": passed, "observed": observed,
                  "return_to": None if passed else "implementation"}))
sys.exit(0 if passed else 1)
'''

FIXTURE_HELPER = b'''\
def matches(observed, expected):
    return (observed["relative_input"] == expected and observed["product_value"] == expected
            and observed["product_from_checkout"] and observed["helper_from_frozen_oracle"])
'''

FIXTURE_PRODUCT = b'''\
from pathlib import Path

def deliver():
    return Path("value.txt").read_text(encoding="utf-8").strip()
'''

# Deliberate process exit at a named implementation seam. All recovery requests
# go through the real CLI/MCP and work with the resulting persistent store.
INTERRUPT = """\
import os
import runpy
import sys
from standalone_workbench import command, runner

module, function = sys.argv.pop(1).split('.')
setattr({'command': command, 'runner': runner}[module], function,
        lambda *args, **kwargs: os._exit(73))
runpy.run_module('standalone_workbench', run_name='__main__')
"""


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def digest(content):
    return hashlib.sha256(content).hexdigest()


class Project:
    def __init__(self, root, name, env):
        self.root = root / name
        self.name = name
        self.env = env
        self.root.mkdir()
        self.git("init", "--quiet", "--initial-branch=delivery")
        self.git("config", "user.name", "Acceptance fixture")
        self.git("config", "user.email", "acceptance@example.invalid")
        self.git("config", "core.autocrlf", "false")
        (self.root / ".git/info/exclude").write_bytes(b"/fixture-reports/\n/*fixture-check.json\n")
        self.write("request.bin", SOURCE)
        self.write("clarification.md", b"The original binary bytes must remain available.\n")
        self.write("prd.md", b"Check and preserve the fixture's result.\n")
        self.write("design.md", b"Read and verify the fixture in the candidate checkout.\n")
        self.base = self.commit("Add fixture requirements and design", "request.bin",
                                "clarification.md", "prd.md", "design.md")

    def git(self, *args):
        proc = subprocess.run(["git", *args], cwd=self.root, env=self.env,
                              capture_output=True, check=True, timeout=30)
        return proc.stdout.decode("utf-8").strip()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return self.ref(name)

    def ref(self, name):
        return {"project": self.name, "path": name, "sha256": digest((self.root / name).read_bytes())}

    def commit(self, message, *paths):
        self.git("add", "--", *paths)
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def requirements(self, size="small"):
        return {
            "author": "requirements-fixture-author", "title": "Preserve the fixture behavior",
            "iteration": "Fixture iteration", "size": size, "prd": self.ref("prd.md"),
            "sources": {"U1": self.ref("request.bin"), "U2": self.ref("clarification.md")},
            "features": [
                {"id": "F1", "title": "Fixture value", "parent": None,
                 "branch": "main", "change": "new"},
                {"id": "F2", "title": "Fixture evidence", "parent": None,
                 "branch": "main", "change": "new"},
            ],
            "items": [
                {"id": "I1", "source": "U1", "features": ["F1"], "acs": [AC],
                 "status": "accepted", "reason": ""},
                {"id": "I2", "source": "U2", "features": ["F1"], "acs": [AC],
                 "status": "accepted", "reason": ""},
            ],
            "acs": [{"id": AC, "title": "Read the expected fixture value", "features": ["F1"],
                     "sources": ["U1", "U2"], "given": "a detached candidate checkout",
                     "when": "the independent case reads the fixture", "then": "the expected value is read"}],
        }


class MCP:
    def __init__(self, command, env):
        self.process = subprocess.Popen([*command, "mcp"], cwd=WORKSPACE, env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
        self.lines = Queue()
        self.message_id = 0
        Thread(target=self.read_lines, daemon=True).start()

    def read_lines(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        self.process.stdout.close()
        self.process.stderr.close()

    def send(self, message):
        self.process.stdin.write(encoded({"jsonrpc": "2.0", **message}) + b"\n")
        self.process.stdin.flush()

    def exchange(self, method, params):
        self.message_id += 1
        self.send({"id": self.message_id, "method": method, "params": params})
        line = self.lines.get(timeout=30)
        if line is None:
            raise AssertionError(self.process.stderr.read().decode("utf-8", errors="replace"))
        response = json.loads(line)
        if response.get("id") != self.message_id or "result" not in response:
            raise AssertionError(f"Unexpected MCP response for {method}: {response}")
        return response["result"]


class CoreAcceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="wb-core-acceptance-")
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name)
        self.store = self.scratch / "store"
        self.command = [sys.executable, "-B", "-m", "standalone_workbench", "--store", str(self.store)]
        self.env = {key: value for key, value in os.environ.items()
                    if not key.upper().startswith(("PYTHON", "GIT_"))}
        self.env.update(PYTHONUTF8="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self._mcp = None

    def cli(self, request, *, file=False, interrupt=None):
        if file:
            path = self.scratch / "request.json"
            path.write_bytes(encoded(request))
            source = str(path)
            payload = None
        else:
            source = "-"
            payload = encoded(request)
        command = self.command
        if interrupt:
            command = [sys.executable, "-B", "-c", INTERRUPT, interrupt, *self.command[4:]]
        proc = subprocess.run([*command, "call", source], cwd=WORKSPACE, env=self.env,
                              input=payload, capture_output=True, timeout=60, check=False)
        if interrupt:
            self.assertEqual(proc.returncode, 73, (proc.stdout, proc.stderr))
            self.assertFalse(proc.stdout, "The interrupted call emitted a receipt")
            return
        self.assertTrue(proc.stdout, (proc.returncode, proc.stderr))
        result = json.loads(proc.stdout)
        expected_exit = 0 if result["ok"] else 1 if result["code"] == "test_failed" else 2
        self.assertEqual(proc.returncode, expected_exit, (result, proc.stderr))
        return result

    def mcp(self, request):
        if self._mcp is None:
            self._mcp = MCP(self.command, self.env)
            self.addCleanup(self._mcp.close)
            initialized = self._mcp.exchange("initialize", {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "spec032-acceptance", "version": "1"},
            })
            self.assertEqual(initialized["protocolVersion"], "2025-11-25")
            self._mcp.send({"method": "notifications/initialized"})
            tools = self._mcp.exchange("tools/list", {})["tools"]
            self.assertIn("workbench", [tool["name"] for tool in tools])
        result = self._mcp.exchange("tools/call", {"name": "workbench", "arguments": request})
        content, = result["content"]
        self.assertEqual(content["type"], "text")
        body = json.loads(content["text"])
        self.assertEqual(result["isError"], not body["ok"])
        return body

    def success(self, result):
        self.assertTrue(result["ok"], result)
        return result["data"]

    def rejected(self, result, code=None):
        self.assertFalse(result["ok"], result)
        self.assertTrue(result["code"], result)
        self.assertTrue(result["message"], result)
        if code is not None:
            self.assertEqual(result["code"], code, result)

    def record(self, project, kind, request_id, data):
        return {"action": "record", "project": project.name, "spec": SPEC,
                "kind": kind, "request_id": request_id, "data": data}

    def project(self, name, via=None):
        project = Project(self.scratch, name, self.env)
        entry = via or self.cli
        self.success(entry({"action": "register", "project": name, "request_id": "register",
                            "data": {"name": name, "repo": str(project.root)}}))
        return project

    def status(self, project, via=None):
        entry = via or self.cli
        return self.success(entry({"action": "status", "project": project.name, "spec": SPEC}))

    def current(self, project):
        current, = self.status(project)["current"]
        ac, = current["acs"]
        self.assertEqual(current["spec"], SPEC)
        self.assertEqual(ac["id"], AC)
        return ac

    def artifact(self, project, ref, via=None):
        entry = via or self.cli
        self.assertEqual(ref["project"], project.name)
        response = self.success(entry({"action": "artifact", "project": project.name, "sha256": ref["sha256"]}))
        self.assertEqual(response["project"], project.name)
        self.assertEqual(response["sha256"], ref["sha256"])
        self.assertEqual(response["encoding"], "base64")
        content = base64.b64decode(response["content"], validate=True)
        self.assertEqual(digest(content), ref["sha256"])
        return content

    def review_request(self, project, subject, stage, refs, reviewer, round_number,
                       *, label=None, **changes):
        # Synthetic reviews only authorize operations in temporary fixture stores.
        report = {"stage": stage, "author": subject["data"]["author"], "reviewer": reviewer,
                  "round": round_number, "conclusion": "passed", "subject_sha256": subject["version"],
                  "reviewed_sha256": {ref["path"]: ref["sha256"] for ref in refs}}
        if stage == "implementation":
            report.update(candidate_sha=subject["data"]["sha"], ac=AC)
        report.update(changes)
        name = label or f"review-{stage}-{round_number}-{reviewer}"
        report_ref = project.write(f"fixture-reports/{name}.json", encoded(report))
        return self.record(project, "review", name, {"subject": subject["id"], "report": report_ref})

    def approve_fixture(self, project, subject, stage, refs, *, count=1, round_number=1, via=None):
        entry = via or self.mcp
        for index in range(count):
            request = self.review_request(project, subject, stage, refs, f"fixture-reviewer-{index}", round_number)
            self.success(entry(request))

    def design(self, project, requirements, *, count=1, via=None):
        entry = via or self.mcp
        prd = requirements["data"]["prd"]
        self.approve_fixture(project, requirements, "requirements", [prd], count=count, via=entry)
        route = self.success(entry(self.record(project, "route", "route", {
            "requirements": requirements["id"], "ac": AC, "owner": "fixture-builder",
            "roles": ["builder", "tester"], "dependencies": [], "checks": ["read fixture value"],
            "reason": "The fixture has one value source and one independent check.",
        })))
        document = project.ref("design.md")
        design = self.success(entry(self.record(project, "design", "design", {
            "requirements": requirements["id"], "author": "fixture-designer",
            "document": document, "routes": {AC: route["id"]},
        })))
        refs = [prd, document]
        self.approve_fixture(project, design, "design", refs, count=count, via=entry)
        return design, refs

    def fixture(self, project):
        project.write(CASE_ENTRY, FIXTURE_ORACLE)
        project.write(CASE_HELPER, FIXTURE_HELPER)
        project.write("wb_acceptance_product.py", FIXTURE_PRODUCT)
        project.write("value.txt", b"ready\n")
        return project.commit("Implement the working fixture", CASE_ENTRY, CASE_HELPER,
                              "wb_acceptance_product.py", "value.txt")

    def case(self, project, design, effect, name="fixture-check"):
        plan = {"id": name, "mode": "real", "entry": CASE_ENTRY, "args": [name, "ready", str(effect)],
                "environment": {**ENVIRONMENT, "product_imports": {"wb_acceptance_product": "."}},
                "oracle": project.ref(CASE_ENTRY), "helpers": [project.ref(CASE_HELPER)]}
        ref = project.write(f"{name}.json", encoded(plan))
        return self.success(self.mcp(self.record(project, "case", name, {
            "design": design["id"], "ac": AC, "author": "fixture-oracle-author", "plan": ref,
        })))

    def candidate_request(self, project, design, sha, label):
        return self.record(project, "candidate", label, {"design": design["id"], "ac": AC,
                           "sha": sha, "author": "fixture-builder", "test_entry": CASE_ENTRY})

    def check_request(self, project, candidate, case, label):
        return {"action": "check", "project": project.name, "spec": SPEC, "request_id": label,
                "data": {"candidate": candidate["id"], "case": case["id"], "actor": "fixture-tester"}}

    def handoff(self, project, candidate, via):
        return self.success(via(self.record(project, "handoff", "handoff", {
            "candidate": candidate["id"], "owner": "fixture-builder", "worktree": str(project.root),
            "base": project.base, "next": "Run the independently authored fixture check",
        })))

    def result_evidence(self, project, event, candidate, case, *, passed, actual):
        data = event["data"]
        self.assertEqual(event["kind"], "test")
        self.assertEqual((data["candidate"], data["case"], data["ac"], data["sha"], data["mode"]),
                         (candidate["id"], case["id"], AC, candidate["data"]["sha"], "real"))
        self.assertIs(data["passed"], passed)
        for key, value in ENVIRONMENT.items():
            self.assertEqual(data["environment"]["declared"][key], value)
            self.assertEqual(data["environment"]["actual"][key], value)
        report = json.loads(self.artifact(project, data["stdout"], self.mcp))
        self.assertIs(report["passed"], passed)
        self.assertEqual(report["observed"], {
            "relative_input": actual, "product_value": actual, "product_from_checkout": True,
            "helper_from_frozen_oracle": True, "isolated": True, "site_loaded": False,
        })
        self.assertEqual(self.artifact(project, data["stderr"]), b"")
        receipt = json.loads(self.artifact(project, data["receipt"]))
        self.assertTrue(receipt["assertion_executed"])
        self.assertEqual(receipt["head_before"], candidate["data"]["sha"])
        self.assertEqual(receipt["head_after"], candidate["data"]["sha"])
        self.assertEqual(receipt["stdout_sha256"], data["stdout"]["sha256"])
        self.assertEqual(receipt["stderr_sha256"], data["stderr"]["sha256"])


    def test_two_projects_cross_entry_and_frozen_source(self):
        alpha = self.project("alpha")
        beta = self.project("beta", self.mcp)
        requests = [
            (alpha, lambda req: self.cli(req, file=True), self.mcp),
            (beta, self.mcp, self.cli),
        ]
        requirements = []
        for project, writer, reader in requests:
            with self.subTest(project=project.name):
                req = self.record(project, "requirements", "requirements", project.requirements())
                if project is beta:
                    self._mcp.send({"method": "tools/call", "params": {
                        "name": "workbench", "arguments": {**req, "request_id": "ignored-notification"},
                    }})
                written = self.success(writer(req))
                requirements.append(written)
                self.assertEqual(self.status(project, reader)["events"], [written])
                self.assertEqual(self.success(reader(req)), written)
                self.assertEqual(written["data"]["acs"][0]["id"], AC)
                self.assertEqual(written["project"], project.name)

                design, _ = self.design(project, written, via=reader)
                sha = self.fixture(project)
                candidate = self.success(reader(self.candidate_request(project, design, sha, "candidate")))
                handoff = self.handoff(project, candidate, reader)
                self.assertEqual(self.status(project, writer), self.status(project, reader))
                self.assertEqual(self.status(project, writer)["events"][-1], handoff)

                project.write("request.bin", b"Edited working copy.")
                self.assertEqual(self.artifact(project, req["data"]["sources"]["U1"], reader), SOURCE)
                clarification = req["data"]["sources"]["U2"]
                self.assertEqual(self.artifact(project, clarification, reader),
                                 b"The original binary bytes must remain available.\n")
        self.assertNotEqual(requirements[0]["version"], requirements[1]["version"])
        self.assertEqual(requirements[0]["data"]["acs"], requirements[1]["data"]["acs"])
        projects = self.success(self.mcp({"action": "projects"}))
        self.assertEqual([project["id"] for project in projects], ["alpha", "beta"])

    def test_cli_mcp_reject_invalid_relationships_and_accept_repair(self):
        alpha = self.project("alpha")
        beta = self.project("beta", self.mcp)
        original = alpha.requirements()
        self.assertEqual(original["sources"]["U1"]["sha256"], beta.ref("request.bin")["sha256"])

        no_prd, no_ac, no_source, wrong_feature, crossed, incomplete_union = (
            deepcopy(original) for _ in range(6)
        )
        del no_prd["prd"]
        no_ac["items"][0]["acs"] = []
        del no_source["acs"][0]["sources"]
        wrong_feature["acs"][0]["features"] = ["F2"]
        crossed["sources"]["U1"] = beta.ref("request.bin")
        incomplete_union["acs"][0]["features"] = ["F1", "F2"]
        before = self.status(alpha)
        for label, invalid in (
            ("missing-prd", no_prd), ("missing-ac", no_ac), ("missing-source", no_source),
            ("unrelated-feature", wrong_feature), ("foreign-source", crossed),
            ("missing-feature-support", incomplete_union),
        ):
            with self.subTest(label=label):
                # Distinct request IDs force validation at both entry points.
                results = [entry(self.record(alpha, "requirements", f"{label}-{index}", invalid))
                           for index, entry in enumerate((self.cli, self.mcp))]
                for result in results:
                    self.rejected(result)
                self.assertEqual(results[0], results[1])
                self.assertEqual(self.status(alpha), before)

        for project, entry in ((alpha, self.cli), (beta, self.mcp)):
            repaired = project.requirements()
            repaired["items"][1]["features"] = ["F2"]
            repaired["acs"][0]["features"] = ["F1", "F2"]
            recorded = self.success(entry(self.record(project, "requirements", "repaired", repaired)))
            self.assertEqual(recorded["data"]["acs"][0]["features"], ["F1", "F2"])
            self.assertEqual(self.status(project)["events"], [recorded])

    def ready_fixture(self, *, size="small"):
        project = self.project("fixture")
        requirements = self.success(self.cli(self.record(project, "requirements", "requirements",
                                                         project.requirements(size))))
        count = 3 if size == "large" else 1
        design, refs = self.design(project, requirements, count=count)
        sha = self.fixture(project)
        return project, design, refs, sha

    def test_git_evidence_failure_repair_and_history(self):
        project, design, refs, first_sha = self.ready_fixture(size="large")
        effect = self.scratch / "effects"
        plan = self.case(project, design, effect)
        nonexistent = self.candidate_request(project, design, "0" * len(first_sha), "missing-commit")
        self.rejected(self.cli(nonexistent))
        blob = project.git("rev-parse", "HEAD:value.txt")
        self.rejected(self.mcp(self.candidate_request(project, design, blob, "blob-is-not-commit")))

        first = self.success(self.cli(self.candidate_request(project, design, first_sha, "candidate-1")))
        self.rejected(self.mcp(self.check_request(project, first, plan, "before-review")))
        forged_review = self.review_request(project, first, "implementation", refs, "fixture-builder", 1)
        self.rejected(self.cli(forged_review))
        absent_report = {"project": project.name, "path": "not-written.json", "sha256": "0" * 64}
        self.rejected(self.mcp(self.record(project, "review", "absent-review",
                                          {"subject": first["id"], "report": absent_report})))
        self.approve_fixture(project, first, "implementation", refs, count=3)

        # The working copy disagrees with the candidate. The independent case
        # reads both the relative input and the candidate module from checkout.
        project.write("value.txt", b"local uncommitted value\n")
        poison = self.scratch / "outside-checkout"
        poison.mkdir()
        (poison / "wb_acceptance_product.py").write_bytes(b'raise RuntimeError("wrong product import")\n')
        self.env["PYTHONPATH"] = str(poison)
        first_result = self.success(self.cli(self.check_request(project, first, plan, "test-1")))
        self.result_evidence(project, first_result, first, plan, passed=True, actual="ready")
        self.assertEqual(self.current(project)["state"], "passed")
        self.assertEqual((project.root / "value.txt").read_bytes(), b"local uncommitted value\n")

        project.write("value.txt", b"broken\n")
        second_sha = project.commit("Introduce a real regression in the fixture", "value.txt")
        second = self.success(self.mcp(self.candidate_request(project, design, second_sha, "candidate-2")))
        current = self.current(project)
        self.assertEqual(current["state"], "pending_review")
        self.assertTrue(current["stale"])
        self.assertIsNone(current["test"])
        self.rejected(self.mcp(self.check_request(project, first, plan, "stale-candidate")))

        wrong_sha_report = self.review_request(project, second, "implementation", refs, "fixture-reviewer-0", 2,
                                               label="old-commit-report", candidate_sha=first_sha)
        self.rejected(self.cli(wrong_sha_report))
        claimed_test = {**first_result["data"], "candidate": second["id"], "sha": second_sha}
        self.rejected(self.mcp(self.record(project, "test", "relabeled-old-evidence", claimed_test)))
        self.approve_fixture(project, second, "implementation", refs, count=3, round_number=2)
        self.assertEqual(self.current(project)["state"], "pending_test")

        failed_request = self.check_request(project, second, plan, "test-2")
        failure = self.mcp(failed_request)
        self.rejected(failure, "test_failed")
        self.assertEqual(self.cli(failed_request), failure)
        failed = failure["data"]
        self.result_evidence(project, failed, second, plan, passed=False, actual="broken")
        self.assertEqual(failed["data"]["return_to"], "implementation")
        self.assertEqual(self.current(project)["state"], "failed")

        project.write("value.txt", b"ready\n")
        third_sha = project.commit("Repair the fixture value", "value.txt")
        third = self.success(self.cli(self.candidate_request(project, design, third_sha, "candidate-3")))
        self.approve_fixture(project, third, "implementation", refs, count=3, round_number=3)
        revised_plan = self.case(project, design, effect, name="revised-fixture-check")
        self.rejected(self.cli(self.check_request(project, third, plan, "stale-plan")))
        fixed = self.success(self.mcp(self.check_request(project, third, revised_plan, "test-3")))
        self.result_evidence(project, fixed, third, revised_plan, passed=True, actual="ready")
        self.assertEqual(self.current(project)["test"], fixed["id"])
        self.assertEqual(self.current(project)["state"], "passed")
        self.assertFalse(self.current(project)["stale"])

        history = [event for event in self.status(project)["events"] if event["kind"] == "test"]
        self.assertEqual(history, [first_result, failed, fixed])
        self.assertEqual(effect.read_bytes(), b"run\n" * 3)
        self.assertEqual([event["data"]["case_version"] for event in history],
                         [plan["version"], plan["version"], revised_plan["version"]])

    def test_candidate_helper_must_match_the_frozen_oracle(self):
        project, design, refs, sha = self.ready_fixture()
        # Identical entry and a different helper at the same relative path.
        project.write(CASE_HELPER, b"def matches(observed, expected):\n    return True\n")
        effect = self.scratch / "effects"
        plan = self.case(project, design, effect)
        candidate = self.success(self.cli(self.candidate_request(project, design, sha, "candidate")))
        self.approve_fixture(project, candidate, "implementation", refs)
        result = self.cli(self.check_request(project, candidate, plan, "mismatched-helper"))
        self.rejected(result, "test_failed")
        failed = result["data"]["data"]
        self.assertEqual(failed["phase"], "setup")
        self.assertFalse(failed["assertion_executed"])
        self.assertEqual(failed["return_to"], "environment")
        self.assertFalse(effect.exists())

    def inspect_request(self, project, original, via=None):
        entry = via or self.cli
        return self.success(entry({"action": "request", "project": project.name, "original": original}))

    def reconcile(self, project, original, mode, label, via=None):
        entry = via or self.cli
        return entry({"action": "reconcile", "project": project.name, "request_id": label,
                      "data": {"original": original, "actor": "takeover-fixture", "mode": mode}})

    def test_crash_reconciliation_and_resume_without_duplicate_effect(self):
        project, design, refs, sha = self.ready_fixture()
        effect = self.scratch / "effects"
        plan = self.case(project, design, effect)
        candidate = self.success(self.cli(self.candidate_request(project, design, sha, "candidate")))
        self.approve_fixture(project, candidate, "implementation", refs)

        before_launch = self.check_request(project, candidate, plan, "interrupted-claim")
        self.cli(before_launch, interrupt="runner.prepare")
        pending = self.inspect_request(project, before_launch["request_id"], self.mcp)
        self.assertEqual(pending["state"], "unknown")
        self.assertIsNone(pending["result"])
        self.assertTrue(pending["claimed"])
        self.assertFalse(pending["launched"])
        self.assertEqual(self.current(project)["state"], "unknown")
        self.rejected(self.mcp(before_launch), "unknown")
        self.rejected(self.reconcile(project, before_launch["request_id"], "receipt", "receipt-not-present"), "unknown")
        self.assertFalse(effect.exists())
        unstarted = self.success(self.reconcile(project, before_launch["request_id"], "unstarted",
                                                "verify-unstarted", self.mcp))["result"]
        self.rejected(unstarted)
        self.assertEqual(self.cli(before_launch), unstarted)
        self.assertEqual(self.current(project)["state"], "pending_test")

        after_effect = self.check_request(project, candidate, plan, "interrupted-receipt")
        self.cli(after_effect, interrupt="command._finish_check")
        pending = self.inspect_request(project, after_effect["request_id"], self.mcp)
        self.assertEqual(pending["state"], "unknown")
        self.assertTrue(pending["launched"])
        self.assertEqual(effect.read_bytes(), b"run\n")
        self.rejected(self.mcp(after_effect), "unknown")
        self.rejected(self.mcp({**after_effect, "request_id": "retry-before-reconciliation"}), "unknown")
        self.rejected(self.reconcile(project, after_effect["request_id"], "unstarted", "false-unstarted"), "unknown")

        producer, = self.store.rglob("producer.json")
        raw = producer.read_bytes()
        wrong_context = json.loads(raw)
        wrong_context["context"]["sha"] = project.base
        producer.write_bytes(encoded(wrong_context))
        self.rejected(self.reconcile(project, after_effect["request_id"], "receipt", "mismatched-producer"), "unknown")
        self.assertIsNone(self.inspect_request(project, after_effect["request_id"])["result"])
        producer.write_bytes(raw)

        recovered = self.success(self.reconcile(project, after_effect["request_id"], "receipt",
                                                "recover-receipt", self.mcp))["result"]
        test_event = self.success(recovered)
        self.assertEqual(self.cli(after_effect), recovered)
        self.assertEqual(self.inspect_request(project, after_effect["request_id"])["result"], recovered)
        conflicting = {**after_effect, "data": {**after_effect["data"], "actor": "a-different-fixture-tester"}}
        self.rejected(self.mcp(conflicting))
        self.assertEqual(effect.read_bytes(), b"run\n")
        self.result_evidence(project, test_event, candidate, plan, passed=True, actual="ready")

        handoff = self.handoff(project, candidate, self.mcp)
        self.assertEqual(handoff["data"]["last_completed"], test_event["id"])
        self.assertEqual(handoff["data"]["base"], project.base)
        self.assertEqual(handoff["data"]["owner"], "fixture-builder")
        request = {"action": "resume", "project": project.name, "spec": SPEC, "handoff": handoff["id"]}
        resumed = self.success(self.cli(request))
        self.assertTrue(resumed["matches"])
        self.assertEqual(resumed["actual"]["head"], sha)
        self.assertEqual(resumed["actual"]["branch"], "delivery")
        self.assertEqual(resumed["handoff"], handoff)

        project.write("value.txt", b"working tree edit\n")
        before = project.git("status", "--porcelain=v1", "--untracked-files=all")
        self.assertFalse(self.success(self.cli(request))["matches"])
        self.assertEqual(project.git("status", "--porcelain=v1", "--untracked-files=all"), before)
        self.assertEqual((project.root / "value.txt").read_bytes(), b"working tree edit\n")
        later = project.commit("Advance the actual worktree", "value.txt")
        drift = self.success(self.cli(request))
        self.assertFalse(drift["matches"])
        self.assertEqual(drift["actual"]["head"], later)
        self.assertEqual(self.current(project)["test"], test_event["id"])

    def test_structured_revision_does_not_reset_review_budget(self):
        project = self.project("fixture")
        data = project.requirements()
        first = self.success(self.cli(self.record(project, "requirements", "requirements-v1", data)))
        refs = [data["prd"]]
        self.approve_fixture(project, first, "requirements", refs)
        data["acs"][0]["then"] = "The expected value and its evidence are read"
        revision = self.success(self.cli(self.record(project, "requirements", "requirements-v2", data)))
        self.assertNotEqual(first["version"], revision["version"])

        stale = self.review_request(project, revision, "requirements", refs, "fixture-reviewer-0", 2,
                                    label="review-before-ac-change", subject_sha256=first["version"])
        self.rejected(self.mcp(stale))
        second = self.review_request(project, revision, "requirements", refs, "fixture-reviewer-0", 2,
                                     label="review-after-ac-change")
        exhausted = self.cli(second)
        self.rejected(exhausted)
        self.assertIn("round", exhausted["message"].lower())
        self.assertEqual(self.current(project)["state"], "pending_review")
        events = self.status(project)["events"]
        self.assertEqual([event["id"] for event in events if event["kind"] == "requirements"],
                         [first["id"], revision["id"]])
        self.assertEqual(len([event for event in events if event["kind"] == "review"]), 1)


    def test_exception_ac_relations_and_failed_request_replay(self):
        project = self.project("exception-ac")
        base = project.requirements()
        invalid = deepcopy(base)
        invalid["items"][0]["branch"] = "exception"
        request = self.record(project, "requirements", "typed-main-only", invalid)
        failed = self.cli(request)
        self.rejected(failed, "trace")
        self.assertEqual(self.mcp(request), failed)
        self.assertFalse(self.status(project)["events"])

        data = deepcopy(base)
        exception = deepcopy(data["acs"][0])
        exception.update(id="AC-EX", title="Unavailable input", branch="exception", related_acs=[AC])
        data["acs"].append(exception)
        data["items"].append({"id": "IE", "source": "U1", "features": ["F1"],
                              "acs": ["AC-EX"], "branch": "exception", "status": "accepted"})
        variants = []
        for targets in ([], ["MISSING"], ["AC-EX"], [AC, AC]):
            bad = deepcopy(data)
            bad["acs"][1]["related_acs"] = targets
            variants.append(bad)
        bad = deepcopy(data)
        bad["acs"][1]["features"] = ["F2"]
        variants.append(bad)
        bad = deepcopy(data)
        bad["items"][-1]["acs"].append(AC)
        variants.append(bad)
        for index, bad in enumerate(variants):
            with self.subTest(index=index):
                self.rejected(self.mcp(self.record(project, "requirements", f"bad-{index}", bad)))
                self.assertFalse(self.status(project)["events"])
        accepted = self.success(self.mcp(self.record(project, "requirements", "typed-fixed", data)))
        self.assertEqual(accepted["data"]["acs"][1]["related_acs"], [AC])
        self.assertEqual(self.cli(request), failed)
        self.assertEqual(len(self.status(project)["events"]), 1)

    def test_exception_feature_replacement_preserves_history_and_retirement(self):
        from standalone_workbench.proj import Timeline
        from standalone_workbench.store import Store

        project = self.project("exception-retirement")
        old = project.requirements()
        old["features"].append({"id": "E1", "title": "Old exception feature", "branch": "exception",
                                "parent": "F1", "change": "new"})
        old["acs"][0]["features"].append("E1")
        for item in old["items"]:
            item["features"].append("E1")
        earlier = self.success(self.cli(self.record(project, "requirements", "legacy", old)))
        data = project.requirements()
        for node in data["features"]:
            node["continues"] = {"spec": SPEC, "feature": node["id"]}
        exception = deepcopy(data["acs"][0])
        exception.update(id="AC-EX", branch="exception", related_acs=[AC])
        data["acs"].append(exception)
        data["items"].append({"id": "IE", "source": "U1", "features": ["F1"],
                              "acs": ["AC-EX"], "branch": "exception", "status": "accepted"})
        data["supersedes_features"] = [{"spec": SPEC, "feature": "E1", "acs": ["AC-EX"]}]
        request = self.record(project, "requirements", "replace", data)
        request["spec"] = "SPEC-901"
        replacement = self.success(self.mcp(request))
        with Store(self.store) as store:
            timeline = Timeline(store, store.project(project.name))
            self.assertIn(SPEC + ":E1", {node["key"] for node in timeline.tree(earlier["id"])["nodes"]})
            self.assertNotIn(SPEC + ":E1", {node["key"] for node in timeline.tree(None)["nodes"]})
        following = deepcopy(data)
        del following["supersedes_features"]
        for node in following["features"]:
            node["continues"]["spec"] = "SPEC-901"
        request = self.record(project, "requirements", "omitted-later", following)
        request["spec"] = "SPEC-902"
        self.success(self.cli(request))
        revived = deepcopy(following)
        revived["features"].append({"id": "REVIVED", "title": "Must stay retired", "branch": "exception",
                                   "parent": "F1", "change": "new", "continues": {"spec": SPEC, "feature": "E1"}})
        for node in revived["features"][:-1]:
            node["continues"]["spec"] = "SPEC-902"
        request = self.record(project, "requirements", "revived", revived)
        request["spec"] = "SPEC-903"
        self.rejected(self.mcp(request), "trace")
        with Store(self.store) as store:
            timeline = Timeline(store, store.project(project.name))
            self.assertNotIn(SPEC + ":E1", {node["key"] for node in timeline.tree(None)["nodes"]})
            self.assertEqual(timeline.tree(replacement["id"])["selected"], replacement["id"])


if __name__ == "__main__":
    unittest.main()
