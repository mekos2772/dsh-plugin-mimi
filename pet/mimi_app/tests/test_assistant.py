"""今日助手在真实 Qt 控件上的离线集成测试。仅使用临时文件和本地模拟的 RPC。"""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from mimi_pet.companion import CompanionService
from mimi_pet.dsh_bridge import DshError, DshEvent, DshSession
from mimi_pet.dsh_integration import DshIntegration
from mimi_pet.expansion_hub import ExpansionHub
from mimi_pet.today import agenda, plan_draft, task_draft


class AssistantTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        env = {f"MIMI_{key}_PATH": str(self.root / (key + ".json"))
               for key in ("NOTES", "TASKS", "SCENE", "WRAPUP", "HEALTH", "STATS")}
        self.enterContext(patch.dict(os.environ, {**env, "APPDATA": str(self.root)}))
        self.hub = ExpansionHub()
        self.now = datetime(2026, 12, 14, 10).timestamp()
        self.service = CompanionService(wall_clock=lambda: self.now)
        self.engine = Mock(display_w=256, display_h=384, outfit=None, quiet_mode=False)
        self.engine.affection_snapshot.return_value = Mock(score=3, level_name="朋友", last_interaction=None)
        self.link = DshIntegration(self.engine)
        self.link.connected = True
        self.link.cot.enabled = False
        self.addCleanup(self.link.stop)
        self.rpc = self.enterContext(patch.object(self.link.bridge, "rpc", side_effect=self.respond))

    @staticmethod
    def respond(method, payload):
        if method == "session/create":
            return {"sessionId": "mimi"}
        if method == "session/list":
            return {"items": [{"sessionId": "mimi"}]}
        if method in ("session/rename", "session/prompt"):
            return {"accepted": True}
        raise AssertionError(method)

    def drain_call(self):
        callback, result, error = self.link._results.get(timeout=3)
        callback(result, error)


class AssistantDomainTests(AssistantTest):
    def test_agenda_order_and_context_scope(self):
        for i in range(7):
            self.hub.add_note(f"私人备忘{i}")
        self.hub.start_task("整理资料", ["梳理", "核对"])
        for seconds in (60, 3600, 86400):
            self.service.add_reminder(str(seconds), self.now + seconds)
        self.now += 70
        self.service.tick()
        entries = agenda(self.hub, self.service)
        self.assertEqual([e.kind for e in entries], ["reminder", "task", "reminder"] + ["note"] * 5)
        self.assertTrue(entries[0].overdue)
        self.assertFalse(entries[2].overdue)
        self.assertNotIn("私人备忘", plan_draft(entries))
        self.assertIn("整理资料", plan_draft(entries))
        self.assertNotIn("86400", plan_draft(entries))
        self.assertEqual(task_draft("1. 写作\n2. 修改\n3. 整理\n4. 分享")[1], ["写作", "修改", "整理"])

    def test_catalog_coalesces_and_caches_without_blocking(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        def get():
            if not gate.wait(2):
                raise AssertionError("主线程在等待后台请求")
            return ["one"]
        with patch.object(self.link.bridge, "model_catalog", side_effect=get) as load:
            for _ in range(7):
                self.assertEqual(self.link.session_model_choices(), [])
            gate.set()
            self.drain_call()
            self.assertEqual(self.link.session_model_choices(), ["one"])
            self.assertEqual(load.call_count, 1)

    def test_first_send_is_one_message_and_recovery_is_scoped(self):
        completed = Mock()
        self.link._apply_sessions([DshSession("work", running=True)])
        self.assertIsNone(self.link._active_session)
        self.link.send_async("今天的重点？", completed, agent_only=True)
        self.drain_call()
        self.assertTrue(completed.call_args.args[0])
        self.assertEqual(self.link._followed_session, "mimi")
        calls = self.rpc.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["session/create", "session/rename", "session/prompt"])
        prompt = calls[-1].args[1]["request"]
        self.assertEqual(prompt["sessionId"], "mimi")
        self.assertIn("今天的重点？", prompt["content"][0]["text"])
        replies = []
        self.link.on_reply = replies.append
        def entry(seq, kind, data):
            return {"type": "event", "event": {"type": kind, "seq": seq, "data": data}}
        message = {"message": {"content": [{"type": "text", "text": "已答复"}]}}
        opening = {"type": "snapshot", "records": [
            entry(1, "user/message", {"source": {"rpcId": "another"}}),
            entry(2, "assistant/message", message),
            entry(3, "user/message", {"source": {"rpcId": prompt["requestId"]}}),
            entry(4, "assistant/message", message), entry(5, "turn/end", {}),
            entry(6, "assistant/message", message),
        ]}
        for _ in range(2):
            self.link.thread._decode_follow_value("mimi", opening)
            self.link.drain_events()
        self.assertEqual(replies, ["已答复"])

    def test_burst_keeps_full_committed_reply_once(self):
        replies = []
        self.link.on_reply = replies.append
        self.link._agent_session_id = "mimi"
        def emit(kind, **data):
            self.link.event_queue.put(DshEvent("session/event", "", {
                "sessionId": "mimi", "event": {"type": kind, "data": data}, "delivery": "live",
            }))
        for _ in range(134):
            emit("assistant/chunk", chunk={"type": "text-delta", "text": "字"})
        emit("assistant/chunk", chunk={"type": "block-end", "block": {"type": "text"}})
        emit("assistant/message", message={"content": [
            {"type": "reasoning", "text": "不得展示"}, {"type": "text", "text": "字" * 134 + "。"},
        ]})
        self.link.drain_events()
        self.assertFalse(self.link.event_queue.empty())
        self.link.drain_events()
        self.assertEqual(replies, ["字" * 134 + "。"])


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "仅在离屏模式下运行")
class AssistantCardTests(AssistantTest):
    def setUp(self):
        super().setUp()
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication
        from mimi_pet.action_library import ActionLibrary
        from mimi_pet.assistant_controller import AssistantController
        from mimi_pet.card_controller import CardController
        from mimi_pet.companion_ui import CompanionController
        from mimi_pet.config import load_config
        from mimi_pet.dsh_panel import DshPanel
        from mimi_pet.engine import PetEngine
        from mimi_pet.qt_window import MimiWindow
        self.app = QApplication.instance() or QApplication([])
        cfg = load_config()
        engine = PetEngine(ActionLibrary(Path(cfg["asset_manifest"])), cfg)
        w = self.window = MimiWindow(engine, None, lambda x, y: None, lambda: None)
        w.hub = self.hub
        w.companion = CompanionController(w, self.service)
        w.companion.hub = self.hub
        self.cards = CardController(w, self.hub, Mock())
        self.panel = DshPanel(w)
        self.ctl = AssistantController(w, self.hub, w.companion, self.cards, self.link, self.panel)
        self.ui = self.ctl.assistant
        self.addCleanup(QApplication.sendPostedEvents, w, QEvent.Type.DeferredDelete)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.close)

    def test_menu_and_offline_commands(self):
        from PySide6.QtWidgets import QPushButton
        self.link.connected = False
        menu = self.window._build_context_menu()
        buttons = {b.text(): b for b in menu.findChildren(QPushButton)}
        buttons["今日助手"].click()
        self.assertTrue(self.ui.isVisible())
        self.assertFalse(self.ui.send.isEnabled())
        self.ui.quick.setText("待办 报告｜核对｜撰写")
        self.ui.local()
        self.assertEqual(self.ui.items.count(), 1)
        self.ui.take.click()
        self.assertEqual(self.hub.tasks.active().current_step.text, "核对")
        self.ui.timer_button.click()
        self.assertTrue(self.service.running)
        self.assertEqual(self.hub.tasks.active().focus_session_id, self.service.focus.id)
        self.ui.timer_button.click()
        self.assertFalse(self.service.running)
        self.ui.quick.setText("记一下 草稿")
        self.ui.local()
        self.assertEqual(self.hub.notes.count(), 1)
        self.ui.quick.setText("普通问题")
        self.ui.local()
        self.assertEqual(self.ui.quick.text(), "普通问题")
        self.rpc.assert_not_called()
        buttons["整理桌面"].click()
        self.assertFalse(self.ctl.organizing)
        self.assertIsNone(self.ctl._organizer._batch)

    def test_future_reminders_cannot_be_brought_forward(self):
        self.service.add_reminder("开会", self.now + 3600)
        self.ui.open_card()
        self.assertFalse(self.ui.snooze.isVisible())
        self.ui.defer()
        self.assertEqual(self.service.active_reminders[0].due_at, self.now + 3600)
        self.now += 3601
        self.service.tick()
        self.ui.refresh()
        self.app.processEvents()
        self.assertTrue(self.ui.screen().availableGeometry().contains(self.ui.frameGeometry()))
        self.assertTrue(self.ui.snooze.isVisible())
        self.ui.snooze.click()
        self.assertEqual(self.service.active_reminders[0].due_at, self.now + 600)

    def test_draft_failure_retry_and_turn_into_task(self):
        self.ui.draft("请给我建议")
        self.rpc.side_effect = DshError("未收到确认")
        self.ui.send.click()
        self.assertFalse(self.ui.note_input.isEnabled())
        self.ui.draft("另一段")
        self.assertFalse(self.link.set_mode("link"))
        self.drain_call()
        self.assertEqual(self.ui.prompt.toPlainText(), "请给我建议")
        self.assertTrue(self.ui.note_input.isEnabled())
        self.rpc.side_effect = self.respond
        self.ui.send.click()
        self.drain_call()
        self.assertEqual(self.ui.prompt.toPlainText(), "")
        self.link._deliver_reply("1. 起草\n2. 核对")
        self.ui.save_answer.click()
        self.assertEqual(self.hub.notes.list()[0].body, "1. 起草\n2. 核对")
        self.ui.to_task.click()
        self.assertTrue(self.cards.task.isVisible())
        self.assertEqual(self.cards.task.step_edits[1].text(), "核对")
        self.assertIsNone(self.hub.tasks.active())
        self.cards.task._submit()
        self.assertEqual(self.hub.tasks.active().title, "起草")

    def test_dropped_text_never_sends_or_overwrites(self):
        from PySide6.QtWidgets import QMessageBox
        self.window.text_dropped.emit("原稿")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.window.text_dropped.emit("新稿")
        self.assertEqual(self.ui.prompt.toPlainText(), "原稿")
        self.link.mode = "link"
        self.ui.submit()
        self.assertIn("桌宠模式", self.ui.feedback.text())
        self.rpc.assert_not_called()

    def test_quick_input_failure_retains_text_and_local_is_not_busy(self):
        self.panel.quick_input.setText("记一下 买菜")
        self.panel.quick_input._do_send()
        self.assertEqual(self.hub.notes.count(), 1)
        self.assertFalse(self.panel.is_busy())
        self.assertEqual(self.panel.quick_input.text(), "")
        self.rpc.side_effect = DshError("失败")
        self.panel.quick_input.setText("你好")
        self.panel.quick_input._do_send()
        self.drain_call()
        self.assertFalse(self.panel.is_busy())
        self.assertEqual(self.panel.quick_input.text(), "你好")

    def test_drop_only_previews_selected_files_as_copy(self):
        from PySide6.QtCore import QMimeData, QPointF, QThreadPool, Qt, QUrl
        from PySide6.QtGui import QDropEvent
        def drop(path):
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(path))])
            event = QDropEvent(QPointF(12, 20), Qt.DropAction.MoveAction | Qt.DropAction.CopyAction,
                               mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.window.dropEvent(event)
            return event.isAccepted(), event.dropAction()
        file = self.root / "报告.pdf"
        file.touch()
        with patch.object(self.window.engine, "feed_bread") as feed:
            drop(self.root / "图片.png")
            feed.assert_called_once()
        self.assertIsNone(self.ctl._organizer)
        self.assertEqual(drop(file), (True, Qt.DropAction.CopyAction))
        self.assertFalse(drop(self.root / "另一个.pdf")[0])
        self.assertTrue(QThreadPool.globalInstance().waitForDone(3000))
        self.app.processEvents()
        self.assertEqual(self.ctl._organizer.items.count(), 1)
        self.assertTrue(file.is_file())
        self.assertFalse((self.root / "文档").exists())
        self.rpc.assert_not_called()
