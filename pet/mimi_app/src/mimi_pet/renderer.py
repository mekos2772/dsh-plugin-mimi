"""Rendering: RenderSnapshot plus the Qt compositor for full frames and the
layered rig.

``RenderSnapshot`` is plain data (no Qt types) so the engine layer never
depends on Qt. Only ``QtRenderer`` touches QPixmap/QPainter and it is used
exclusively by the GUI adapter.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QTransform

from .engine import EngineFrame, PetEngine
from .frame_player import FrameSample
from .image_cache import ImageCache
from .rig_model import RigModel, resolve_expression_master
from .state_machine import PetState

# A tracked plate includes the entire character (1.5 MiB at 256×384, DPR 2).
# Keep at most 64 such plates, down from 560 possible quarter-pixel positions.
_GAZE_BUDGET_BYTES = 96 * 1024 * 1024


@contextmanager
def _painting(device):
    """QPainter bound to ``device`` with guaranteed teardown.

    ``QPainter(device)`` starts painting immediately, and Qt requires
    ``end()`` before the paint device may be destroyed. A Python exception
    escaping the transaction would otherwise leave the device marked active,
    and Qt then tears down a device that is still being painted. That
    invariant violation is not a catchable Python error — it surfaces as a
    process-level abort during cleanup, so wrapping it in ``on_tick`` does not
    help. Enforcing it here, at the ownership boundary of each composite,
    keeps every future drawing addition safe by construction.
    """
    painter = QPainter(device)
    try:
        yield painter
    finally:
        if painter.isActive():
            painter.end()


@dataclass(frozen=True)
class RenderSnapshot:
    mode: str  # "full_frame" | "rig" | "drag_pose"
    frame_path: Path | None
    expression: str
    state: str
    action_id: str | None
    frame_index: int | None
    frame_total: int | None
    root_x: float
    root_y: float
    vx: float
    vy: float
    grab_dx: float
    grab_dy: float
    direction: str
    speed_band: str
    pose_set: str
    drag_speed: float
    body_tilt: float
    hair_lag: float
    skirt_lag: float
    display_size: tuple[int, int]
    pivot_display: tuple[float, float]
    ground_y: float | None
    # Independent expression channels (flat-rig patch compositing). ``mouth``
    # is neutral/happy/talk; ``eyes_closed`` is the blink channel. Legacy
    # whole-swap rigs fold them back into ``expression`` instead.
    mouth: str = "neutral"
    eyes_closed: bool = False
    # Live layer parameters (None when rendering a full frame).
    body_breathe: float = 0.0
    head_angle: float = 0.0
    head_x: float = 0.0
    head_y: float = 0.0
    root_drag_x: float = 0.0
    root_drag_y: float = 0.0
    # Hybrid drag pose loop info.
    drag_pose_set: str | None = None
    drag_pose_index: int | None = None
    #: 造型拖拽的程序化离地高度（像素）；默认素材已有画好的悬空姿势，恒为 0。
    drag_lift: float = 0.0
    #: 造型拖拽的摆荡锚点（窗口坐标）；None 表示不额外旋转。
    drag_anchor: tuple[float, float] | None = None
    #: 造型拖拽是否水平镜像。素材只画了一套朝左倒的姿势，向右拖时不镜像
    #: 就会"往右拖也像往左拖"。默认素材左右各有一套，恒为 False。
    drag_mirror: bool = False
    #: 落地时的程式化纵向压缩系数（1.0 = 原样）。造型的 land_recover 素材几乎
    #: 不动，靠它补出"蹲下去再回弹"的观感；默认素材恒为 1.0。
    land_squash: float = 1.0
    # One-time fixed registration scale (never per-frame alpha fit).
    registration_scale: float = 1.0
    registration_scale_y: float = 1.0
    bubble_text: str | None = None
    click_react: float = 0.0


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def build_snapshot(frame: EngineFrame, engine: PetEngine, display_size: tuple[int, int]) -> RenderSnapshot:
    """Turn an engine frame into pure render data; never mutates the engine."""
    full_frame = frame.sprite is not None and frame.state in (
        PetState.PERFORMING,
        PetState.LANDING,
        PetState.SLEEPING,
    )
    drag_pose = frame.state is PetState.DRAGGING and frame.drag_pose_path is not None
    drag = frame.drag if frame.state is PetState.DRAGGING else None
    # 穿着造型时，画面只能出现这套衣服自己的帧：
    #   1) 造型自己的动作帧（_playable_spec 已经保证只解析到造型帧）
    #   2) 造型自己的拖拽帧
    #   3) 造型自己的待机/保持帧（坠落、刚抓起、没有拖拽素材时用它顶住）
    # 只有当这三样都没得画、或者根本没穿造型时，才回退默认外观的 live rig。
    # 旧实现在这里写死 `state is IDLE`，于是坠落和"抓手第一帧"会突然变回
    # 默认衣服——正是造型功能最想避免的观感。
    outfit_frame = frame.outfit_frame
    worn_look = engine.outfit is not None
    if worn_look:
        if full_frame and not engine.is_outfit_asset(frame.sprite.path):
            full_frame = False
        if drag_pose and not engine.is_outfit_asset(frame.drag_pose_path):
            drag_pose = False
    # 造型的"拖拽"素材其实是站姿（脚底仍在地面线上），和待机几乎一样；
    # 默认素材才是真正画成"被拎住悬空"的。所以穿造型拖动时，画面完全没有
    # "被抓起来"的反馈——用户以为拖拽没生效。
    # 这里给造型拖拽补上程序化的"离地 + 摆荡"：整体抬离地面，并按水平速度
    # 绕头顶摆动。默认素材已经有画好的姿势，保持原样不受影响。
    # 造型落地：素材几乎不动，按播放进度补一个"触地 → 最低点 → 回弹"的压缩。
    # 默认素材的 land_recover 本身就有 147px 的下蹲幅度，保持原样。
    land_squash = 1.0
    if worn_look and frame.state is PetState.LANDING and engine.player.action is not None:
        action = engine.player.action
        total = max(1.0, float(action.total_duration_ms))
        progress = _clamp(engine.player.elapsed_ms / total, 0.0, 1.0)
        # 触地即受力：默认落地素材第 2 帧就位移 91px，造型素材前 5 帧几乎为 0
        # （实测 0,1,0,0,0），所以必须**在落地瞬间**就把压缩打到接近最低，
        # 否则观感就是"落到地上停一会儿才蹲"。
        if progress < 0.10:
            dip = progress / 0.10
            land_squash = 1.0 - 0.16 * (dip ** 0.5)      # 80ms 内压到 0.84
        elif progress < 0.45:
            rise = (progress - 0.10) / 0.35
            land_squash = 0.84 + 0.05 * (rise ** 0.8)    # 轻微回弹到 0.89
        else:
            rise = (progress - 0.45) / 0.55
            land_squash = 0.89 + 0.11 * min(1.0, rise ** 0.7)  # 慢慢站直
        land_squash = _clamp(land_squash, 0.82, 1.0)
    outfit_drag = drag_pose and worn_look
    drag_lift = 0.0
    drag_anchor: tuple[float, float] | None = None
    drag_mirror = False
    if outfit_drag:
        display_w, display_h = display_size
        speed_ratio = _clamp(abs(frame.vx) / 1200.0, 0.0, 1.0)
        # 一抓住就已经离地（不依赖速度），拖动越快抬得越高。
        drag_lift = (0.030 + 0.030 * speed_ratio) * display_h
        # 绕头顶/头发位置摆动，像被拎着头发带走；幅度要明显可见。
        drag_anchor = (display_w * 0.5, display_h * 0.40)
        # 造型只画了一套拖拽图，必须按**素材实际朝向**决定镜像哪一边。
        # 实测大多数造型是"左拖姿势"（拖尾在右下），但 sporty / star_night
        # 画的是"右拖姿势"——固定成"往右拖就镜像"会让这两套左右反掉。
        # drag_face 由 scripts/pipeline 测量后写进 manifest。
        face = getattr(engine.outfit, "drag_face", "") or ""
        if frame.vx > 0 and face == "right":
            drag_mirror = False       # 素材本来就是右拖姿势
        elif frame.vx < 0 and face == "right":
            drag_mirror = True        # 往左拖才需要镜像
        else:
            drag_mirror = frame.vx > 0
    if frame.state is PetState.FALLING:
        # 造型是一张静态站姿帧，只有世界坐标在下移；给个随水平速度的倾角，
        # 下落过程才看得出"在掉"，落地也才不会显得凭空静止。
        scale = 20.0 if worn_look else 12.0
        tilt = _clamp(-frame.vx / 1000.0 * scale, -scale, scale)
        hair_lag = _clamp(tilt * 0.85, -10.0, 10.0)
        skirt_lag = _clamp(tilt * 0.58, -7.0, 7.0)
    elif drag is not None:
        tilt = drag.body_drag_angle
        hair_lag = drag.hair_drag_lag
        skirt_lag = drag.skirt_drag_lag
    else:
        tilt = hair_lag = skirt_lag = 0.0
    if outfit_drag:
        # 倾角符号必须和物理一致：被拎住头顶往左移动时，身体拖在右侧
        # （脚朝右），往右移动时脚朝左。默认素材就是这样画的（左拖时脚
        # 相对中轴 +7.6）。用 -vx 会让脚朝相反方向，看起来"拖的方向反了"。
        tilt = _clamp(frame.vx / 900.0 * 13.0, -13.0, 13.0)
        # 只有单帧素材的造型（rain_coat / pajama / summer_dress / sporty /
        # maid_blue）光靠倾角不够"活"，再叠一层绕头顶的摆动：按时间做正弦，
        # 水平速度决定幅度。这样即使素材是一张静止图，拖起来也在荡。
        swing = math.sin(frame.live.head_angle * 3.0) if frame.live else 0.0
        tilt += _clamp(swing * 3.2, -3.2, 3.2)
        hair_lag = _clamp(tilt * 0.9, -12.0, 12.0)
        skirt_lag = _clamp(tilt * 0.6, -8.0, 8.0)
    total = len(engine.player.action.frames) if engine.player.action else None
    if full_frame:
        mode, path, index = "full_frame", frame.sprite.path, frame.sprite.index
        action = engine.player.action
        registration_scale = action.registration_scale if action else 1.0
        registration_scale_y = action.registration_scale_y if action else 1.0
    elif drag_pose:
        mode, path, index = "drag_pose", frame.drag_pose_path, frame.drag_pose_index
        action = engine.drag_pose_player.action
        registration_scale = action.registration_scale if action else 1.0
        registration_scale_y = action.registration_scale_y if action else 1.0
    elif worn_look and outfit_frame is not None:
        mode, path, index = "full_frame", outfit_frame, None
        registration_scale = registration_scale_y = 1.0
    else:
        mode, path, index = "rig", None, None
        registration_scale = registration_scale_y = 1.0
    return RenderSnapshot(
        mode=mode,
        frame_path=path,
        expression=frame.expression,
        mouth=frame.mouth,
        eyes_closed=frame.eyes_closed,
        state=frame.state.name,
        action_id=frame.action_id,
        frame_index=index,
        frame_total=total,
        root_x=frame.root_x,
        root_y=frame.root_y,
        vx=frame.vx,
        vy=frame.vy,
        grab_dx=frame.grab_dx,
        grab_dy=frame.grab_dy,
        direction=drag.direction if drag else "",
        speed_band=drag.speed_band if drag else "",
        pose_set=drag.pose_set if drag else "",
        drag_speed=drag.drag_speed if drag else 0.0,
        body_tilt=tilt,
        hair_lag=hair_lag,
        skirt_lag=skirt_lag,
        display_size=display_size,
        pivot_display=(engine.pivot_display_x, engine.pivot_display_y),
        ground_y=frame.ground_y,
        body_breathe=frame.live.body_breathe if frame.live else 0.0,
        head_angle=frame.live.head_angle if frame.live else 0.0,
        head_x=frame.live.head_x if frame.live else 0.0,
        head_y=frame.live.head_y if frame.live else 0.0,
        root_drag_x=drag.root_drag_x if drag else 0.0,
        root_drag_y=drag.root_drag_y if drag else 0.0,
        drag_pose_set=frame.drag_pose_set,
        drag_pose_index=index if drag_pose else None,
        drag_lift=drag_lift,
        drag_anchor=drag_anchor,
        drag_mirror=drag_mirror,
        land_squash=land_squash,
        registration_scale=registration_scale,
        registration_scale_y=registration_scale_y,
        bubble_text=frame.bubble_text,
        click_react=frame.click_react,
    )


class QtRenderer:
    """Composes a RenderSnapshot into a QPixmap at the display size.

    The rig is composed with the authored model.json transforms and then
    registered onto the full-frame ground root with ONE fixed calibration
    (read from config["rig"], computed once by tools/calibrate_rig_root.py).
    Nothing here is recomputed from alpha bounding boxes per frame.
    """

    def __init__(
        self,
        cache: ImageCache,
        rig: RigModel,
        display_size: tuple[int, int],
        calibration: dict | None = None,
        gaze_translation_scale: float = 0.35,
        gaze_hair_counter_scale: float = 0.3,
        flat_gaze_shift: float = 1.0,
        flat_gaze_angle: float = 0.35,
    ) -> None:
        self.cache = cache
        self.rig = rig
        self.display_w, self.display_h = display_size
        calibration = calibration or {}
        master_scale = float(calibration.get("master_scale", 1.0))
        master_offset_x = float(calibration.get("master_offset_x", 0.0))
        master_offset_y = float(calibration.get("master_offset_y", 0.0))
        # Cursor gaze combines independent iris motion with a small neck turn.
        # Head translation remains heavily damped so the face never drifts.
        self._gaze_translation_scale = gaze_translation_scale
        self._gaze_hair_counter_scale = gaze_hair_counter_scale
        # Flat rig (v5): whole-body attention multipliers. The single master
        # plate cannot separate, so these stay clearly visible (the historical
        # 0.12 damping read as "no tracking at all").
        self._flat_gaze_shift = flat_gaze_shift
        self._flat_gaze_angle = flat_gaze_angle
        # Layer images are scaled from the 1024x1536 master to the window.
        self._px_scale = self.display_w / rig.canvas[0]
        # Fixed registration of the composed rig onto the full-frame ground
        # root (see tools/calibrate_rig_root.py). Applied once per layer as:
        #   pivot_s = pivot * _px_scale            (rotation centre)
        #   layer_scale = base_scale * master_scale
        #   translate = (pivot + offset) * master_scale * _px_scale + _ty_disp
        self._master_scale = master_scale
        self._tx_disp = master_offset_x * self._px_scale
        self._ty_disp = master_offset_y * self._px_scale
        # Pickup anchor near the collar: derived from the head pivot (chin/
        # neck area) after calibration. Body drag tilt rotates around this
        # point so the character swings from its collar like being carried,
        # never like a pendulum rocking on its feet.
        self._flat_rig = False
        try:
            head_pivot = rig.layer("head_expression").pivot[1]
        except KeyError:
            # Flat rig (v5): no head layer; expressions swap the whole master.
            head_pivot = 654.0
            self._flat_rig = True
        self._pickup_y = head_pivot * master_scale * self._px_scale + self._ty_disp
        self._layer_pixmaps: dict[str, QPixmap] = {}
        self._head_pixmaps: OrderedDict[tuple[float, float], QPixmap] = OrderedDict()
        self._last_registered: tuple[tuple, QPixmap] | None = None
        self._last_expression: tuple[tuple, QPixmap] | None = None

    # ------------------------------------------------------------- canvas

    def _new_canvas(self) -> QImage:
        """新建一张与显示尺寸一致、但按物理像素分配的透明画布。

        关键点：**必须带上 devicePixelRatio**。缓存里的帧是 ``dpr=2`` 的
        512×768 位图；如果这里按逻辑尺寸 256×384、dpr=1 建画布，落地时
        画出来就会被放大插值——待机清晰、落地发糊，观感上就是"抽搐/抖动"。
        """
        dpr = float(getattr(self.cache, "dpr", 1.0) or 1.0)
        canvas = QImage(
            max(1, int(round(self.display_w * dpr))),
            max(1, int(round(self.display_h * dpr))),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        canvas.setDevicePixelRatio(dpr)
        canvas.fill(Qt.GlobalColor.transparent)
        return canvas

    def _finish_canvas(self, canvas: QImage) -> QPixmap:
        pixmap = QPixmap.fromImage(canvas)
        pixmap.setDevicePixelRatio(float(canvas.devicePixelRatio() or 1.0))
        return pixmap

    # ------------------------------------------------------------------ API

    def render(self, snapshot: RenderSnapshot) -> QPixmap:
        if snapshot.mode == "drag_pose" and snapshot.frame_path is not None:
            return self._render_drag_pose(snapshot)
        if snapshot.mode == "full_frame" and snapshot.frame_path is not None:
            return self._render_full_frame(snapshot)
        return self._render_rig(snapshot)

    def _render_full_frame(self, snapshot: RenderSnapshot) -> QPixmap:
        """Full frame with its ONE-TIME fixed registration scale applied.

        The scale is authored in the manifest (e.g. land_recover was
        generated ~9% larger than the rest) and applied about the ground
        pivot; nothing here is recomputed from alpha bounding boxes.

        造型的 ``land_recover`` 素材几乎不动（帧间差异 4–5，垂直位移 14–19px），
        而默认落地素材是 22.5 / 147px。落在地面上时如果只有那套"站着"的帧，
        观感就是"掉下去以后没动作"。这里按落地进度叠一个程式化的下蹲-回弹，
        只对造型落地生效，默认素材不受影响。
        """
        pixmap = self.cache.scaled_pixmap(snapshot.frame_path, QSize(self.display_w, self.display_h))
        scale_x = snapshot.registration_scale
        scale_y = snapshot.registration_scale_y
        squash = snapshot.land_squash
        if (
            abs(scale_x - 1.0) < 1e-6
            and abs(scale_y - 1.0) < 1e-6
            and abs(squash - 1.0) < 1e-6
        ):
            return pixmap
        # A thinking/tool frame lasts several ticks. Only its source and the
        # exact transform affect this plate. Bubbles and scenery draw later.
        key = (pixmap.cacheKey(), scale_x, scale_y, squash, snapshot.pivot_display, snapshot.body_tilt)
        if self._last_registered is not None and self._last_registered[0] == key:
            return self._last_registered[1]
        pivot_x, pivot_y = snapshot.pivot_display
        canvas = self._new_canvas()
        with _painting(canvas) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            transform = QTransform()
            # 以脚底为锚点：纵向压缩时脚不离地；下落时绕脚底小幅倾斜，
            # 让"正在掉"有可见迹象（造型只有一张站姿帧，不倾斜就像静止悬停）。
            transform.translate(pivot_x, pivot_y)
            if snapshot.body_tilt:
                transform.rotate(snapshot.body_tilt)
            transform.scale(scale_x, scale_y * squash)
            transform.translate(-pivot_x, -pivot_y)
            painter.setTransform(transform)
            painter.drawPixmap(0, 0, pixmap)
        result = self._finish_canvas(canvas)
        self._last_registered = (key, result)
        return result

    def _render_drag_pose(self, snapshot: RenderSnapshot) -> QPixmap:
        """Hybrid drag: the approved pose frame plus program micro-tune.

        v13 frames already share one fixed top pickup anchor. The tiny residual
        rotation is applied around that same point; frames are never fitted.

        造型拖拽（``drag_anchor`` 非空）走另一条路：素材是站姿，必须程序化
        抬离地面并绕头顶摆荡，否则拖动时画面和站着一样，像是没反应。
        """
        pixmap = self.cache.scaled_pixmap(snapshot.frame_path, QSize(self.display_w, self.display_h))
        scale_x = snapshot.registration_scale
        scale_y = snapshot.registration_scale_y
        if (
            abs(scale_x - 1.0) < 1e-6
            and abs(scale_y - 1.0) < 1e-6
            and not snapshot.body_tilt
            and not snapshot.root_drag_x
            and not snapshot.drag_lift
            and not snapshot.drag_mirror
        ):
            return pixmap
        canvas = self._new_canvas()
        with _painting(canvas) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            if snapshot.drag_anchor is not None:
                anchor_x, anchor_y = snapshot.drag_anchor
            else:
                anchor_x = 256.0 * self.display_w / 512.0
                anchor_y = 80.0 * self.display_h / 768.0
            transform = QTransform()
            transform.translate(anchor_x, anchor_y)
            transform.scale(scale_x, scale_y)
            transform.rotate(snapshot.body_tilt)
            transform.translate(-anchor_x, -anchor_y)
            transform.translate(snapshot.root_drag_x, -snapshot.drag_lift)
            if snapshot.drag_mirror:
                # 以窗口中线为轴水平镜像：人物朝右倒，头发往左甩，
                # 和"被往右拖"一致。只影响造型拖拽，默认素材左右各有一套。
                transform.translate(self.display_w, 0.0)
                transform.scale(-1.0, 1.0)
            painter.setTransform(transform)
            painter.drawPixmap(0, 0, pixmap)
        return self._finish_canvas(canvas)

    def _layer_pixmap(self, layer_name: str, file: Path) -> QPixmap:
        key = f"{layer_name}:{file}"
        pixmap = self._layer_pixmaps.get(key)
        if pixmap is None:
            pixmap = self.cache.scaled_pixmap(file, QSize(self.display_w, self.display_h))
            self._layer_pixmaps[key] = pixmap
        return pixmap

    # ------------------------------------------------------------------ rig

    def _render_rig(self, snapshot: RenderSnapshot) -> QPixmap:
        canvas = self._new_canvas()
        # Resolve everything the layers need BEFORE opening the painting
        # transaction, so a failure here cannot leave a painter behind.
        breathe = snapshot.body_breathe
        body_tilt = snapshot.body_tilt
        ground_x, ground_y = snapshot.pivot_display
        # Drag/fall tilt swings the character around the collar pickup anchor
        # (fixed height), not around the feet.
        tilt_center_y = self._pickup_y if body_tilt else ground_y
        breathe_scale = 1.0 + breathe * 0.006
        # Click reaction: a soft vertical squash and rebound (0..1 pulse).
        click_squash = 1.0 - snapshot.click_react * 0.05
        head_file = None if self._flat_rig else self._head_file(snapshot.expression)

        with _painting(canvas) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            for layer in self.rig.layers:
                if layer.experimental:
                    # skirt_hem is an experimental front-skirt layer with NO
                    # calibration in fit_report.json and no placement in the
                    # official rig preview script. Compositing it uncalibrated
                    # draws a second, misaligned skirt in front of the body.
                    # Keep its parameters reserved but never render it.
                    continue
                self._draw_layer(
                    painter,
                    layer,
                    snapshot,
                    ground_x,
                    tilt_center_y,
                    breathe,
                    breathe_scale,
                    body_tilt,
                    head_file,
                    click_squash=click_squash,
                )

        # Root spring offset: the character sways inside the fixed window.
        # The vertical spring is suppressed while dragging: without vertical
        # drag assets the character must keep one fixed height (no crouch
        # bobbing from mouse Y jitter).
        root_drag_y = 0.0 if snapshot.state == "DRAGGING" else snapshot.root_drag_y
        if snapshot.root_drag_x or root_drag_y:
            shifted = self._new_canvas()
            with _painting(shifted) as p2:
                p2.drawImage(QPointF(snapshot.root_drag_x, root_drag_y), canvas)
            canvas = shifted
        return self._finish_canvas(canvas)

    def _master_expression_file(self, expression: str) -> Path | None:
        """Flat rig (v5): blink/smile variants replace the whole master image."""
        if not self._flat_rig or not self.rig.expressions:
            return None
        # Shared resolver: the startup asset check has to validate the very
        # same file, so the path logic may only exist in one place.
        return resolve_expression_master(self.rig, expression) or resolve_expression_master(
            self.rig, "neutral"
        )

    def _head_file(self, expression: str) -> Path:
        head = self.rig.layer("head_expression")
        filename = self.rig.expressions.get(expression) or self.rig.expressions.get("neutral")
        if filename is None or filename not in head.switches:
            filename = head.switches[0] if head.switches else head.file.name
        return head.file.parent / filename

    @staticmethod
    def _normalised_parameter(value: float, limits: dict[str, float] | None) -> float:
        if not limits:
            return _clamp(value, -1.0, 1.0)
        default = float(limits.get("default", 0.0))
        relative = value - default
        span = float(limits.get("max" if relative >= 0 else "min", 1.0)) - default
        if not span:
            return 0.0
        return _clamp(relative / abs(span), -1.0, 1.0)

    def _tracked_pixmap(
        self,
        snapshot: RenderSnapshot,
        fallback_layer: str,
        fallback_file: Path,
        expression: str | None = None,
    ) -> QPixmap:
        """Return an exact rest plate or a clipped moving-iris composite."""
        tracking = self.rig.eye_tracking
        active = snapshot.expression if expression is None else expression
        if tracking is None or active not in tracking.supported_expressions:
            return self._layer_pixmap(fallback_layer, fallback_file)

        x_name, y_name = tracking.source_parameters
        eye_x = self._normalised_parameter(snapshot.head_x, self.rig.parameters.get(x_name))
        eye_y = self._normalised_parameter(snapshot.head_y, self.rig.parameters.get(y_name))
        dx = eye_x * tracking.max_offset[0] * self._px_scale
        dy = eye_y * tracking.max_offset[1] * self._px_scale

        # Quarter-pixel quantisation prevents cache churn while staying much
        # smoother than the one-pixel jumps visible at the 512px runtime size.
        dx = round(dx * 4.0) / 4.0
        dy = round(dy * 4.0) / 4.0
        if abs(dx) < 0.125 and abs(dy) < 0.125:
            # Exact approved master at rest: no compositing differences and no
            # possibility of a one-frame pop when auto-blink starts.
            return self._layer_pixmap(fallback_layer, fallback_file)
        key = (dx, dy)
        cached = self._head_pixmaps.get(key)
        if cached is not None:
            self._head_pixmaps.move_to_end(key)
            return cached

        base = self._layer_pixmap("eye_base", tracking.base_file)
        irises = self._layer_pixmap("eye_irises", tracking.irises_file)
        clip = self._layer_pixmap("eye_clip", tracking.clip_file)
        foreground = self._layer_pixmap("eye_foreground", tracking.foreground_file)

        moved = self._new_canvas()
        with _painting(moved) as eye_painter:
            eye_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            eye_painter.drawPixmap(QPointF(dx, dy), irises)
            eye_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            eye_painter.drawPixmap(0, 0, clip)

        # Qt detaches the image on first write, preserving the cached base.
        composed = base.toImage()
        with _painting(composed) as painter:
            painter.drawImage(0, 0, moved)
            painter.drawPixmap(0, 0, foreground)
        result = self._finish_canvas(composed)
        self._head_pixmaps[key] = result
        plate_bytes = result.width() * result.height() * 4
        while len(self._head_pixmaps) * plate_bytes > _GAZE_BUDGET_BYTES:
            self._head_pixmaps.popitem(last=False)
        return result

    def _head_pixmap(self, snapshot: RenderSnapshot, head_file: Path) -> QPixmap:
        """Layered-rig compatibility wrapper around eye tracking."""
        return self._tracked_pixmap(snapshot, "head_expression", head_file)

    def _flat_master_pixmap(self, snapshot: RenderSnapshot, master_file: Path) -> QPixmap:
        """v5 whole-character plate with independent, clipped iris motion.

        With region patches the tracked neutral base is always the plate and
        mouth/eyelid patches compose on top, so a blink keeps the smile and
        the irises never snap between states. Rigs without patches fall back
        to the legacy whole-master swap.
        """
        patches = self.rig.expression_patches
        if patches is None:
            return self._tracked_pixmap(snapshot, "character_master", master_file)
        base = self._tracked_pixmap(
            snapshot, "character_master", master_file, expression="neutral"
        )
        mouth_key = {
            "happy": ("patch_mouth_happy", patches.mouth_happy),
            "talk": ("patch_mouth_talk", patches.mouth_talk),
        }.get(snapshot.mouth)
        if mouth_key is None and not snapshot.eyes_closed:
            return base
        # Only the patches are reusable. Breathing, gaze and the other live
        # transforms are applied to the plate on every tick in _draw_layer.
        patch_key = (base.cacheKey(), snapshot.eyes_closed, snapshot.mouth)
        if self._last_expression is not None and self._last_expression[0] == patch_key:
            return self._last_expression[1]
        image = base.toImage()
        with _painting(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            if snapshot.eyes_closed:
                # Lids first: they cover the tracked irises completely.
                painter.drawPixmap(
                    0, 0, self._layer_pixmap("patch_lids_blink", patches.lids_blink)
                )
            if mouth_key is not None:
                # The mouth is stamped last: in the few overlap rows the two
                # paste ellipses share, the active mouth wins the lids' cheek
                # feather, keeping the smile/lips intact.
                key, file = mouth_key
                painter.drawPixmap(0, 0, self._layer_pixmap(key, file))
        result = QPixmap.fromImage(image)
        self._last_expression = (patch_key, result)
        return result

    def _draw_layer(
        self,
        painter: QPainter,
        layer,
        snapshot: RenderSnapshot,
        ground_x: float,
        ground_y: float,
        breathe: float,
        breathe_scale: float,
        body_tilt: float,
        head_file: Path | None,
        click_squash: float = 1.0,
    ) -> None:
        if layer.name == "head_expression":
            assert head_file is not None
            pixmap = self._head_pixmap(snapshot, head_file)
        elif layer.name == "character_master":
            pixmap = self._flat_master_pixmap(snapshot, layer.file)
        else:
            pixmap = self._layer_pixmap(layer.name, layer.file)
        # Rotation centre in display px (layer image is the master scaled to
        # the window).
        px = layer.pivot[0] * self._px_scale
        py = layer.pivot[1] * self._px_scale
        # Fixed calibration: layer scale = authored base_scale * master_scale;
        # translate = (pivot + authored offset) * master_scale * px_scale.
        layer_scale = layer.base_scale * self._master_scale
        tx = (layer.pivot[0] + layer.base_offset[0]) * self._master_scale * self._px_scale + self._tx_disp
        ty = (layer.pivot[1] + layer.base_offset[1]) * self._master_scale * self._px_scale + self._ty_disp

        extra_x = extra_y = 0.0
        local_angle = 0.0
        scale_x = layer_scale
        scale_y = layer_scale
        if layer.name == "head_expression":
            # Damped translation (micro-shift) + rotation about the neck-side
            # pivot: reads as a subtle turn, not a drifting head.
            extra_x = snapshot.head_x * self._gaze_translation_scale
            extra_y = snapshot.head_y * self._gaze_translation_scale
            local_angle = snapshot.head_angle
        elif layer.name == "body_base":
            scale_y = layer_scale * breathe_scale * click_squash
            # Keep the feet from drifting while breathing: compensate the
            # scale about the body pivot.
            extra_y = breathe * 0.006 * (ground_y - py)
            extra_y += (click_squash - 1.0) * (ground_y - py)
        elif layer.name == "character_master":
            # v5 uses the exact action-derived full character as one stable
            # plate: whole-body attention (foot-anchored, so the feet never
            # slide) plus foot-anchored breathing. One plate cannot separate.
            scale_y = layer_scale * breathe_scale * click_squash
            extra_y = breathe * 0.006 * (ground_y - py)
            extra_y += (click_squash - 1.0) * (ground_y - py)
            extra_x += snapshot.head_x * self._gaze_translation_scale * self._flat_gaze_shift
            extra_y += (
                snapshot.head_y
                * self._gaze_translation_scale
                * self._flat_gaze_shift
                * 0.8
            )
            local_angle = snapshot.head_angle * self._flat_gaze_angle
        elif layer.name in ("arm_left", "arm_right"):
            local_angle = breathe * 0.18 * 5.0
        elif layer.name == "back_hair":
            # Back hair lags the head turn slightly (counter-rotation).
            local_angle = snapshot.hair_lag - snapshot.head_angle * self._gaze_hair_counter_scale
        elif layer.name == "skirt_hem":
            local_angle = snapshot.skirt_lag + breathe * 0.15 * 2.0

        transform = QTransform()
        transform.translate(ground_x, ground_y)
        transform.rotate(body_tilt)
        transform.translate(-ground_x, -ground_y)
        transform.translate(tx + extra_x, ty + extra_y)
        transform.rotate(local_angle)
        transform.scale(scale_x, scale_y)
        transform.translate(-px, -py)
        painter.setTransform(transform)
        painter.drawPixmap(0, 0, pixmap)
