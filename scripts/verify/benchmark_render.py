"""Run `python scripts/verify/benchmark_render.py` in a PySide6 environment.

Replay deterministic snapshots at 16 ms intervals. Timings cover only warm
QtRenderer.render() calls. Compare pixel digests on the same platform/Qt build.
"""
from __future__ import annotations

import hashlib
import math
import os
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["MIMI_DEBUG_LOG"] = "0"
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pet/mimi_app/src"))

from PySide6.QtWidgets import QApplication

from mimi_pet.action_library import ActionLibrary
from mimi_pet.asset_prefetch import AssetPrefetcher
from mimi_pet.config import load_config
from mimi_pet.engine import PetEngine
from mimi_pet.frame_player import FramePlayer
from mimi_pet.image_cache import ImageCache
from mimi_pet.outfits import OutfitCatalog
from mimi_pet.renderer import QtRenderer, build_snapshot
from mimi_pet.rig_model import load_rig_model


def scenes(config, library):
    engine = PetEngine(library, config)
    size = (engine.display_w, engine.display_h)
    initial = build_snapshot(engine.tick(1000.0, 0.016), engine, size)
    outfit = OutfitCatalog(ROOT / "pet/assets/characters/mimi/expansion_v1/presets.json").presets()[0]
    # Each outfit frame lasts 83 ms. Use a short loop that fits the decoded cache.
    yield "outfit", [
        replace(initial, mode="full_frame", frame_path=outfit.frames[i * 16 // 83 % 12])
        for i in range(240)
    ]
    action = library.get("harness_task_thinking_v1_12")
    player = FramePlayer()
    player.play(action)
    yield "thinking", [
        replace(initial, mode="full_frame", frame_path=player.advance(16).path,
                registration_scale=action.registration_scale, registration_scale_y=action.registration_scale_y)
        for _ in range(action.total_duration_ms // 16)
    ]
    live = [
        replace(initial, expression="neutral", eyes_closed=i % 96 < 5,
                mouth="talk" if i % 24 < 10 else "neutral", body_breathe=0.65 * math.sin(i / 38),
                head_x=8 * math.sin(i / 28), head_y=4 * math.cos(i / 22),
                head_angle=3 * math.sin(i / 32))
        for i in range(120)
    ]
    yield "live", live
    yield "steady", [replace(frame, head_x=3.2, head_y=1.5) for frame in live]


def measure(renderer, frames):
    digest = hashlib.sha256()
    for frame in frames:
        image = renderer.render(frame).toImage()
        digest.update(image.constBits())
    times = []
    for _ in range(7):
        start = time.perf_counter_ns()
        for frame in frames:
            renderer.render(frame)
        times.append((time.perf_counter_ns() - start) / len(frames) / 1000)
    gaze_bytes = sum(pm.width() * pm.height() * 4 for pm in renderer._head_pixmaps.values())
    stats = renderer.cache.stats()
    print(f"{len(frames):3d} frames {statistics.median(times):8.2f} us/frame  "
          f"image cache={stats['bytes'] / 2**20:5.1f} MiB  gaze={gaze_bytes / 2**20:5.1f} MiB  "
          f"sha256={digest.hexdigest()}")


def main():
    app = QApplication.instance() or QApplication([])
    print(f"Qt {app.platformName()}, DPR 2.0, median of 7 warm passes")
    config = load_config()
    manifest = Path(config["asset_manifest"])
    library = ActionLibrary(manifest)
    rig = load_rig_model(manifest.parent / library.live_rig["model"])
    for name, frames in scenes(config, library):
        cache = ImageCache(dpr=2.0, prefetcher=AssetPrefetcher(enabled=False))
        renderer = QtRenderer(cache, rig, frames[0].display_size, config.get("rig"),
                              flat_gaze_shift=config["live"]["flat_gaze_shift"],
                              flat_gaze_angle=config["live"]["flat_gaze_angle"])
        print(f"{name:8s}", end=" ")
        measure(renderer, frames)


if __name__ == "__main__":
    main()
