from contextlib import closing, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from standalone_workbench import activity, desktop_activity as desktop
from standalone_workbench.desktop_receipts import scoped_parents


PROJECT = "scope"
SPEC = "SPEC-1"
VERSION = "current"
BASE = 1_795_688_400
TOKEN = "19ae" * 8
OTHER_TOKEN = "dc40" * 8
PATH = "/root/worker"
EFFECTIVE_PATH = PATH + "__r2p_" + TOKEN


class DesktopActivityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.database = self.directory / desktop.DATABASE
        with closing(sqlite3.connect(self.directory / "workbench.sqlite3")) as db, db:
            db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, project, spec, kind, version, data)")
            db.execute("INSERT INTO events(project,spec,kind,version,data) VALUES(?,?,?,?,?)",
                       (PROJECT, SPEC, "requirements", VERSION,
                        json.dumps({"acs": [{"id": "AC-1"}, {"id": "AC-2"}]})))
        links = patch.object(activity, "desktop_links", return_value=[])
        self.links = links.start()
        self.addCleanup(links.stop)

    def enroll(self, at=0, **fields):
        body = {"version": VERSION, "task": "new-task", "role": "implementation", "action": "working",
                "acs": ["AC-1"], "parent": "parent", "parent_turn": "parent-turn", "path": PATH, **fields}
        with patch.object(desktop.time, "time", return_value=BASE + at):
            return desktop.enroll(self.directory, PROJECT, SPEC, body)

    def targets(self, at=0):
        with patch.object(desktop.time, "time", return_value=BASE + at):
            return desktop.targets(self.directory, PROJECT, SPEC)["bindings"]

    def read(self):
        return desktop.read_runs(self.directory, PROJECT, SPEC, VERSION)

    def sample(self, at, kind=None, turns=(), received=None, path=PATH):
        edge = {"id": "dispatch-item", "kind": kind, "child": "child", "path": path}
        threads = {"parent": [{"id": "parent-turn", "activities": [edge] if kind else []}], "child": list(turns)}
        packet = {"version": VERSION, "at": int((BASE + at) * 1000), "threads": threads}
        with patch.object(desktop.time, "time", return_value=BASE + (at if received is None else received)):
            return desktop.sample(self.directory, PROJECT, SPEC, packet)

    def turn(self, name="child-turn", *, status="inProgress", start=3, end=None):
        return {"id": name, "status": status, "startedAt": BASE + start if start is not None else None,
                "completedAt": BASE + end if end is not None else None}

    def authority(self, phase="running"):
        return {"host": "local", "parent": "parent", "parent_turn": "parent-turn", "path": PATH,
                "item": "dispatch-item", "child": "child", "turn": "child-turn", "task": "native-task",
                "acs": ["AC-1"], "role": "tester", "action": "checking", "phase": phase}

    def test_started_requires_exact_reserved_parent_path(self):
        self.enroll(dispatch=TOKEN)
        self.sample(1)
        self.assertTrue(self.targets()[0]["armed"])
        self.assertFalse(self.targets()[0]["proven"])
        self.sample(4, "started", [{**self.turn("ordinary-question"), "dispatch": TOKEN}])
        self.assertEqual(self.read()[0]["phase"], "assigned")
        self.assertIsNone(self.targets()[0]["turn"])
        self.sample(5, "started", [self.turn()], path=PATH + "__r2p_" + OTHER_TOKEN)
        self.assertIsNone(self.targets()[0]["turn"])
        self.sample(6, "started", [self.turn(), self.turn("pending", status="pending", start=None)], path=EFFECTIVE_PATH)
        self.assertIsNone(self.targets()[0]["turn"])
        self.sample(7, "started", [self.turn()], path=EFFECTIVE_PATH)
        self.assertEqual(self.targets()[0]["turn"], "child-turn")
        self.assertTrue(self.targets()[0]["proven"])
        self.assertEqual((self.read()[0]["phase"], self.read()[0]["name"]), ("running", "worker"))
        self.sample(8, "started", [self.turn()], path=EFFECTIVE_PATH)
        self.assertEqual(self.read()[0]["observed_at"], BASE + 8)

    def test_legacy_enrollment_does_not_prove_a_dispatch(self):
        self.enroll()
        self.sample(1)
        self.sample(4, "started", [self.turn()])
        self.assertIsNone(self.targets()[0]["turn"])
        self.assertEqual(self.read()[0]["phase"], "unknown")

    def test_large_parent_local_reader_requires_enrollment_host_identity_and_native_receipt(self):
        self.enroll(dispatch=TOKEN)
        home = self.directory / "home"
        sessions = home / "sessions"
        sessions.mkdir(parents=True)
        native = sessions / "parent.jsonl"
        edge = {"type": "SubAgentActivity", "id": "dispatch", "kind": "started",
                "agent_path": EFFECTIVE_PATH, "agent_thread_id": "child"}
        def envelope(kind, body):
            return json.dumps({"type": kind, "payload": body}) + "\n"
        first = envelope("session_meta", {"id": "parent"})
        begin = envelope("event_msg", {"type": "task_started", "turn_id": "parent-turn"})
        def receipt(thread, detail):
            return envelope("event_msg", {"thread_id": thread, "turn_id": "parent-turn",
                                          "type": "item_completed", "item": detail})
        native.write_text(first + begin + receipt("parent", edge) + receipt("wrong", {**edge, "id": "foreign"})
                          + receipt("parent", {**edge, "agent_path": "/root/other"}), encoding="utf-8")
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,rollout_path)")
            db.execute("INSERT INTO threads VALUES(?,?)", ("parent", str(native)))
        rows = self.targets()
        self.assertEqual(scoped_parents(rows, ["other-parent"], home), {})
        packet = scoped_parents(rows, ["parent"], home)
        self.assertEqual([e["id"] for e in packet["parent"][0]["activities"]], ["dispatch"])
        self.assertEqual(packet["parent"][0]["status"], "unknown")
        native.write_text(first.replace("parent", "unrelated") + begin + receipt("parent", edge), encoding="utf-8")
        self.assertEqual(scoped_parents(rows, ["parent"], home), {"parent": []})

    def test_interacted_requires_authoritative_handoff_even_on_reserved_path(self):
        self.enroll(dispatch=TOKEN)
        self.sample(1)
        self.sample(4, "interacted", [self.turn()], path=EFFECTIVE_PATH)
        self.assertIsNone(self.targets()[0]["turn"])
        self.assertEqual(self.read()[0]["phase"], "unknown")

    def test_dispatch_format_and_one_time_identity(self):
        for malformed in ("A" * 32, "a" * 31, "a" * 33, "a" * 64, "", None):
            with self.subTest(malformed=malformed), self.assertRaisesRegex(ValueError, "无效的派发标识"):
                self.enroll(dispatch=malformed)
        first = self.enroll(dispatch=TOKEN)
        repeat = self.enroll(dispatch=TOKEN, path=EFFECTIVE_PATH)
        self.assertTrue(first["created"])
        self.assertEqual((first["path"], first["dispatch"]), (EFFECTIVE_PATH, TOKEN))
        self.assertEqual(repeat, {**first, "created": False})
        with self.assertRaisesRegex(ValueError, "派发路径的宿主标识与登记不符"):
            self.enroll(dispatch=OTHER_TOKEN, path=EFFECTIVE_PATH)
        with self.assertRaisesRegex(ValueError, "派发路径的宿主标识与登记不符"):
            self.enroll(path=EFFECTIVE_PATH)
        with self.assertRaisesRegex(ValueError, "派发标识已用于其他任务绑定"):
            self.enroll(dispatch=TOKEN, parent="other-parent")
        self.assertTrue(self.enroll(dispatch=OTHER_TOKEN, parent="other-parent")["created"])

    def test_auto_dispatch_is_stable_for_the_attempt_and_retries(self):
        fields = [PROJECT, SPEC, VERSION, "parent", "parent-turn", PATH, "new-task", "try-1"]
        expected = hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()[:32]
        reply = self.enroll(dispatch="auto", attempt="try-1")
        self.assertEqual((reply["dispatch"], reply["path"]), (expected, PATH + "__r2p_" + expected))
        replay = self.enroll(dispatch="auto", attempt="try-1", path=reply["path"])
        self.assertEqual(replay, {**reply, "created": False})
        self.assertNotEqual(self.enroll(dispatch="auto", attempt="try-2")["dispatch"], expected)

    def test_nested_path_preserves_the_parents_reserved_name(self):
        base = EFFECTIVE_PATH + "/nested"
        reply = self.enroll(dispatch="auto", path=base)
        self.assertEqual(reply["path"], base + "__r2p_" + reply["dispatch"])
        self.assertEqual(self.enroll(dispatch="auto", path=reply["path"]), {**reply, "created": False})
        self.assertEqual(self.read()[0]["name"], "nested")

    def test_revoked_ledger_link_is_hidden_and_cannot_refresh_an_in_flight_sample(self):
        self.links.return_value = [self.authority()]
        self.assertEqual(self.targets(2)[0]["turn"], "child-turn")
        self.assertEqual(self.sample(4, "interacted", [self.turn()])["accepted"], 1)
        self.assertEqual(self.read()[0]["phase"], "running")
        self.links.return_value = []
        self.assertEqual(self.targets(5), [])
        self.assertEqual(self.sample(6, "interacted", [self.turn()])["accepted"], 0)
        self.assertEqual(self.read(), [])
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT phase, observed_at FROM bindings").fetchall(),
                             [("running", BASE + 4)])
        self.assertTrue(self.enroll(7, dispatch=TOKEN)["created"])

    def test_current_terminal_ledger_link_survives_late_running_snapshot(self):
        self.links.return_value = [self.authority()]
        self.targets(2)
        self.sample(4, "interacted", [self.turn()])
        turn = self.turn(status="completed", end=10)
        self.assertEqual(self.sample(5, "interacted", [turn], received=11),
                         {"accepted": 1, "transitions": 1, "done": True})
        self.links.return_value = [self.authority(phase="completed")]
        self.assertEqual(self.targets(12), [])
        self.assertEqual(self.sample(12, "interacted", [self.turn()]),
                         {"accepted": 0, "transitions": 0, "done": True})
        result = self.read()[0]
        self.assertEqual((result["phase"], result["observed_at"], result["ended_at"]),
                         ("completed", BASE + 5, BASE + 10))

    def test_cli_can_return_next_targets_until_work_is_terminal(self):
        self.enroll(dispatch=TOKEN)
        packet_path = self.directory / "sample.json"
        args = ["sample", "--store", str(self.directory), "--project", PROJECT, "--spec", SPEC,
                "--input", str(packet_path)]
        parent = {"id": "parent-turn", "activities": []}

        def sample_cli(at, threads):
            packet_path.write_text(json.dumps({"version": VERSION, "at": (BASE + at) * 1000,
                                              "threads": threads, "with_targets": True}), encoding="utf-8")
            with patch.object(desktop.time, "time", return_value=BASE + at), redirect_stdout(io.StringIO()) as stdout:
                desktop.main(args)
            return json.loads(stdout.getvalue())

        armed = sample_cli(1, {"parent": [parent]})
        self.assertTrue(armed["next"]["bindings"][0]["armed"])
        parent["activities"] = [{"id": "dispatch-item", "kind": "started", "child": "child",
                                 "path": EFFECTIVE_PATH}]
        final = sample_cli(4, {"parent": [parent], "child": [self.turn(status="completed", end=4)]})
        self.assertEqual(final, {"accepted": 1, "transitions": 1, "done": True})

    def test_schema_upgrade_preserves_old_history_without_lighting_legacy_started_run(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript(desktop.SCHEMA.replace("proof TEXT, dispatch TEXT,", "proof TEXT,"))
            db.execute("INSERT INTO bindings(key,project,spec,version,task,role,action,acs,parent,parent_turn,path,"
                       "item,child,turn,verified,proof,enrolled,sampled,observed_at,started_at,phase) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("legacy", PROJECT, SPEC, VERSION, "legacy", "test", "checking", '["AC-1"]', "parent",
                        "parent-turn", PATH, "dispatch-item", "child", "old-turn", 1, "started",
                        BASE * 1000, (BASE + 1) * 1000, BASE + 1, BASE, "running"))
            db.execute("INSERT INTO changes(binding,phase,sampled) VALUES(?,?,?)", ("legacy", "running", BASE * 1000))
        self.assertEqual(self.read()[0]["phase"], "unknown")
        self.assertEqual(self.targets(2), [])
        self.enroll(2, dispatch=TOKEN)
        self.assertEqual(self.sample(3)["accepted"], 1)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT phase,proof,dispatch FROM bindings WHERE key='legacy'").fetchone(),
                             ("running", "started", None))
            self.assertEqual(db.execute("SELECT phase FROM changes WHERE binding='legacy'").fetchall(), [("running",)])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE bindings SET phase='completed' WHERE key='legacy'")
        self.assertEqual([run["task"] for run in self.read()], ["new-task"])


if __name__ == "__main__":
    unittest.main()
