"""预设造型目录：加载、校验、持久化当前选择。

Qt-free on purpose: the engine resolves an action id to concrete frames through
this module, so it must stay usable from the domain layer and from tests.

设计边界（见 docs/expansion/ROADMAP.md）：
* 只做“整套造型”，不做单件混搭。
* 造型分 display / daily 两级；display 只有待机循环，不参与走路/拖拽。
* 造型缺帧时回退默认造型，绝不把旧衣服的帧冒充新造型。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from .action_library import _abs_path
from .debug_log import dbg
from .outfit_actions import (
    action_is_hold,
    fallback_candidates,
    repair_star_landing,
    repair_winter_walk,
)

SCHEMA_VERSION = 1

#: 拖拽受力档位：造型画了几档就按几档取，没画就退化成这三档。
DRAG_BAND_TIERS: dict[str, str] = {
    "hold": "t00",
    "slow": "t00",
    "medium": "t05",
    "fast": "t10",
}

#: manifest 没写逐帧时长时的兜底（12fps，与动作素材的生成步长一致）。
FALLBACK_FRAME_MS = 83


@dataclass(frozen=True)
class OutfitSpec:
    """One complete preset look."""

    id: str
    name_zh: str
    description: str
    mode: str                      # "display" | "daily"
    frames: tuple[Path, ...]
    duration_ms: tuple[int, ...]
    loop: bool
    canvas: tuple[int, int]
    ground_pivot: tuple[int, int]
    #: 语义动作 id → 该造型自己的帧序列。缺项表示这套衣服没有这个动作。
    action_map: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    #: 动作 id → 逐帧时长（manifest 自带）。缺失时按 ``FALLBACK_FRAME_MS``。
    #: 素材的生成步长并不统一（动作 step=2、拖拽 step=4），一律用 83ms 会让
    #: 拖拽快一倍、落地从 0.8s 拖成 5s。
    action_durations: dict[str, tuple[int, ...]] = field(default_factory=dict)
    #: 拖拽受力档位 → 该造型自己的帧。缺档时按档位三档映射；仍然没有就由
    #: ``drag_fallback`` 决定画什么（默认用造型自己的待机帧）。
    drag_map: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    drag_durations: dict[str, tuple[int, ...]] = field(default_factory=dict)
    #: 拖拽完全没有素材时画什么：``"outfit"`` 用造型自己的待机帧（默认），
    #: ``"default"`` 才允许回退默认素材（仅当这套造型外貌＝默认外貌）。
    drag_fallback: str = "outfit"
    #: 这套造型的拖拽素材本身画的是哪个方向的姿势。
    #: ``"left"``  = 拖尾在右下，即"被往左拖"的姿势（大多数造型）；
    #: ``"right"`` = 反过来（实测 sporty / star_night）；
    #: ``"center"``/``""`` = 近乎直立，方向不重要。
    #: 渲染时按它决定往哪边拖要镜像——固定方向会有一半造型反掉。
    drag_face: str = ""

    @property
    def total_duration_ms(self) -> int:
        return sum(self.duration_ms)

    #: 日常套装必须具备的动作。缺一个就不该当成能穿出门的完整套装。
    #: 出门必需：能走、能被摸、能有基本反馈、落地不卡。
    REQUIRED_ACTIONS = (
        "walk_right", "head_pat", "cheek_poke", "celebrate", "land_recover",
    )

    @property
    def is_daily(self) -> bool:
        return self.mode == "daily" and self.missing_actions() == ()

    @property
    def supported_actions(self) -> tuple[str, ...]:
        return tuple(sorted(self.action_map))

    def missing_actions(self) -> tuple[str, ...]:
        """日常套装还缺哪些必要动作。展示造型不参与这个判定。"""
        if self.mode != "daily":
            return ()
        return tuple(a for a in self.REQUIRED_ACTIONS if a not in self.action_map)

    def supports(self, action_id: str) -> bool:
        return action_id in self.action_map

    def drag_frames(self, tier: str) -> tuple[Path, ...]:
        """该造型在某一档受力的帧；没有就返回空。"""
        return self.drag_map.get(tier, ())

    @property
    def has_drag(self) -> bool:
        return bool(self.drag_map)

    @property
    def has_dense_drag(self) -> bool:
        """是否画满了 t00–t10 逐档受力（只有 rain_coat 是）。"""
        return all(f"t{i:02d}" in self.drag_map for i in range(11))

    def drag_tier_for(self, pose_index: int, speed_band: str) -> str:
        """把引擎算出的连续受力档位落到这套造型真实拥有的档位上。

        画满 11 档就逐档跟随（pose_index 0..10）；只画了少数几档时按
        **整档位**取（``DRAG_BAND_TIERS``），绝不因为 pose_index 恰好等于
        某个存在的档而忽快忽慢地跳档——那会让拖拽动画每次移动都重新 seek 回
        第 0 帧，看着像卡住不动。
        """
        if not self.drag_map:
            return ""
        if self.has_dense_drag:
            exact = f"t{int(pose_index):02d}"
            if exact in self.drag_map:
                return exact
        for band in (speed_band, "hold"):
            tier = DRAG_BAND_TIERS.get(band, "t00")
            if tier in self.drag_map:
                return tier
        return sorted(self.drag_map)[0]

    def frames_for(self, action_id: str) -> tuple[tuple[Path, ...], str] | None:
        """解析这个动作该用本造型哪一套帧。

        返回 ``(frames, 实际命中的 id)``；命中 id 与请求 id 不同表示走了近似链
        （见 ``outfit_actions.OUTFIT_ACTION_FALLBACKS``）。一套都找不到时返回
        ``None``——调用方按状态结算，绝不借用默认服装的帧。
        """
        exact = self.action_map.get(action_id)
        if exact:
            return exact, action_id
        for candidate in fallback_candidates(action_id):
            frames = self.action_map.get(candidate)
            if frames:
                return frames, candidate
        return None

    def action_frames_and_durations(
        self, action_id: str
    ) -> tuple[tuple[Path, ...], tuple[int, ...], str] | None:
        """解析动作 → ``(frames, durations, 命中 id)``，时长直接取 manifest。

        素材生成步长不统一（动作 step=2 ≈12fps、拖拽 step=4 ≈6fps），
        统一按 83ms 播会把拖拽放快一倍。manifest 有逐帧时长时优先用它。
        """
        resolved = self.frames_for(action_id)
        if resolved is None:
            return None
        frames, used_id = resolved
        durations = self.action_durations.get(used_id)
        if durations is None or len(durations) != len(frames):
            durations = (FALLBACK_FRAME_MS,) * len(frames)
        return frames, durations, used_id

    def drag_frames_and_durations(self, tier: str) -> tuple[tuple[Path, ...], tuple[int, ...]]:
        """拖拽档位 → ``(frames, durations)``；没有该档返回空。"""
        frames = self.drag_map.get(tier, ())
        if not frames:
            return (), ()
        durations = self.drag_durations.get(tier)
        if durations is None or len(durations) != len(frames):
            durations = (FALLBACK_FRAME_MS,) * len(frames)
        return frames, durations

    def holds_pose(self, action_id: str) -> bool:
        """该动作退化到造型帧上时是否应该循环保持（坐/睡这类姿势）。"""
        resolved = self.frames_for(action_id)
        if resolved is None:
            return False
        _frames, used_id = resolved
        return used_id == "sit_idle" and action_is_hold(action_id)


@dataclass
class OutfitSelection:
    """Persisted choice; ``id`` empty means the built-in default look."""

    id: str = ""
    revision: int = 0
    store_error: str = ""
    _extra: dict = field(default_factory=dict)


def default_store_path() -> Path:
    override = os.environ.get("MIMI_OUTFIT_STATE_PATH")
    if override:
        return Path(override).expanduser()
    appdata = os.environ.get("APPDATA")
    base = (
        Path(appdata) / "MimiDesktopPet"
        if appdata
        else Path.home() / ".mimi-desktop-pet"
    )
    return base / "outfit.json"


class OutfitCatalog:
    """Strict allowlist of preset looks; never scans arbitrary folders."""

    def __init__(self, manifest_path: Path | str) -> None:
        self.manifest_path = Path(manifest_path).resolve()
        self.root = self.manifest_path.parent
        self._outfits: dict[str, OutfitSpec] = {}
        self.load_error = ""
        self._load()

    def _load(self) -> None:
        if not self.manifest_path.is_file():
            self.load_error = "造型目录不存在，使用默认外观。"
            return
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.load_error = "造型目录无法读取，使用默认外观。"
            dbg(f"outfit manifest unreadable: {exc}")
            return
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            self.load_error = "造型目录版本不兼容，使用默认外观。"
            return
        for raw in data.get("presets", []):
            spec = self._parse(raw)
            if spec is not None:
                self._outfits[spec.id] = spec
        winter = self.get("winter_scarf")
        if winter and winter.supports("walk_right"):
            festive = self.get("festive_red")
            winter.action_map["walk_right"] = repair_winter_walk(
                winter.action_map["walk_right"],
                festive.action_map.get("walk_right", ()) if festive else (),
            )
        if not self._outfits:
            self.load_error = "造型目录为空，使用默认外观。"

    def _parse(self, raw: dict) -> OutfitSpec | None:
        """Validate one entry; a bad look is skipped, never fatal."""
        try:
            if raw.get("status") != "usable" or raw.get("enabled") is not True:
                return None
            frames = tuple(_abs_path(self.root, value) for value in raw["frames"])
            idle_durations = tuple(int(value) for value in raw["duration_ms"])
            if not frames or len(frames) != len(idle_durations):
                dbg(f"outfit {raw.get('id')}: frame/duration count mismatch")
                return None
            if any(value <= 0 for value in idle_durations):
                dbg(f"outfit {raw.get('id')}: non-positive duration")
                return None
            # 只检查文件存在；解码由启动资产检查负责，避免领域层依赖 Qt。
            missing = [path for path in frames if not path.is_file()]
            if missing:
                dbg(f"outfit {raw.get('id')}: missing {len(missing)} frames")
                return None
            mode = str(raw.get("mode", "display"))
            if mode not in ("display", "daily"):
                mode = "display"
            action_map: dict[str, tuple[Path, ...]] = {}
            action_durations: dict[str, tuple[int, ...]] = {}
            for action_id, entry in (raw.get("actions") or {}).items():
                paths = tuple(_abs_path(self.root, value) for value in entry.get("frames", []))
                durations = tuple(int(v) for v in entry.get("duration_ms", []))
                if not paths or len(paths) != len(durations):
                    dbg(f"outfit {raw.get('id')}/{action_id}: count mismatch")
                    continue
                if raw["id"] == "star_night" and action_id == "land_recover":
                    paths, durations = repair_star_landing(paths, durations)
                if any(not path.is_file() for path in paths):
                    dbg(f"outfit {raw.get('id')}/{action_id}: missing frames")
                    continue
                action_map[str(action_id)] = paths
                if all(value > 0 for value in durations):
                    action_durations[str(action_id)] = durations
            drag_map: dict[str, tuple[Path, ...]] = {}
            drag_durations: dict[str, tuple[int, ...]] = {}
            for tier, entry in (raw.get("drag") or {}).items():
                paths = tuple(_abs_path(self.root, value) for value in entry.get("frames", []))
                durations = tuple(int(v) for v in entry.get("duration_ms", []))
                if not paths or len(paths) != len(durations):
                    dbg(f"outfit {raw.get('id')}/drag {tier}: count mismatch")
                    continue
                if any(not path.is_file() for path in paths):
                    dbg(f"outfit {raw.get('id')}/drag {tier}: missing frames")
                    continue
                drag_map[str(tier)] = paths
                if all(value > 0 for value in durations):
                    drag_durations[str(tier)] = durations
            return OutfitSpec(
                id=str(raw["id"]),
                name_zh=str(raw.get("name_zh", raw["id"])),
                description=str(raw.get("description", "")),
                mode=mode,
                frames=frames,
                duration_ms=idle_durations,
                loop=bool(raw.get("loop", True)),
                canvas=tuple(int(v) for v in raw.get("canvas", [512, 768])),
                ground_pivot=tuple(int(v) for v in raw.get("ground_pivot", [256, 744])),
                action_map=action_map,
                action_durations=action_durations,
                drag_map=drag_map,
                drag_durations=drag_durations,
                drag_fallback=(
                    "default" if str(raw.get("drag_fallback", "outfit")) == "default" else "outfit"
                ),
                drag_face=(
                    str(raw.get("drag_face", ""))
                    if str(raw.get("drag_face", "")) in ("left", "right", "center")
                    else ""
                ),
            )
        except (KeyError, TypeError, ValueError) as exc:
            dbg(f"outfit entry rejected: {exc}")
            return None

    # ------------------------------------------------------------- queries

    def get(self, outfit_id: str) -> OutfitSpec | None:
        return self._outfits.get(outfit_id)

    def presets(self) -> tuple[OutfitSpec, ...]:
        return tuple(self._outfits.values())

    def __len__(self) -> int:
        return len(self._outfits)

    def asset_paths(self) -> list[Path]:
        return [path for spec in self._outfits.values() for path in spec.frames]


class OutfitService:
    """Owns the remembered look and the display-mode decision."""

    def __init__(self, catalog: OutfitCatalog, store_path: Path | str | None = None) -> None:
        self.catalog = catalog
        self.store_path = Path(store_path) if store_path else default_store_path()
        self.selection = OutfitSelection()
        self._preview_id = ""
        self._load()

    # -------------------------------------------------------------- state

    def _load(self) -> None:
        if not self.store_path.is_file():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.selection.store_error = "已保存的造型记录无法读取，已回到默认外观。"
            dbg(f"outfit store unreadable: {exc}")
            return
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            self.selection.store_error = "造型记录版本不兼容，已回到默认外观。"
            return
        outfit_id = str(data.get("outfit_id", ""))
        if outfit_id and self.catalog.get(outfit_id) is None:
            # 保留偏好但不应用：造型可能被卸载，用户仍能看到它曾经的选择。
            self.selection.store_error = "选择的造型已不可用，已回到默认外观。"
            self.selection.id = ""
            self.selection._extra["missing"] = outfit_id
            return
        self.selection.id = outfit_id

    def current(self) -> OutfitSpec | None:
        """Active look, or None for the built-in default appearance."""
        if not self.selection.id:
            return None
        return self.catalog.get(self.selection.id)

    def is_display_mode(self) -> bool:
        spec = self.current()
        return bool(spec and not spec.is_daily)

    def preview(self, outfit_id: str) -> tuple[bool, str]:
        """试穿：只切换画面，不落盘、不改记住的选择。

        用户取消或重启后回到原造型，避免"随手点一下就被永久改掉"。
        """
        spec = self.catalog.get(outfit_id) if outfit_id else None
        if outfit_id and spec is None:
            return False, "这个造型已不可用。"
        self._preview_id = outfit_id
        return True, (f"试穿「{spec.name_zh}」。" if spec else "试回默认造型。")

    def cancel_preview(self) -> tuple[bool, str]:
        if not getattr(self, "_preview_id", ""):
            return False, "当前没有在试穿。"
        self._preview_id = ""
        return True, "已恢复原来的造型。"

    @property
    def preview_id(self) -> str:
        return getattr(self, "_preview_id", "")

    def preview_outfit(self) -> OutfitSpec | None:
        """试穿中的造型；None 表示没有试穿或试穿默认造型。"""
        pid = getattr(self, "_preview_id", "")
        if not pid:
            return None
        return self.catalog.get(pid)

    def effective(self) -> OutfitSpec | None:
        """当前应该显示哪套：试穿优先。"""
        if getattr(self, "_preview_id", None) is not None and self._preview_id:
            return self.catalog.get(self._preview_id)
        return self.current()

    def select(self, outfit_id: str) -> tuple[bool, str]:
        """Switch look. Returns ``(ok, message)``; never raises for bad input."""
        self._preview_id = ""
        if not outfit_id:
            self.selection.id = ""
            return self._save("已恢复默认造型。")
        spec = self.catalog.get(outfit_id)
        if spec is None:
            return False, "这个造型已不可用，请重新选择。"
        self.selection.id = outfit_id
        note = f"已换上「{spec.name_zh}」。"
        if spec.is_daily:
            note += f"可做 {len(spec.supported_actions)} 个动作。"
        else:
            missing = spec.missing_actions()
            if missing:
                note += f"这是展示造型，还缺 {len(missing)} 个日常动作，暂不走路。"
            else:
                note += "这是展示造型，走路和拖拽会先用静态方式呈现。"
        return self._save(note)

    def _save(self, ok_message: str) -> tuple[bool, str]:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "outfit_id": self.selection.id,
        }
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.store_path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, self.store_path)
            self.selection.store_error = ""
            return True, ok_message
        except OSError as exc:
            dbg(f"outfit save failed: {exc}")
            self.selection.store_error = "造型已切换，但没能保存；重启后会恢复上一次的选择。"
            return True, ok_message + "\n" + self.selection.store_error
