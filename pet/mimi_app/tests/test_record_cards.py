"""记录、任务和健康卡回归。只使用临时数据和本地 Qt 控件。"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from mimi_pet.daily_stats import StatsTracker
from mimi_pet.expansion_hub import ExpansionHub

try:
    from PySide6.QtCore import Signal
    from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
except ImportError:
    QApplication = None


class _RecordsFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        paths = {f"MIMI_{key}_PATH": str(Path(temp.name) / (key + ".json"))
                 for key in ("NOTES", "TASKS", "SCENE", "WRAPUP", "HEALTH", "STATS")}
        self.enterContext(patch.dict(os.environ, paths))
        self.now = datetime(2026, 10, 29, 9, 30).timestamp()
        self.hub = ExpansionHub(calendar_clock=lambda: self.now)
        self.stats = self.hub.stats = StatsTracker()


class RecordsTests(_RecordsFixture):
    def test_failed_note_operations_do_not_commit(self):
        book = self.hub.notes
        with patch.object(book.store, "save", return_value=False):
            self.assertFalse(self.hub.add_note("待重试")[0])
        self.assertEqual(book.count(), 0)
        self.assertIsNone(self.hub.consume_animation())
        _, _, nid = self.hub.add_note("待重试")
        note = book.get(nid)
        with patch.object(book.store, "save", return_value=False):
            self.assertFalse(book.update(nid, body="失败")[0])
            self.assertFalse(book.archive(nid)[0])
            self.assertFalse(book.delete(nid)[0])
        self.assertFalse(book.update(nid, body="无效", tags=["长" * 17])[0])
        self.assertEqual((note.body, note.revision, note.status), ("待重试", 1, "active"))
        self.assertTrue(book.update(nid, body="成功", expected_revision=1)[0])
        self.assertEqual(note.revision, 2)
        book.delete(nid)
        with patch.object(book.store, "save", return_value=False):
            self.assertFalse(book.purge(nid)[0])
            self.assertFalse(book.restore(nid)[0])
        self.assertEqual(book.trashed(), [note])
        self.assertEqual(self.stats.today.notes_added, 1)
        self.assertEqual(ExpansionHub().notes.trashed()[0].body, "成功")

    def test_task_write_failure_preserves_previous_active_and_step(self):
        board = self.hub.tasks
        a, _ = board.create("A", ["一", "二"])
        first = a.current_step.id
        with patch.object(board.store, "save", return_value=False):
            self.assertIsNone(board.create("B", ["三"])[0])
            self.assertFalse(board.pause(a.id)[0])
            self.assertFalse(board.cancel(a.id)[0])
            self.assertFalse(self.hub.complete_task_step(a.id, first)[0])
        self.assertEqual(board.open_tasks(), [a])
        self.assertEqual((board.active().id, a.current_step.id), (a.id, first))
        self.assertEqual(self.stats.today.steps_done, 0)
        self.assertFalse(self.hub.complete_task_step(a.id, a.steps[1].id)[0])
        self.assertTrue(self.hub.complete_task_step(a.id, first)[0])
        self.hub.complete_task_step(a.id, first)
        self.assertEqual(self.stats.today.steps_done, 1)
        self.assertEqual(ExpansionHub().tasks.active().done_count, 1)

    def test_history_and_stats_do_not_create_two_active_tasks(self):
        board = self.hub.tasks
        a, _ = board.create("A", ["一步"])
        board.pause(a.id)
        board.cancel(a.id)
        self.assertFalse(self.hub.complete_task_step(a.id)[0])
        self.assertEqual(self.stats.today.tasks_done, 0)
        board.reopen(a.id)
        board.activate(a.id)
        self.hub.complete_task_step(a.id)
        b, _ = board.create("B", ["第一步"])
        self.assertEqual((self.stats.today.steps_done, self.stats.today.tasks_done), (1, 1))
        self.assertTrue(self.hub.undo_task_step(a.id)[0])
        self.assertEqual((a.status, b.status), ("paused", "active"))
        self.assertEqual((self.stats.today.steps_done, self.stats.today.tasks_done), (0, 0))
        self.assertEqual(ExpansionHub().tasks.active().id, b.id)


@unittest.skipUnless(QApplication, "需要 PySide6")
class CardFlowTests(_RecordsFixture):
    def setUp(self):
        from mimi_pet.card_controller import CardController

        class Window(QWidget):
            feature_requested = Signal(str)

        super().setUp()
        self.app = QApplication.instance() or QApplication([])
        self.window = Window()
        self.messages = []
        self.cards = CardController(self.window, self.hub, self.messages.append)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)

    def test_invalid_note_and_save_failure_keep_draft_until_retry(self):
        self.window.feature_requested.emit("note")
        note = self.cards.note
        note.body.setPlainText("草稿")
        note.tags.setText("甲,乙,丙,丁,戊,己")
        note._submit()
        self.assertTrue(note.isVisible())
        self.assertIn("标签", note.status.text())
        self.assertEqual(note.body.toPlainText(), "草稿")
        note.tags.setText("标签")
        with patch.object(self.hub.notes.store, "save", return_value=False):
            note._submit()
        self.assertTrue(note.isVisible())
        self.assertIn("失败", note.status.text())
        note._submit()
        self.assertFalse(note.isVisible())
        self.assertEqual(self.hub.notes.count(), 1)
        self.assertEqual(note.body.toPlainText(), "")

    def test_editor_conflict_can_save_both_copies(self):
        _, _, nid = self.hub.add_note("初版")
        self.cards.open("notes_list")
        self.cards.notes.edit.click()
        editor = self.cards.editor
        editor.body.insertPlainText("用户输入")
        self.hub.notes.update(nid, body="外部修改")
        editor._submit()
        self.assertTrue(editor.copy_button.isVisible())
        editor.close()
        self.cards.edit_note(nid)
        self.assertIn("用户输入", editor.body.toPlainText())
        editor.copy_button.click()
        self.assertFalse(editor.isVisible())
        self.assertEqual(self.hub.notes.count(), 2)
        self.assertEqual(self.hub.notes.get(nid).body, "外部修改")

    def test_scroll_search_archive_trash_and_return(self):
        for i in range(32):
            self.hub.notes.create("长标题" * 15 + str(i), tags=[f"编号{i}"])
        self.cards.open("notes_list")
        notes = self.cards.notes
        self.app.processEvents()
        self.assertGreater(notes.items.verticalScrollBar().maximum(), 0)
        self.assertTrue(notes.screen().availableGeometry().contains(notes.frameGeometry()))
        notes.query.setText("编号12")
        self.assertEqual(notes.items.count(), 1)
        notes.archive.click()
        self.app.processEvents()
        self.assertTrue(notes.screen().availableGeometry().contains(notes.frameGeometry()))
        notes.tabs.setCurrentIndex(1)
        self.assertEqual(notes.items.count(), 1)
        notes.trash.click()
        notes.tabs.setCurrentIndex(2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            notes.purge.click()
        self.assertEqual(len(self.hub.notes.trashed()), 1)
        notes.restore.click()
        notes.tabs.setCurrentIndex(0)
        self.assertEqual(notes.query.text(), "编号12")
        self.assertEqual(notes.items.count(), 1)
        self.assertFalse(notes.selected()["archived"])

    def test_double_click_only_finishes_one_step(self):
        _, _, tid = self.hub.start_task("测试", ["一", "二"])
        self.cards.open("task_list")
        complete = self.cards.tasks.controls["complete"]
        complete.click()
        complete.click()
        self.assertEqual(self.hub.tasks.get(tid).done_count, 1)
        self.assertTrue(self.cards.tasks._click_guard.isActive())

    def test_wrapup_retries_without_erasing_task_or_draft(self):
        self.hub.start_task("工作", ["第一步"])
        self.cards.open("wrapup")
        card = self.cards.wrapup
        card.keep_tasks.setChecked(False)
        card.next_step.setText("明天再改")
        with patch.object(self.hub.wrapups.store, "save", return_value=False):
            card._submit()
        self.assertTrue(card.isVisible())
        self.assertIsNone(self.hub.wrapups.today())
        self.assertTrue(self.hub.tasks.active())
        card._submit()
        self.assertEqual(self.hub.wrapups.today().task_ids, [])
        self.assertEqual(self.hub.wrapups.today().next_step, "明天再改")

    def test_task_list_round_trip(self):
        self.cards.open("task_list")
        self.cards.open("task_new")
        card, tasks = self.cards.task, self.cards.tasks
        card.title_edit.setText("长" * 81)
        card.step_edits[0].setText("第一步")
        card._submit()
        self.assertTrue(card.isVisible())
        self.assertEqual(card.step_edits[0].text(), "第一步")
        card.title_edit.setText("测试")
        card._submit()
        self.assertEqual(tasks.items.count(), 1)
        tasks.controls["complete"].click()
        tasks.tabs.setCurrentIndex(1)
        self.assertTrue(tasks.controls["undo"].isVisible())
        tasks.controls["undo"].click()
        self.assertEqual(tasks.section, "open")
        tasks.controls["cancel"].click()
        tasks.tabs.setCurrentIndex(2)
        tasks.controls["reopen"].click()
        tasks.controls["activate"].click()
        self.assertEqual(self.hub.tasks.active().current_step.text, "第一步")

    def test_health_weekend_and_split_hours_round_trip(self):
        from PySide6.QtCore import QTime
        self.cards.open("health_settings")
        card = self.cards.settings
        for day in card.days:
            day.setChecked(False)
        card._submit()
        self.assertTrue(card.isVisible())
        self.assertIn("至少", card.status.text())
        card.days[-1].click()
        card.second.click()
        card.enabled.setChecked(True)
        card.hours[0][1].setTime(QTime(12, 0))
        card.hours[1][0].setTime(QTime(20, 15))
        card._submit()
        self.assertFalse(card.isVisible())
        plan = ExpansionHub().health.plan_for("water")
        self.assertEqual(plan.weekdays, [7])
        self.assertEqual([w.label for w in plan.windows], ["09:00–12:00", "20:15–21:00"])
        self.cards.open("health_settings")
        self.assertTrue(card.second.isChecked())
        self.assertEqual(card.hours[1][0].time(), QTime(20, 15))
        self.app.processEvents()
        self.assertTrue(card.screen().availableGeometry().contains(card.frameGeometry()))

    def test_health_card_does_not_reopen_every_tick_or_on_escape(self):
        self.hub.health.configure("water", enabled=True, interval_minutes=35, daily_display_cap=6)
        self.cards.check_health(False)
        self.assertEqual(len(self.hub.health.occurrences), 0)
        card = self.cards.health
        with patch.object(card, "show_centered", wraps=card.show_centered) as show:
            for _ in range(10):
                self.cards.check_health(True)
            self.assertEqual(show.call_count, 1)
            card.reject()
            self.cards.check_health(True)
            self.assertFalse(card.isVisible())
            self.assertEqual(show.call_count, 1)
        self.cards.open("health_settings")
        settings = self.cards.settings
        self.assertEqual((settings.interval.value(), settings.cap.value()), (35, 6))
        settings.kind.setCurrentIndex(1)
        self.assertFalse(settings.enabled.isChecked())
        self.assertEqual((settings.interval.value(), settings.cap.value()), (60, 4))
        settings.kind.setCurrentIndex(0)
        self.assertTrue(settings.enabled.isChecked())
        self.assertEqual((settings.interval.value(), settings.cap.value()), (35, 6))
