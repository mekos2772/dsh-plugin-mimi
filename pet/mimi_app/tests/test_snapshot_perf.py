"""Snapshot cost and freshness checks without wall-time thresholds or user data."""

from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from mimi_pet.companion import CompanionService
from mimi_pet.companion_ipc import CompanionPipe
from mimi_pet.companion_protocol import CompanionActions
from mimi_pet.expansion_hub import ExpansionHub
from mimi_pet.notes import NoteBook, TRASH_RETENTION_S
from mimi_pet.task_runs import TaskBoard


class CountScans(dict):
    scans = 0

    def values(self):
        self.scans += 1
        return super().values()


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = datetime(2026, 6, 4, 10).timestamp()
        paths = {f"MIMI_{key}_PATH": str(Path(tmp.name) / f"{key}.json")
                 for key in ("NOTES", "TASKS", "HEALTH", "WRAPUP", "SCENE")}
        with patch.dict(os.environ, {"APPDATA": tmp.name, **paths}):
            self.hub = ExpansionHub(clock=lambda: self.now)
        self.service = CompanionService(wall_clock=lambda: self.now, monotonic=lambda: self.now)
        self.actions = CompanionActions(self.service)
        self.actions.hub = self.hub

    def test_warm_heartbeats_do_not_rescan_records(self):
        notes, tasks = self.hub.notes, self.hub.tasks
        notes.store.save({"notes": [{"id": str(i), "body": "示例"} for i in range(1000)]})
        tasks.store.save({"tasks": [
            {"id": str(i), "title": "过去", "status": "completed",
             "steps": [{"id": "s", "text": "已办", "status": "done"}]} for i in range(1001)
        ]})
        notes = self.hub.notes = NoteBook(notes.store)
        tasks = self.hub.tasks = TaskBoard(tasks.store)
        notes.notes = CountScans(notes.notes)
        tasks.tasks = CountScans(tasks.tasks)
        for _ in range(5):
            self.assertEqual(self.actions.snapshot()["expansion"]["notes"], 1000)
            self.assertEqual(self.hub.snapshot()["tasks"]["completed_count"], 1000)
            self.assertEqual(tasks.open_count(), 0)
        self.assertLessEqual(notes.notes.scans, 1)
        self.assertLessEqual(tasks.tasks.scans, 1)
        self.assertEqual(len(tasks.history("completed")), 1001)

    def test_counts_follow_successful_writes_and_show_failure_without_version_change(self):
        book = self.hub.notes
        note, _ = book.create("一条便签")
        book.archive(note.id)
        self.assertEqual(book.summary(), {"active": 0, "trashed": 0, "count": 1, "error": ""})
        version = book.version
        with patch.object(book.store, "save", return_value=False):
            self.assertFalse(book.delete(note.id)[0])
        self.assertEqual(book.version, version)
        failed = self.hub.snapshot()["notes"]
        self.assertTrue(failed["error"])
        self.assertEqual(failed["count"], 1)
        self.assertTrue(book.delete(note.id)[0])
        self.assertEqual(book.summary(), {"active": 0, "trashed": 1, "count": 0, "error": ""})
        self.assertTrue(book.restore(note.id)[0])
        self.assertEqual(self.actions.snapshot()["expansion"]["notes"], 1)
        self.assertEqual(book.summary()["active"], 1)
        book.delete(note.id)
        self.assertEqual(book.summary()["trashed"], 1)
        self.now += TRASH_RETENTION_S + 1
        self.assertEqual(book.purge_expired(), 1)
        self.assertEqual(book.summary()["trashed"], 0)

    def test_active_steps_and_counts_follow_switch_undo_cancel_and_failed_save(self):
        board = self.hub.tasks
        first, _ = board.create("第一件", ["一", "二"])
        second, _ = board.create("第二件", ["三"])
        self.assertEqual(self.actions.snapshot()["expansion"]["open_tasks"], 2)
        self.actions.execute({"op": "task.step.complete", "id": second.id})
        self.assertEqual(board.summary(), {"active": None, "open_count": 1, "completed_count": 1})
        board.activate(first.id)
        self.actions.execute({"op": "task.undo", "id": second.id})
        snap = self.actions.snapshot()["expansion"]
        self.assertEqual(snap["open_tasks"], 2)
        self.assertEqual(snap["task"]["id"], first.id)
        self.assertEqual(board.summary()["completed_count"], 0)
        self.assertTrue(board.cancel(second.id)[0])
        self.assertEqual(board.open_count(), 1)
        self.assertTrue(board.reopen(second.id)[0])
        self.assertEqual(board.open_count(), 2)
        version = board.version
        with patch.object(board.store, "save", return_value=False):
            self.assertFalse(board.complete_step(first.id)[0])
        self.assertEqual(board.version, version)
        self.assertEqual(self.actions.snapshot()["expansion"], snap)
        self.assertTrue(board.complete_step(first.id)[0])
        current = self.actions.snapshot()["expansion"]["task"]
        self.assertEqual((current["current"], current["progress"]), ("二", "1/2"))
        self.assertEqual(snap["task"]["current"], "一")

    def test_mutating_snapshots_cannot_change_models_or_later_frames(self):
        self.hub.start_task("任务", ["一", "二"])
        self.service.start_focus(2)
        self.service.add_reminder("稍后", self.now + 20)
        self.service.add_reminder("先办", self.now + 10)
        self.service.add_announcement("第一条", "a")
        self.service.add_announcement("第二条", "b")
        first = self.actions.snapshot()
        self.assertEqual(first["reminders"], [asdict(r) for r in self.service.active_reminders])
        self.assertEqual(first["notices"], [asdict(n) for n in reversed(self.service.notices)])
        original = json.dumps(first, allow_nan=False)
        first["focus"]["status"] = "paused"
        first["reminders"][0]["text"] = "changed"
        first["notices"][0]["delivered"] = False
        first["expansion"]["task"]["steps"][0]["done"] = True
        first["expansion"]["health"].clear()
        full = self.hub.snapshot()
        full["notes"]["count"] = 77
        full["tasks"]["active"]["steps"].clear()
        self.assertEqual(json.dumps(self.actions.snapshot(), allow_nan=False), original)

    def test_time_and_independent_features_update_without_record_versions(self):
        self.service.start_focus(2)
        self.service.add_reminder("喝水", self.now + 3)
        self.hub.finish_day(next_step="明天继续")
        self.assertTrue(self.hub.snapshot()["wrapup"]["today"])
        self.assertEqual(self.actions.snapshot()["focus"]["remaining_s"], 120)
        revision = self.service.revision
        self.now += 1.5
        self.service.tick()
        self.assertEqual(self.service.revision, revision)
        self.assertEqual(self.actions.snapshot()["focus"]["remaining_s"], 119)
        self.hub.start_toy("ball")
        self.hub.music.toggle(True)
        self.hub.scene.show()
        self.hub.health.configure("water", enabled=True, daily_display_cap=3)
        self.now += 2
        self.service.tick()
        snapshot = self.actions.snapshot()
        self.assertEqual(snapshot["reminders"][0]["status"], "due")
        self.assertEqual(snapshot["notices"][0]["kind"], "reminder")
        exp = snapshot["expansion"]
        self.assertTrue(exp["scene_visible"] and exp["toy"] and exp["music"])
        self.assertEqual(exp["next_step"], "明天继续")
        self.assertTrue(any(p["enabled"] and p["cap"] == 3 for p in exp["health"]))
        self.now += 86400
        self.hub.tick(0.01, check_health=False)
        self.assertFalse(self.actions.snapshot()["expansion"]["toy"])
        self.assertFalse(self.hub.snapshot()["wrapup"]["today"])

    def test_pipe_heartbeat_force_and_immediate_action_response(self):
        pipe = CompanionPipe(self.actions, lambda: None)
        with patch("mimi_pet.companion_ipc.time.monotonic", side_effect=[1, 1.25, 1.5, 1.51]):
            pipe.publish()
            first = pipe._latest_state
            pipe.publish()
            self.assertIs(pipe._latest_state, first)
            pipe.publish()
            self.assertEqual(pipe._latest_state["sequence"], first["sequence"] + 1)
            pipe.publish(force=True)
            self.assertEqual(pipe._latest_state["sequence"], first["sequence"] + 2)
        command = {"type": "action", "id": "note-1234", "action": {"op": "note.add", "text": "记下"}}
        pipe.commands.put(command)
        pipe.commands.put(command)
        pipe.drain()
        response, retry = pipe._outbox
        self.assertTrue(response["result"]["ok"])
        self.assertIn("已记下", response["result"]["message"])
        self.assertEqual(response["snapshot"]["expansion"]["notes"], 1)
        self.assertEqual(first["snapshot"]["expansion"]["notes"], 0)
        self.assertEqual(response, retry)
        self.assertEqual(self.hub.notes.count(), 1)
