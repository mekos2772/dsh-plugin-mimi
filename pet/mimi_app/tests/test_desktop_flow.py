"""桌宠右键菜单和拖动回归。仅构造离屏窗口，不启动应用或 DSH 连接。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "src"))

from mimi_pet.action_library import ActionLibrary
from mimi_pet.config import load_config
from mimi_pet.engine import PetEngine
from mimi_pet.expansion_hub import ExpansionHub
from mimi_pet.expansion_store import JsonStore
from mimi_pet.outfits import OutfitCatalog, OutfitService
from mimi_pet.scene_wrapup import SceneService
from mimi_pet.state_machine import PetState

try:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent, QPixmap
    from PySide6.QtWidgets import QApplication, QMenu
except ImportError:
    QApplication = None


def _engine():
    config = load_config()
    return PetEngine(ActionLibrary(Path(config["asset_manifest"])), config)


def _catalog():
    return OutfitCatalog(APP.parent / "assets/characters/mimi/expansion_v1/presets.json")


class DesktopStateTests(unittest.TestCase):
    def test_default_outfit_waits_for_drop_and_replaces_prior_request(self):
        engine = _engine()
        outfit = _catalog().presets()[0]
        engine.set_outfit(outfit)
        engine.set_free_placement(True)
        engine.begin_drag(150, 100, 1.0)
        engine.set_outfit(outfit)
        engine.set_outfit(None)
        self.assertTrue(engine.has_pending_outfit)
        self.assertFalse(engine.apply_pending_outfit_now())
        self.assertIs(engine.outfit, outfit)
        engine.release(None, 1.1)
        frame = engine.tick(1.2, 0.016)
        self.assertIsNone(frame.outfit_frame)
        self.assertIsNone(engine.outfit)
        self.assertFalse(engine.has_pending_outfit)
        self.assertFalse(engine.apply_pending_outfit_now())

    def test_wrapup_and_failed_save_keep_draft_cancellable(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JsonStore(Path(tmp) / "scene.json", schema_version=1)
            scene = SceneService(store)
            scene.add_item("books")
            scene.begin_edit()
            scene.add_item("lamp")
            self.assertFalse(scene.apply_wrapup("hide")[0])
            with patch.object(store, "save", return_value=False):
                self.assertFalse(scene.commit_edit()[0])
            self.assertTrue(scene.cancel_edit()[0])
            self.assertEqual(scene.scene, SceneService(store).scene)
            self.assertEqual([i.asset_id for i in scene.scene.items], ["books"])


@unittest.skipIf(QApplication is None, "需要 PySide6")
class DesktopMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from mimi_pet.qt_window import MimiWindow

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = {f"MIMI_{name}_PATH": str(Path(tmp.name) / f"{name}.json")
                 for name in ("TASKS", "NOTES", "WRAPUP", "SCENE", "HEALTH")}
        with patch.dict(os.environ, paths):
            self.hub = ExpansionHub()
        self.engine = _engine()
        self.window = MimiWindow(self.engine, None, lambda x, y: None, lambda: None)
        self.window.hub = self.hub
        self.window.outfits = OutfitService(_catalog(), Path(tmp.name) / "outfits.json")
        # 清除隐藏窗口，避免后续菜单集成测试把它当成主窗口。
        self.addCleanup(QApplication.sendPostedEvents, self.window, QEvent.Type.DeferredDelete)
        self.addCleanup(self.window.deleteLater)

    def action(self, *labels):
        menu = QMenu(self.window)
        if labels[0] == "造型":
            self.window._build_outfit_menu(menu)
        elif labels[0] == "记录与任务":
            self.window._build_records_menu(menu)
        else:
            menu = self.window._build_companion_menu(menu)
        for label in labels:
            actions = {a.text(): a for a in menu.actions()}
            self.assertIn(label, actions)
            action = actions[label]
            menu = action.menu()
        return action

    def mouse(self, kind, pos):
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        event = QMouseEvent(kind, pos, pos + QPointF(400, 200),
                            none if kind == QEvent.Type.MouseMove else left,
                            none if kind == QEvent.Type.MouseButtonRelease else left,
                            Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(self.window, event)

    def test_cancel_preview_and_restore_default_during_performance(self):
        outfit = self.window.outfits.catalog.presets()[0]
        self.window._preview_outfit(outfit.id)
        suffix = "" if outfit.is_daily else "（展示）"
        self.action("造型", f"{outfit.name_zh}{suffix}（试穿中）")
        self.assertTrue(self.engine.start_sit())
        self.action("造型", "取消试穿").trigger()
        self.assertIsNone(self.engine.outfit)
        self.assertFalse(self.window.outfits.preview_id)
        self.window._preview_outfit(outfit.id)
        self.action("造型", "保存这套").trigger()
        self.assertIs(self.window.outfits.current(), outfit)
        self.assertTrue(self.engine.start_sit())
        self.action("造型", "默认造型").trigger()
        self.assertIsNone(self.engine.outfit)
        self.assertFalse(self.engine.has_pending_outfit)

    def test_reusing_done_action_does_not_advance_twice(self):
        task, _ = self.hub.tasks.create("整理", ["分类", "归档"])
        path = ("记录与任务", "任务（1）")
        self.assertFalse(self.action(*path, "撤销上一步").isEnabled())
        done = self.action(*path, "完成：分类")
        done.trigger()
        done.trigger()
        self.assertEqual(self.hub.tasks.get(task.id).done_count, 1)
        self.assertTrue(self.action(*path, "撤销上一步").isEnabled())

    def test_first_fast_move_uses_press_position_and_time(self):
        self.window._pixmap = QPixmap(self.window.size())
        self.window._pixmap.fill(Qt.GlobalColor.white)
        self.engine.set_free_placement(True)
        start = QPointF(40, 50)
        end = start + QPointF(23, -11)
        with patch("mimi_pet.qt_window.time.perf_counter", side_effect=[1.0, 1.05]):
            self.mouse(QEvent.Type.MouseButtonPress, start)
            self.mouse(QEvent.Type.MouseMove, end)
        self.assertEqual((self.engine.root_x, self.engine.root_y), (23, -11))
        self.assertAlmostEqual(self.engine.vx, 23 / 0.05 * self.engine.drag.config.velocity_smoothing)
        self.mouse(QEvent.Type.MouseButtonRelease, end)

    def test_scene_controls_and_item_limit(self):
        scene = self.hub.scene
        self.action("布置小空间（0/3）", "添加小灯").trigger()
        self.assertTrue(scene.is_visible)
        self.action("点亮小灯").trigger()
        self.assertTrue(scene.scene.items[0].light_on)
        self.action("布置小空间（1/3）", "添加书本").trigger()
        self.action("布置小空间（2/3）", "添加坐垫").trigger()
        self.assertFalse(self.action("布置小空间（3/3）", "添加盆栽").isEnabled())
        self.action("布置小空间（3/3）", "移除小灯").trigger()
        self.action("收起小空间").trigger()
        self.assertFalse(scene.is_visible)
        self.action("打开小空间").trigger()
        self.assertEqual([i.asset_id for i in scene.scene.items], ["books", "cushion"])

    def test_drag_clamped_lamp_from_shade_then_save_or_cancel(self):
        scene = self.hub.scene
        scene.add_item("lamp")
        item = scene.scene.items[0]
        item.offset_x, item.offset_y = 999, 999
        self.window.resize(192, 288)
        point = QPointF(192 - 26, 288 - 6 - 30)
        self.assertIsNone(self.window._hit_scene_item(point))
        for label in ("取消编辑", "保存布局"):
            self.action("编辑布局").trigger()
            image = self.window.grab().toImage()
            self.assertGreater(image.pixelColor(point.toPoint() * image.devicePixelRatio()).alpha(), 0)
            self.assertIs(self.window._hit_scene_item(point), scene.scene.items[0])
            self.mouse(QEvent.Type.MouseButtonPress, point)
            end = point + QPointF(-40, -20)
            self.mouse(QEvent.Type.MouseMove, end)
            self.mouse(QEvent.Type.MouseButtonRelease, end)
            self.assertIs(self.engine.states.state, PetState.IDLE)
            self.assertIsNone(self.window._hit_scene_item(point))
            self.assertIsNotNone(self.window._hit_scene_item(end))
            self.action(label).trigger()
            self.assertFalse(scene.editing)
        self.assertEqual(SceneService(scene.store).scene, scene.scene)
        self.assertEqual(scene.scene.items[0].offset_x, 192 / 2 - 26 - 40)
