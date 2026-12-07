from pathlib import Path
import unittest
from unittest.mock import patch

from standalone_workbench import activity
from standalone_workbench.workflow import View


def run(identity, *, observed=100, name="同名", task="implement", phase="running", end=None, acs=("AC-01",)):
    return {"id": identity, "name": name, "task": task, "role": "implementation", "action": "实现中",
            "phase": phase, "observed_at": observed, "started_at": observed - 1, "ended_at": end, "acs": acs}


class ActivityProjectionTests(unittest.TestCase):
    def test_confirmed_failure_keeps_red_during_distinct_actual_activity(self):
        failed = run("failed", observed=95, phase="failed", end=95)
        first = run("first", task="repair")
        second = run("second", task="verify")
        rows = activity._rows({"AC-01": ("not_run", None), "AC-02": ("passed", 101)}, [failed, first, second], 101)
        self.assertEqual([row["light"] for row in rows], ["red", "gold"])
        self.assertEqual([agent["id"] for agent in rows[0]["agents"]], ["first", "second"])
        self.assertEqual([agent["name"] for agent in rows[0]["agents"]], ["同名", "同名"])

    def test_later_pass_resolves_failure_but_same_task_repair_does_not(self):
        failed = run("old", observed=95, phase="failed", end=95)
        active = run("new")
        states = {"AC-01": ("not_ready", None)}
        row = activity._rows(states, [failed, active], 100)[0]
        self.assertEqual(row["light"], "red")
        self.assertEqual([agent["id"] for agent in row["agents"]], ["new"])
        self.assertEqual(activity._rows(states, [failed, run("new", phase="completed", end=100)], 100)[0]["light"], "red")
        self.assertEqual(activity._rows(states, [active], 145)[0]["light"], "dim")
        self.assertEqual(activity._rows({"AC-01": ("passed", 96)}, [failed], 100)[0]["light"], "gold")

    def test_terminal_witness_cannot_be_removed_by_late_activity(self):
        terminal = run("same", phase="completed", end=100)
        stale = run("same", observed=101)
        merged = list(activity._merge_runs((terminal,), (stale,), 101))
        self.assertEqual(merged, [terminal])

    @patch.object(activity, "_authority", return_value=(1, "version", 3, {"AC-01": ("not_run", None)}, (), False, None))
    def test_stopped_is_bound_and_unlit_without_completed_or_failed_claim(self, authority):
        stopped = run("same", phase="stopped", end=100)
        with patch.object(activity, "_sidecar", return_value=[stopped]), patch.object(activity.time, "time", return_value=101):
            projection = activity.read_activity(Path.cwd(), "sample", "SPEC-1")
        self.assertEqual(projection["source"]["state"], "healthy")
        self.assertEqual(projection["source"]["agent_fresh_until"], {})
        self.assertEqual(projection["acs"][0]["light"], "dim")
        self.assertIn("停止", projection["acs"][0]["label"])
        self.assertEqual(projection["acs"][0]["agents"], [])
        self.assertEqual(list(activity._merge_runs((stopped,), (run("same", observed=101),), 101)), [stopped])

    def test_current_candidate_needs_retest_to_clear_a_previous_exact_failure(self):
        work = run("repair")
        row = activity._rows({"AC-01": ("stale", None, "assertion_failed")}, [work], 100)[0]
        self.assertEqual(row["light"], "red")
        self.assertIn("待复验", row["label"])
        self.assertEqual([agent["id"] for agent in row["agents"]], ["repair"])
        self.assertEqual(activity._rows({"AC-01": ("passed", 102, None)}, (), 103)[0]["light"], "gold")

    @patch.object(activity, "_authority", return_value=(1, "version", 3, {"AC-01": ("not_run", None)}, (), False, None))
    def test_heartbeat_is_lightweight_and_expiration_changes_cursor(self, authority):
        with patch.object(activity, "_sidecar") as sidecar, patch.object(activity.time, "time") as now:
            now.return_value = 100
            sidecar.return_value = []
            unbound = activity.read_activity(Path.cwd(), "sample", "SPEC-1")
            self.assertEqual(unbound["source"]["state"], "unbound")
            sidecar.return_value = [run("live")]
            visible = activity.read_activity(Path.cwd(), "sample", "SPEC-1", unbound["cursor"])
            self.assertEqual(visible["acs"][0]["light"], "silver")
            now.return_value = 110
            sidecar.return_value = [run("live", observed=110)]
            heartbeat = activity.read_activity(Path.cwd(), "sample", "SPEC-1", visible["cursor"])
            self.assertFalse(heartbeat["changed"])
            self.assertNotIn("acs", heartbeat)
            self.assertEqual(heartbeat["source"], {"state": "healthy", "observed_at": 110, "fresh_until": 155,
                                                 "agent_fresh_until": {"live": 155}})
            now.return_value = 155
            expired = activity.read_activity(Path.cwd(), "sample", "SPEC-1", heartbeat["cursor"])
            self.assertTrue(expired["changed"])
            self.assertEqual(expired["source"]["state"], "unavailable")
            self.assertEqual(expired["acs"][0]["light"], "dim")
            self.assertEqual(expired["acs"][0]["agents"], [])

    @patch.object(activity, "_authority", return_value=(1, "version", 3, {"AC-01": ("not_run", None)}, (), False, None))
    def test_partial_source_expiry_leaves_other_verified_instance_visible(self, authority):
        with patch.object(activity, "_sidecar", return_value=[run("first", observed=100), run("second", observed=109)]), \
                patch.object(activity.time, "time", return_value=145):
            projection = activity.read_activity(Path.cwd(), "sample", "SPEC-1")
        self.assertEqual(projection["source"]["state"], "unavailable")
        self.assertIn("另有任务", projection["acs"][0]["reason"])
        self.assertEqual(projection["source"]["agent_fresh_until"], {"second": 154})
        self.assertEqual(projection["acs"][0]["light"], "silver")
        self.assertEqual([agent["id"] for agent in projection["acs"][0]["agents"]], ["second"])

    def test_desktop_targets_require_approved_handoff_and_current_plan(self):
        def event(index, kind, data):
            return {"id": index, "kind": kind, "spec": "SPEC-1", "version": "current",
                    "recorded_at": "2026-11-26T06:00:00+00:00", "data": data}

        def capture(index, op, **data):
            return event(index, "host_capture", {"op": op, "trust": "trusted_supervised", **data})

        def observe(index, thread, turn, status, activities=()):
            return capture(index, "observe", binding=2, thread_id=thread, coverage={"requested_turn_ids": [turn]},
                           turns=[{"turn_id": turn, "status": status, "started_at": None, "completed_at": None,
                                   "activities": activities}])

        original = {"item_id": "spawn", "kind": "started", "child_thread_id": "child", "agent_path": "/root/worker"}
        reuse = {**original, "item_id": "handoff", "kind": "interacted"}
        link = {"binding": 2, "task_plan_event": 9, "task_id": "verify", "stage": "verification",
                "role": "verification", "ac_ids": ["AC-01"], "child_thread_id": "child"}
        events = [
            event(1, "requirements", {"acs": [{"id": "AC-01"}]}),
            capture(2, "bind", requirements_event=1, root={"host_id": "local", "thread_id": "parent", "turn_ids": ["first", "next"]}),
            capture(3, "intent", binding=2, requirements_version="current"),
            capture(4, "intent", binding=2, requirements_version="current"),
            observe(5, "parent", "first", "inProgress", [original]),
            observe(6, "parent", "next", "inProgress", [reuse]),
            observe(7, "child", "old-turn", "completed"),
            observe(8, "child", "new-turn", "inProgress"),
            capture(10, "link", **link, intent_event=3, child_turn_id="old-turn", dispatch={
                "parent_thread_id": "parent", "parent_turn_id": "first", "item_id": "spawn"}, provenance={}),
            capture(11, "link", **link, intent_event=4, child_turn_id="new-turn", dispatch={
                "parent_thread_id": "parent", "parent_turn_id": "next", "item_id": "handoff"}, provenance={}),
        ]
        with patch.object(activity.flow, "plans_from_events", return_value={9: True}) as current_plans:
            runs, _, _ = activity._host_runs(View(events))
            self.assertEqual([run["phase"] for run in runs], ["completed"])
            events[-1]["data"]["provenance"] = {"handoff": {"original_started_item": "spawn"}}
            runs, _, _ = activity._host_runs(View(events))
            self.assertEqual([run["phase"] for run in runs], ["completed", "running"])
            self.assertEqual(runs[1]["target"], {"host": "local", "parent": "parent", "parent_turn": "next",
                                                "path": "/root/worker", "item": "handoff", "child": "child",
                                                "turn": "new-turn", "task": "verify", "role": "verification",
                                                "action": "验证中", "acs": ["AC-01"]})
            current_plans.return_value = {}
            self.assertEqual(activity._host_runs(View(events))[0], ())


if __name__ == "__main__":
    unittest.main()
