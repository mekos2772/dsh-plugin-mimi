"""只操作独立临时目录，Qt 测试以离屏方式运行。"""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from mimi_pet import organizer
from mimi_pet.organizer import Organizer, preview


class _TemporaryFiles(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(tmp).resolve()
        self.enterContext(patch.dict(os.environ, {"APPDATA": str(self.base / "data")}))
        self.root = self.base / "桌面"
        self.root.mkdir()
        self.service = Organizer()

    def create(self, *names):
        for name in names:
            path = self.root / name
            self.assertTrue(path.resolve().is_relative_to(self.root))
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch(exist_ok=False)


class OrganizeTests(_TemporaryFiles):
    def test_preview_uses_metadata_only_and_skips_non_files(self):
        self.create("a.JPG", "笔记.docx", "包.tar.gz", "~$草稿.docx", ".隐藏.txt",
                    "desktop.ini", "Thumbs.db", "资料/明细.csv", "Mimi.app/ex.txt",
                    "子目录.jpg/ex.txt", "未知.ext", "链接.lnk")
        with patch.object(Path, "open", side_effect=AssertionError("禁止读文件")):
            plan = preview(self.root)
        self.assertEqual({i.name: i.category for i in plan.batch.items},
                         {"a.JPG": "图片", "笔记.docx": "文档", "包.tar.gz": "压缩包"})
        self.assertEqual(plan.skipped, 9)
        self.assertFalse((self.root / "图片").exists())
        self.assertFalse(self.service.store.path.exists())
        with self.assertRaises(ValueError):
            preview(self.root / "Mimi.app")

    def test_dropped_subset_and_limits(self):
        self.create("a.txt", "b.txt", "c.txt", "d.txt")
        a = self.root / "a.txt"
        with patch.object(os, "scandir", side_effect=AssertionError("不得扫描同目录")):
            self.assertEqual([i.name for i in preview([a, a]).batch.items], [a.name])
        for paths in ([], [a, self.base / "b.txt"], ["相对路径"], [self.root / ".." / "c"]):
            with self.assertRaises(ValueError):
                preview(paths)
        with patch.object(organizer, "BATCH_LIMIT", 2):
            plan = preview([self.root])
            self.assertTrue(plan.limited)
            self.assertEqual(len(plan.batch.items), 2)

    def test_no_overwrite_before_preview_after_preview_or_on_undo(self):
        self.create("a.pdf", "b.pdf", "c.pdf", "文档/a.pdf")
        plan = preview(self.root)
        self.assertIn("已有同名", plan.problems[0])
        self.create("文档/b.pdf")
        occupied = (self.root / "文档/b.pdf").stat().st_ino
        result = self.service.organize(plan.batch)
        self.assertEqual([i.name for i in result.moved], ["c.pdf"])
        self.assertIn("b.pdf", result.problems[0])
        self.assertEqual((self.root / "文档/b.pdf").stat().st_ino, occupied)
        self.create("c.pdf")
        restored = Organizer().undo(Organizer().last())
        self.assertFalse(restored.moved)
        self.assertTrue((self.root / "文档/c.pdf").exists())
        self.assertIsNotNone(Organizer().last())

    def test_changed_files_and_partial_restart_undo(self):
        self.create("a.txt", "b.txt", "c.txt")
        plan = preview(self.root)
        (self.root / "b.txt").write_text("有更新", encoding="utf-8")
        result = self.service.organize(plan.batch)
        self.assertEqual(len(result.moved), 2)
        self.assertEqual(len(result.problems), 1)
        (self.root / "文档/c.txt").write_text("不能还原", encoding="utf-8")
        restarted = Organizer()
        restored = restarted.undo(restarted.last())
        self.assertEqual([i.name for i in restored.moved], ["a.txt"])
        self.assertEqual(len(restored.problems), 1)
        self.assertEqual([i.name for i in Organizer().last().items], ["c.txt"])
        self.assertTrue((self.root / "文档/c.txt").exists())
        self.assertTrue((self.root / "a.txt").exists())

    def test_prewrite_failure_and_recovery_after_failed_commit(self):
        self.create("a.mp4")
        batch = preview(self.root).batch
        with patch.object(self.service.store, "save", return_value=False):
            with self.assertRaises(ValueError):
                self.service.organize(batch)
        self.assertFalse((self.root / "视频").exists())
        save = self.service.store.save
        with patch.object(self.service.store, "save", side_effect=lambda d: bool(d.get("pending")) and save(d)):
            result = self.service.organize(batch)
        self.assertEqual(len(result.moved), 1)
        self.assertTrue(result.problems)
        self.assertEqual(len(Organizer().undo(Organizer().last()).moved), 1)
        self.assertIsNone(Organizer().last())

    def test_reject_unsafe_record_and_replaced_directory(self):
        self.create("a.png")
        batch = preview(self.root).batch
        forged = replace(batch, items=(replace(batch.items[0], name="../a.png"),))
        with self.assertRaises(ValueError):
            self.service.organize(forged)
        other = self.base / "another"
        other.mkdir()
        result = self.service.organize(replace(batch, root=other))
        self.assertFalse(result.moved)
        self.assertFalse((other / "图片").exists())
        self.assertIsNone(self.service.last())

    def test_cross_device_category_skipped(self):
        self.create("a.png", "图片/原图.jpg")
        directory = organizer._directory
        def fake_directory(path):
            return (9999999, 0) if path.name == "图片" else directory(path)

        with patch.object(organizer, "_directory", side_effect=fake_directory):
            plan = preview(self.root)
        self.assertFalse(plan.batch.items)
        self.assertIn("同一卷", plan.problems[0])

    @unittest.skipIf(os.name == "nt", "Windows 创建符号链接需特殊权限")
    def test_links_ignored_and_linked_target_rejected_at_execution(self):
        self.create("原件.txt", "a.png")
        (self.root / "别名.txt").symlink_to(self.root / "原件.txt")
        (self.root / "副本.txt").hardlink_to(self.root / "原件.txt")
        plan = preview(self.root)
        self.assertEqual([i.name for i in plan.batch.items], ["a.png"])
        (self.root / "图片").symlink_to(self.base, target_is_directory=True)
        result = self.service.organize(plan.batch)
        self.assertFalse(result.moved)
        self.assertFalse((self.base / "a.png").exists())
        self.assertTrue(preview(self.root).problems)
        with self.assertRaises(ValueError):
            preview(self.root / "图片")


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen", "仅在离屏模式下运行")
class OrganizerCardTests(_TemporaryFiles):
    def setUp(self):
        super().setUp()
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("需要 PySide6")
        from mimi_pet.organizer_card import OrganizerCard
        self.app = QApplication.instance() or QApplication([])
        self.card = OrganizerCard()
        self.addCleanup(self.card.deleteLater)
        self.addCleanup(self.card.close)

    def settle(self):
        from PySide6.QtCore import QThreadPool
        for _ in range(3):
            self.assertTrue(QThreadPool.globalInstance().waitForDone(3000))
            self.app.processEvents()
            if self.card._job is None:
                return
        self.fail("后台操作未结束")

    def test_open_choose_and_preview_only_on_request(self):
        self.create("a.txt")
        with patch.object(os, "scandir", side_effect=AssertionError("不得自动扫描")):
            self.card.open_card()
            with patch("mimi_pet.organizer_card.QFileDialog.getExistingDirectory", return_value=str(self.root)):
                self.card.choose_button.click()
            self.assertIsNone(self.card._job)
            self.assertFalse(self.card.apply_button.isEnabled())
        self.card.preview_button.click()
        self.settle()
        self.assertEqual(self.card.items.count(), 1)
        self.assertFalse((self.root / "文档").exists())

    def test_error_after_closing_card_is_visible_on_reopen(self):
        self.create("a.txt")
        self.card.open_card([self.root])
        self.settle()
        self.create("文档/a.txt")
        with patch.object(self.card, "_confirm", return_value=True):
            self.card.apply_button.click()
            self.card.close()
            self.settle()
        self.card.open_card()
        self.assertIn("异常", self.card.status.text())
        self.assertIn("已有同名", self.card.items.item(0).text())
        self.assertTrue((self.root / "a.txt").exists())

    def test_drop_selection_cancel_organize_and_undo(self):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtWidgets import QPushButton
        self.create("a.txt", "b.txt", "未拖入.txt")
        self.card.open_card([str(self.root / name) for name in ("a.txt", "b.txt")])
        self.settle()
        self.card.resize(300, 430)
        self.assertLessEqual(self.card.minimumSizeHint().width(), 300)
        self.assertEqual(self.card.items.count(), 2)
        self.card.toggle_button.click()
        self.assertFalse(self.card.apply_button.isEnabled())
        self.card.items.item(0).setCheckState(Qt.CheckState.Checked)
        # 实际打开确认框，默认按钮必须取消。
        def choose_default():
            modal = self.app.activeModalWidget()
            default = next(b for b in modal.findChildren(QPushButton) if b.isDefault())
            default.click()

        QTimer.singleShot(0, choose_default)
        self.card.apply_button.click()
        self.settle()
        self.assertFalse((self.root / "文档").exists())
        with patch.object(self.card, "_confirm", return_value=True) as confirm:
            self.card.apply_button.click()
            self.settle()
            self.assertTrue((self.root / "文档/a.txt").exists())
            self.assertTrue((self.root / "b.txt").exists())
            self.card.undo_button.click()
            self.settle()
            self.assertEqual(confirm.call_count, 2)
            self.assertTrue((self.root / "a.txt").exists())
            self.assertIn("已还原 1 项", self.card.status.text())
