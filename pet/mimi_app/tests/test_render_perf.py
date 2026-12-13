"""Offscreen regression tests for frame reuse, gaze and prefetch ordering."""
from __future__ import annotations

import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pet/mimi_app/src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from mimi_pet.asset_prefetch import AssetPrefetcher

try:
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None


class PrefetchTests(unittest.TestCase):
    @patch.dict(os.environ, {"MIMI_PREFETCH": "1"})
    def test_urgent_action_promotes_pending_frames_without_duplicate_reads(self):
        prefetch = AssetPrefetcher(workers=1)
        order = []

        def read(key):
            order.append(key)
            # Even a higher priority must never start a second in-flight read.
            prefetch.request([key], priority=-1)
            return key.encode()

        with patch.object(prefetch, "_read", read):
            prefetch.sweep(["idle", "next", "last"])
            prefetch.request(["next", "next"])
            self.assertEqual(prefetch.stats()["pending"], 3)
            prefetch.start()
            try:
                self.assertTrue(prefetch.wait_idle(2))
            finally:
                prefetch.stop()
        self.assertEqual(order, ["next", "idle", "last"])
        self.assertEqual(prefetch.get("next"), b"next")
        self.assertEqual(prefetch.stats()["swept"], 2)


@unittest.skipUnless(QApplication, "requires PySide6")
class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mimi_pet.action_library import ActionLibrary
        from mimi_pet.config import load_config
        from mimi_pet.engine import PetEngine
        from mimi_pet.renderer import build_snapshot
        from mimi_pet.rig_model import load_rig_model

        cls.app = QApplication.instance() or QApplication([])
        cls.config = load_config()
        manifest = Path(cls.config["asset_manifest"])
        library = ActionLibrary(manifest)
        cls.rig = load_rig_model(manifest.parent / library.live_rig["model"])
        engine = PetEngine(library, cls.config)
        cls.size = (engine.display_w, engine.display_h)
        cls.live = build_snapshot(engine.tick(1000, 0.016), engine, cls.size)
        action = library.get("harness_task_thinking_v1_12")
        cls.paths = action.frames
        cls.thinking = replace(
            cls.live, mode="full_frame", frame_path=action.frames[0],
            registration_scale=action.registration_scale,
            registration_scale_y=action.registration_scale_y,
        )

    def setUp(self):
        from mimi_pet.image_cache import ImageCache

        self.cache = ImageCache(dpr=2, prefetcher=AssetPrefetcher(enabled=False))

    def renderer(self, size=None):
        from mimi_pet.renderer import QtRenderer

        return QtRenderer(self.cache, self.rig, size or self.size, self.config["rig"])

    def test_registered_frame_reuses_only_identical_transforms(self):
        renderer = self.renderer()
        first = renderer.render(self.thinking)
        same = renderer.render(replace(self.thinking, bubble_text="hello", root_x=9))
        self.assertEqual(first.cacheKey(), same.cacheKey())
        for change in (
            {"frame_path": self.paths[1]}, {"body_tilt": 4.0}, {"land_squash": 0.9},
            {"registration_scale": 0.8}, {"registration_scale_y": 0.8},
            {"pivot_display": (100, 160)},
        ):
            with self.subTest(change=change):
                renderer.render(self.thinking)
                frame = replace(self.thinking, **change)
                actual = renderer.render(frame).toImage()
                self.assertEqual(actual, self.renderer().render(frame).toImage())
                self.assertNotEqual(actual, first.toImage())

    def test_live_transforms_remain_per_tick_after_patch_reuse_and_eviction(self):
        renderer = self.renderer()
        frame = replace(self.live, head_x=4.0, head_y=1.0, mouth="talk", eyes_closed=False)
        with patch("mimi_pet.renderer._GAZE_BUDGET_BYTES", 2 * 1024 * 1024):
            first = renderer.render(frame).toImage()
            for change in (
                {"head_angle": 2}, {"body_breathe": -0.5}, {"eyes_closed": True},
                {"mouth": "happy"}, {"head_x": -4}, {"head_y": -4},
            ):
                with self.subTest(change=change):
                    sample = replace(frame, **change)
                    actual = renderer.render(sample).toImage()
                    self.assertEqual(actual, self.renderer().render(sample).toImage())
                    self.assertNotEqual(actual, first)
            self.assertEqual(len(renderer._head_pixmaps), 1)
            self.assertEqual(first, renderer.render(frame).toImage())

    def test_cache_hit_avoids_filesystem_and_refreshes_source_lru(self):
        size = QSize(*self.size)
        first = self.cache.scaled_pixmap(self.paths[0], size)
        self.cache.scaled_pixmap(self.paths[1], size)
        self.cache.budget_bytes = self.cache.stats()["bytes"]
        with patch.object(Path, "resolve", side_effect=AssertionError("cache hit touched disk")):
            self.assertIs(self.cache.scaled_pixmap(self.paths[0], size), first)
        self.cache.scaled_pixmap(self.paths[2], size)
        self.assertIs(self.cache.scaled_pixmap(self.paths[0], size), first)
        self.assertEqual(self.cache.stats()["misses"], 3)
        self.assertEqual(self.cache.stats()["evictions"], 1)

    def test_oversized_source_cannot_leave_an_orphan_variant(self):
        self.cache.budget_bytes = 1
        result = self.cache.scaled_pixmap(self.paths[0], QSize(*self.size))
        self.assertFalse(result.isNull())
        self.assertEqual(self.cache.stats()["bytes"], 0)
        self.assertEqual(self.cache.stats()["scaled"], 0)

    def test_resize_and_dpr_with_matching_physical_size(self):
        for dpr, size in [(2, (192, 288)), (1, (384, 576)), (1.5, (256, 384))]:
            self.cache.dpr = dpr
            frame = replace(self.thinking, display_size=size, pivot_display=(size[0] / 2, size[1]))
            for scale in (1.0, 0.875):
                pixmap = self.renderer(size).render(replace(
                    frame, registration_scale=scale, registration_scale_y=scale,
                ))
                self.assertEqual(pixmap.size(), QSize(384, 576))
                self.assertEqual(pixmap.devicePixelRatio(), dpr)


if __name__ == "__main__":
    unittest.main()
