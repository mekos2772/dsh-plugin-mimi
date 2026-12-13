"""回归检查直接走打包素材、造型目录和播放引擎，无需 Qt 或联网。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PET = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PET / "mimi_app" / "src"))

from mimi_pet.action_library import ActionLibrary
from mimi_pet.config import load_config
from mimi_pet.engine import LANDING_MAX_MS, PetEngine
from mimi_pet.outfit_actions import repair_star_landing, repair_winter_walk
from mimi_pet.outfits import OutfitCatalog
from mimi_pet.state_machine import PetState


class OutfitRepairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = PET / "assets" / "characters" / "mimi" / "expansion_v1" / "presets.json"
        cls.catalog = OutfitCatalog(manifest)
        cls.raw = {p["id"]: p for p in json.loads(manifest.read_text(encoding="utf-8"))["presets"]}
        cls.config = load_config()
        cls.library = ActionLibrary(Path(cls.config["asset_manifest"]))

    def engine(self, name):
        engine = PetEngine(self.library, self.config)
        self.assertTrue(engine.set_outfit(self.catalog.get(name)))
        return engine

    def test_winter_walk_uses_only_clean_right_frames_and_keeps_gait(self):
        engine = self.engine("winter_scarf")
        self.assertTrue(engine.start_walk("right"))
        walk = engine.player.action
        raw = self.raw["winter_scarf"]["actions"]["walk_right"]
        paths = [(self.catalog.root / p).resolve() for p in raw["frames"]]
        red = {p.read_bytes() for p in self.catalog.get("festive_red").action_map["walk_right"]}
        self.assertEqual(walk.duration_ms, tuple(raw["duration_ms"]))
        self.assertEqual(len(walk.frames), len(paths))
        self.assertTrue(walk.loop)
        self.assertEqual(engine.outfit_action_frames("walk_right"), walk.frames)
        for i, (source, actual) in enumerate(zip(paths, walk.frames)):
            with self.subTest(frame=i + 1):
                self.assertIn(actual, paths)
                self.assertTrue(engine.is_outfit_asset(actual))
                self.assertFalse(actual.read_bytes() in red, f"红装混入 {actual.name}")
                if source.read_bytes() not in red:
                    self.assertEqual(actual, source)
                elif paths[-i].read_bytes() not in red:
                    self.assertEqual(actual, paths[-i])  # 往返循环里对应同一姿势
                self.assertNotEqual(actual, walk.frames[i - 1])
        self.assertTrue(engine.stop_walk())
        self.assertTrue(engine.start_walk("left"))
        left = self.raw["winter_scarf"]["actions"]["walk_left"]
        self.assertEqual(
            engine.player.action.frames, tuple((self.catalog.root / p).resolve() for p in left["frames"])
        )

    def test_replaced_winter_frames_take_priority_over_approximations(self):
        # 模拟同名文件已补齐，只有第 4 帧仍然是红装。第 120 帧应能直接补上第 4 帧。
        walk = tuple(Path("winter") / f"{i:04}.webp" for i in range(1, 123))
        red = tuple(Path("red") / p.name for p in walk)

        def frame_bytes(path):
            return b"red" if path == walk[3] else path.parent.name.encode()

        with patch.object(Path, "read_bytes", frame_bytes):
            self.assertEqual(repair_winter_walk(walk, red), walk[:3] + (walk[119],) + walk[4:])

    def test_star_lands_on_continuous_grounded_frames_and_unlocks_input(self):
        engine = self.engine("star_night")
        engine.begin_drag(500.0, 500.0, engine.now_s)
        self.assertEqual(engine.release(None, engine.now_s), "falling")
        engine.collide_ground(800.0)
        self.assertIs(engine.states.state, PetState.LANDING)
        action = engine.player.action
        self.assertEqual(action.frames, engine.outfit_action_frames("land_recover_v4_12"))
        self.assertEqual(len(action.frames), len(action.duration_ms))
        self.assertLessEqual(action.total_duration_ms, LANDING_MAX_MS)
        self.assertFalse(action.loop)
        self.assertTrue(all(engine.is_outfit_asset(p) for p in action.frames))
        ids = [int(p.stem) for p in action.frames]
        raw = self.raw["star_night"]["actions"]["land_recover"]["frames"]
        self.assertEqual(ids, list(range(18 if len(raw) == 55 else 1, 63)))
        for _ in range(100):
            engine.tick(engine.now_s + 0.01, 0.01, ground_y=800.0)
            if engine.states.state is PetState.IDLE:
                break
        self.assertTrue(engine.start_walk("right"))

    def test_star_repair_preserves_matching_timing_and_leaves_complete_actions_alone(self):
        full = tuple(Path(f"{i:04}.webp") for i in range(1, 63))
        timing = tuple(range(50, 112))
        self.assertEqual(repair_star_landing(full, timing), (full, timing))
        self.assertEqual(
            repair_star_landing(full[:8] + full[15:], timing[:8] + timing[15:]),
            (full[17:], timing[17:]),
        )

    def test_idle_timing_is_independent_of_action_and_drag_timings(self):
        for name, raw in self.raw.items():
            with self.subTest(outfit=name):
                outfit = self.catalog.get(name)
                self.assertEqual(len(outfit.frames), len(outfit.duration_ms))
                self.assertEqual(outfit.duration_ms, tuple(raw["duration_ms"]))
