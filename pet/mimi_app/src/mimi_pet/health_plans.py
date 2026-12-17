"""F08 温柔健康小卡：可配置的间歇提醒。

与已有一次性提醒的区别：重复计划、活跃时段、每日展示上限、今天关闭、执行记录。

设计边界（对应 docs/expansion/FEATURE-SPEC.md）：
* 默认全部关闭；用户显式开启才建立计划。
* 不存饮水量、生理指标、键鼠轨迹；只留最近 30 天的发生记录。
* 休眠醒来不补发一串：旧候选过期，每计划最多保留一条。
* 时钟回拨/前拨用 occurrence id 去重，不重复弹卡。

Qt-free。时间相关的计算全部走传入的 clock，便于测试。
"""

from __future__ import annotations

import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta

from .debug_log import dbg
from .expansion_store import JsonStore

SCHEMA_VERSION = 1
KINDS = ("water", "eyes", "stretch")
KIND_NAMES = {"water": "喝口水", "eyes": "看看远处", "stretch": "活动一下肩颈"}
INTERVAL_RANGE = (15, 180)
DAILY_CAP_RANGE = (1, 8)
SNOOZE_MINUTES = 10
MAX_SNOOZE = 2
HISTORY_DAYS = 30
#: 超过这个时长的候选说明电脑睡过/锁过屏，直接过期而不是补发。
STALE_AFTER_S = 60 * 60
#: 全局每日自动展示上限，跨计划合计。
GLOBAL_DAILY_CAP = 8

STATUS_SCHEDULED = "scheduled"
STATUS_DUE = "due"
STATUS_DEFERRED = "deferred"
STATUS_COMPLETED = "completed"
STATUS_DISMISSED = "dismissed"
STATUS_EXPIRED = "expired"


class HealthError(ValueError):
    """可以展示给用户的内容错误。"""


@dataclass
class Window:
    """一段活跃时段，分钟数从 0 点算；可跨午夜（start > end）。"""

    start_minute: int = 9 * 60
    end_minute: int = 18 * 60

    def contains(self, minute_of_day: int) -> bool:
        if self.start_minute == self.end_minute:
            return False
        if self.start_minute < self.end_minute:
            return self.start_minute <= minute_of_day < self.end_minute
        # 跨午夜
        return minute_of_day >= self.start_minute or minute_of_day < self.end_minute

    @property
    def label(self) -> str:
        return f"{self.start_minute // 60:02d}:{self.start_minute % 60:02d}–{self.end_minute // 60:02d}:{self.end_minute % 60:02d}"


@dataclass
class Plan:
    id: str
    kind: str = "water"
    enabled: bool = False
    interval_minutes: int = 60
    windows: list[Window] = field(default_factory=list)
    weekdays: list[int] = field(default_factory=lambda: [1, 2, 3, 4, 5])
    timezone: str = ""
    daily_display_cap: int = 4
    muted_until: float = 0.0
    last_fired_at: float = 0.0
    revision: int = 1

    @property
    def name(self) -> str:
        return KIND_NAMES.get(self.kind, self.kind)


@dataclass
class Occurrence:
    id: str
    plan_id: str
    local_date: str
    scheduled_at: float
    status: str = STATUS_SCHEDULED
    snooze_count: int = 0
    displayed_at: float = 0.0
    completed_at: float = 0.0


def _now() -> float:
    return time.time()


def _local(dt: float) -> datetime:
    return datetime.fromtimestamp(dt)


class HealthPlanner:
    """健康计划的调度与记录。

    ``due(now)`` 返回这一轮应该展示的卡片（0 或 1 条），由界面按 ID 去重。
    """

    def __init__(self, store: JsonStore | None = None, *, clock=_now) -> None:
        self.store = store or JsonStore.for_user_file(
            "health.json", schema_version=SCHEMA_VERSION, override_env="MIMI_HEALTH_PATH"
        )
        self.clock = clock
        self.plans: dict[str, Plan] = {}
        self.occurrences: dict[str, Occurrence] = {}
        self.error = ""
        self._pending: Occurrence | None = None
        self._scan_at = self._scan_until = 0.0
        self._load()

    # ------------------------------------------------------------ 持久化

    def _load(self) -> None:
        payload = self.store.load()
        self.error = self.store.error
        for raw in payload.get("plans", []):
            try:
                windows = [
                    Window(int(w.get("start_minute", 540)), int(w.get("end_minute", 1080)))
                    for w in raw.get("windows", [])
                ] or [Window()]
                plan = Plan(
                    id=str(raw["id"]),
                    kind=str(raw.get("kind", "water")),
                    enabled=bool(raw.get("enabled", False)),
                    interval_minutes=int(raw.get("interval_minutes", 60)),
                    windows=windows,
                    weekdays=[int(d) for d in raw.get("weekdays", [1, 2, 3, 4, 5])],
                    timezone=str(raw.get("timezone", "")),
                    daily_display_cap=int(raw.get("daily_display_cap", 4)),
                    muted_until=float(raw.get("muted_until", 0.0)),
                    last_fired_at=float(raw.get("last_fired_at", 0.0)),
                    revision=int(raw.get("revision", 1)),
                )
            except (KeyError, TypeError, ValueError) as exc:
                dbg(f"health plan rejected: {exc}")
                continue
            if plan.kind not in KINDS:
                plan.kind = "water"
            self.plans[plan.id] = plan

        for raw in payload.get("occurrences", []):
            try:
                occ = Occurrence(
                    id=str(raw["id"]),
                    plan_id=str(raw["plan_id"]),
                    local_date=str(raw["local_date"]),
                    scheduled_at=float(raw.get("scheduled_at", 0.0)),
                    status=str(raw.get("status", STATUS_SCHEDULED)),
                    snooze_count=int(raw.get("snooze_count", 0)),
                    displayed_at=float(raw.get("displayed_at", 0.0)),
                    completed_at=float(raw.get("completed_at", 0.0)),
                )
            except (KeyError, TypeError, ValueError) as exc:
                dbg(f"health occurrence rejected: {exc}")
                continue
            if occ.plan_id in self.plans:
                self.occurrences[occ.id] = occ
        self.prune(HISTORY_DAYS)
        self._waiting(self.clock())

    def _save(self) -> bool:
        self._scan_until = self._scan_at
        payload = {
            "plans": [
                {
                    **asdict(p),
                    "windows": [asdict(w) for w in p.windows],
                }
                for p in self.plans.values()
            ],
            "occurrences": [asdict(o) for o in self.occurrences.values()],
        }
        ok = self.store.save(payload)
        self.error = self.store.error
        if not ok and not self.error:
            self.error = "本次操作已生效，但保存失败，重启后可能丢失。"
        return ok

    # ------------------------------------------------------------ 计划管理

    def ensure_defaults(self) -> None:
        """补齐三种计划（默认关闭），让设置页有稳定条目可选。"""
        existing = {p.kind for p in self.plans.values()}
        added = False
        for kind in KINDS:
            if kind in existing:
                continue
            # 字典键必须和 Plan.id 是同一个值：两次 uuid4() 会让
            # plans.get(occurrence.plan_id) 永远查不到，进而丢掉动作选择
            # 和面板上的计划类型。
            plan_id = uuid.uuid4().hex[:8]
            self.plans[plan_id] = Plan(
                id=plan_id, kind=kind, enabled=False,
                windows=[Window()], weekdays=[1, 2, 3, 4, 5],
            )
            added = True
        if added:
            self._save()

    def plan_for(self, kind: str) -> Plan | None:
        return next((p for p in self.plans.values() if p.kind == kind), None)

    def configure(
        self,
        kind: str,
        *,
        enabled: bool | None = None,
        interval_minutes: int | None = None,
        windows: list[tuple[int, int]] | None = None,
        weekdays: list[int] | None = None,
        daily_display_cap: int | None = None,
    ) -> tuple[bool, str]:
        plan = self.plan_for(kind)
        if plan is None:
            return False, "没有找到这个计划。"
        # 全部校验通过再应用，避免后面的字段出错却改掉前面的间隔。
        updated = replace(plan, revision=plan.revision + 1)
        try:
            if interval_minutes is not None:
                low, high = INTERVAL_RANGE
                if not low <= int(interval_minutes) <= high:
                    return False, f"间隔请填 {low}–{high} 分钟。"
                updated.interval_minutes = int(interval_minutes)
            if daily_display_cap is not None:
                low, high = DAILY_CAP_RANGE
                if not low <= int(daily_display_cap) <= high:
                    return False, f"每日上限请填 {low}–{high} 次。"
                updated.daily_display_cap = int(daily_display_cap)
            if windows is not None:
                if not 1 <= len(windows) <= 2:
                    return False, "请选择一到两个时段。"
                updated.windows = []
                for start, end in windows:
                    if not (0 <= start < 1440 and 0 <= end < 1440) or int(start) == int(end):
                        return False, "时段须在一天之内，起止时间不能相同。"
                    updated.windows.append(Window(int(start), int(end)))
            if weekdays is not None:
                days = sorted({int(d) for d in weekdays})
                if not days or not 1 <= days[0] <= days[-1] <= 7:
                    return False, "请从周一到周日中至少选一天。"
                updated.weekdays = days
        except (TypeError, ValueError, OverflowError):
            return False, "请检查健康计划的间隔、上限和时段。"
        if enabled is not None:
            updated.enabled = bool(enabled)
        # 设置页每次都传 enabled。只修改间隔或上限时保留今天先关。
        if not updated.enabled or not plan.enabled:
            updated.muted_until = 0.0
        now = self.clock()
        previous_plan = vars(plan).copy()
        vars(plan).update(vars(updated))  # 保留 plan_for() 已经返回的对象引用。
        retired = self._cancel_invalid(updated, now)
        if not self._save():
            if previous_plan["enabled"] and not updated.enabled:
                return False, self.error  # 仍尊重本次关闭，运行期间不再打扰。
            vars(plan).update(previous_plan)
            for occ, previous in retired:
                occ.status = previous
            self.error = "健康计划保存失败，请检查文件权限后重试。"
            return False, self.error
        if not updated.enabled:
            return True, f"{plan.name}计划已关闭。"
        if updated.muted_until > now:
            return True, f"{plan.name}计划已更新，今天仍不提醒。"
        action = "更新" if previous_plan["enabled"] else "开启"
        return True, f"{plan.name}计划已{action}。"

    def mute_today(self, kind: str, *, occurrence_id: str | None = None) -> tuple[bool, str]:
        """设置页可按种类静音，小卡须同时校验点击的发生记录。"""
        plan = self.plan_for(kind)
        if plan is None:
            return False, "没有找到这个计划。"
        now = self.clock()
        if occurrence_id is not None:
            occ = self._active_card(occurrence_id, now)
            if occ is None or occ.plan_id != plan.id:
                return False, "这张提醒已经过期了。"
        tomorrow = (_local(now) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        plan.muted_until = tomorrow.timestamp()
        plan.revision += 1
        self._cancel_invalid(plan, now)
        return self._finish(f"{plan.name}今天先不提醒了。")

    # ------------------------------------------------------------ 调度

    def _in_window(self, plan: Plan, moment: datetime, *, since: datetime | None = None) -> bool:
        """跨午夜的时窗归开始日。延后或未处理的卡片不能带到另一时窗。"""
        minute = moment.hour * 60 + moment.minute
        for window in plan.windows:
            if not window.contains(minute):
                continue
            after_midnight = minute < window.start_minute
            start_day = moment - timedelta(days=int(after_midnight))
            if start_day.isoweekday() not in plan.weekdays:
                continue
            if since is not None:
                first = since.hour * 60 + since.minute
                if not window.contains(first) or (first < window.start_minute) != after_midnight:
                    continue
            return True
        return False

    def _counts(self, day: str) -> Counter[str]:
        # 每次重现有独立的发生记录。旧存档可能还没有写入 displayed_at。
        return Counter(
            o.plan_id for o in self.occurrences.values()
            if o.local_date == day and (
                o.displayed_at or o.status in (STATUS_DUE, STATUS_COMPLETED, STATUS_DISMISSED)
                or (o.status == STATUS_SCHEDULED and o.snooze_count)
            )
        )

    def _valid(self, plan: Plan, occ: Occurrence, now: float) -> bool:
        if not plan.enabled or now < plan.muted_until or now < occ.scheduled_at:
            return False
        if now - occ.scheduled_at > STALE_AFTER_S:
            return False
        moment = _local(now)
        return (occ.local_date == moment.date().isoformat()
                and self._in_window(plan, moment, since=_local(occ.scheduled_at)))

    def _cancel_invalid(self, plan: Plan, now: float) -> list[tuple[Occurrence, str]]:
        retired = []
        for occ in self.occurrences.values():
            if occ.plan_id != plan.id or occ.status not in (STATUS_DUE, STATUS_SCHEDULED, STATUS_DEFERRED):
                continue
            if not self._valid(plan, occ, now):
                retired.append((occ, occ.status))
                occ.status = STATUS_EXPIRED
        return retired

    def _pending_card(self, now: float) -> Occurrence | None:
        """主循环每帧都取当前卡，只检查这一张。过期后从现在重新计时。"""
        occ = self._pending
        if occ is None or occ.status != STATUS_DUE:
            return None
        plan = self.plans[occ.plan_id]
        if self._valid(plan, occ, now):
            return occ
        self._expire(occ, now)
        self._save()
        return None

    def _expire(self, occ: Occurrence, now: float) -> None:
        occ.status = STATUS_EXPIRED
        # 延后或待处理期间跨过了正常间隔时，也不要立即补出同一个计划的新卡。
        plan = self.plans[occ.plan_id]
        if now - plan.last_fired_at >= plan.interval_minutes * 60:
            plan.last_fired_at = now
            plan.revision += 1

    def _waiting(self, now: float) -> dict[str, Occurrence]:
        """兼容旧版可能遗留的多张待处理卡，以及基于 scheduled_at 的延后。"""
        snoozed = {}
        changed = False
        self._pending = None
        for occ in reversed(self.occurrences.values()):
            if occ.status not in (STATUS_DUE, STATUS_SCHEDULED, STATUS_DEFERRED):
                continue
            plan = self.plans[occ.plan_id]
            if not self._valid(plan, occ, now):
                self._expire(occ, now)
            elif occ.status == STATUS_DUE and self._pending is None:
                self._pending = occ
                continue
            elif occ.status == STATUS_SCHEDULED and occ.snooze_count and plan.id not in snoozed:
                snoozed[plan.id] = occ
                continue
            elif occ.status == STATUS_DEFERRED:
                continue
            else:
                occ.status = STATUS_EXPIRED
            changed = True
        if self._pending is not None and self._pending.plan_id in snoozed:
            snoozed.pop(self._pending.plan_id).status = STATUS_EXPIRED
            changed = True
        if changed:
            self._save()
        return snoozed

    #: 内部时钟连续调用时的最小扫描间隔。主循环 60Hz，但健康计划只需
    #: 秒级精度；每帧全表扫描在历史累积后会变成可观的浪费。
    SCAN_INTERVAL_S = 0.5

    def due(self, now: float | None = None) -> Occurrence | None:
        """返回当前卡，同一张反复轮询只计一次；显式传 now 时不节流。"""
        internal = now is None
        now = self.clock() if internal else now
        if internal and self._scan_at <= now < self._scan_until:
            return None
        pending = self._pending_card(now)
        if pending is not None:
            return pending

        snoozed = self._waiting(now)
        moment = _local(now)
        day = moment.date().isoformat()
        counts = self._counts(day)
        full = sum(counts.values()) >= GLOBAL_DAILY_CAP
        # 节流不能跳过时窗开始、午夜解除静音或延后到期。
        next_scan = min(now + self.SCAN_INTERVAL_S, (now // 60 + 1) * 60)
        changed = False
        candidates: list[tuple[bool, float, Plan]] = []
        for plan in self.plans.values():
            waiting = snoozed.get(plan.id)
            if full or counts[plan.id] >= plan.daily_display_cap:
                if waiting is not None:
                    waiting.status = STATUS_EXPIRED
                    changed = True
                continue
            if waiting is not None:
                wake = waiting.scheduled_at + SNOOZE_MINUTES * 60
                if now >= wake:
                    candidates.append((False, wake, plan))
                else:
                    next_scan = min(next_scan, wake)
                # 推迟中的计划不再生成普通候选，即使原间隔已到。
                continue
            if not plan.enabled or now < plan.muted_until or not self._in_window(plan, moment):
                continue
            last = plan.last_fired_at
            if last and now - last < plan.interval_minutes * 60:
                next_scan = min(next_scan, last + plan.interval_minutes * 60)
                continue
            # 长时间休眠后重新计时。阈值随间隔放大，避免误判正常提醒。
            if last and now - last > max(plan.interval_minutes * 120, STALE_AFTER_S):
                plan.last_fired_at = now
                plan.revision += 1
                changed = True
                continue
            candidates.append((True, last, plan))

        # 优先用户主动推迟的卡片。同一时刻只交付一张，独立 ID 让旧按钮失效。
        for _, _, plan in sorted(candidates, key=lambda item: item[:2]):
            occ_id = f"{plan.id}-{day}-{int(now // 60)}"
            if occ_id in self.occurrences:
                continue
            waiting = snoozed.get(plan.id)
            if waiting is not None:
                waiting.displayed_at = waiting.displayed_at or waiting.scheduled_at
                waiting.status = STATUS_EXPIRED
            self._pending = Occurrence(
                id=occ_id, plan_id=plan.id, local_date=day, scheduled_at=now,
                status=STATUS_DUE, displayed_at=now,
                snooze_count=waiting.snooze_count if waiting else 0,
            )
            self.occurrences[occ_id] = self._pending
            plan.last_fired_at = now
            plan.revision += 1
            self._save()
            return self._pending
        if changed:
            self._save()
        self._scan_at, self._scan_until = now, next_scan
        return None

    # ------------------------------------------------------------ 用户操作

    def _active_card(self, occurrence_id: str, now: float) -> Occurrence | None:
        occ = self._pending_card(now)
        return occ if occ is not None and occ.id == occurrence_id else None

    def _take_card(self, occurrence_id: str, now: float) -> Occurrence | None:
        occ = self._active_card(occurrence_id, now)
        if occ is not None:
            # 用户可能很晚才操作。按本次操作重新计时，避免下一帧又提醒。
            plan = self.plans[occ.plan_id]
            plan.last_fired_at = now
            plan.revision += 1
            occ.displayed_at = occ.displayed_at or now
            self._pending = None
        return occ

    def _finish(self, message: str) -> tuple[bool, str]:
        # 即使存储失败也允许本次关闭，避免只读环境下反复弹出同一张卡。
        if not self._save():
            return False, self.error
        return True, message

    def complete(self, occurrence_id: str) -> tuple[bool, str]:
        now = self.clock()
        occ = self._take_card(occurrence_id, now)
        if occ is None:
            return False, "这张提醒已经过期了。"
        occ.status = STATUS_COMPLETED
        occ.completed_at = now
        return self._finish(f"{self.plans[occ.plan_id].name}完成～")

    def snooze(self, occurrence_id: str) -> tuple[bool, str]:
        now = self.clock()
        occ = self._take_card(occurrence_id, now)
        if occ is None:
            return False, "这张提醒已经过期了。"
        plan = self.plans[occ.plan_id]
        target = _local(now + SNOOZE_MINUTES * 60)
        counts = self._counts(occ.local_date)
        occ.status = STATUS_EXPIRED
        if occ.snooze_count >= MAX_SNOOZE:
            return self._finish("已经推迟过两次了，这次先放过。")
        if counts[plan.id] >= plan.daily_display_cap or sum(counts.values()) >= GLOBAL_DAILY_CAP:
            return self._finish("今天的提醒次数已用完，这次先跳过。")
        if target.date().isoformat() != occ.local_date or not self._in_window(plan, target, since=_local(now)):
            return self._finish("推迟后超出今天的提醒时段，这次先跳过。")
        occ.status = STATUS_SCHEDULED
        # 沿用 v1 的 scheduled_at + 10 分钟约定，但每次都从点击时刻算。
        occ.scheduled_at = now
        occ.snooze_count += 1
        return self._finish(f"好，{SNOOZE_MINUTES} 分钟后再提醒你。")

    def dismiss(self, occurrence_id: str) -> tuple[bool, str]:
        now = self.clock()
        occ = self._take_card(occurrence_id, now)
        if occ is None:
            return False, "这张提醒已经过期了。"
        occ.status = STATUS_DISMISSED
        return self._finish("好，这次跳过。")

    # ------------------------------------------------------------ 维护

    def prune(self, days: int = HISTORY_DAYS) -> int:
        """丢掉过期的历史发生记录。"""
        cutoff = (_local(self.clock()) - timedelta(days=days)).date().isoformat()
        stale = [
            oid for oid, occ in self.occurrences.items()
            if occ.local_date < cutoff
        ]
        for oid in stale:
            del self.occurrences[oid]
        if stale:
            self._save()
        return len(stale)

    def summary(self) -> dict:
        now = self.clock()
        pending = self._pending_card(now)
        counts = self._counts(_local(now).date().isoformat())
        items = []
        for plan in self.plans.values():
            items.append({
                "kind": plan.kind,
                "name": plan.name,
                "enabled": plan.enabled,
                "interval_minutes": plan.interval_minutes,
                "windows": [w.label for w in plan.windows],
                "weekdays": list(plan.weekdays),
                "daily_cap": plan.daily_display_cap,
                "used_today": counts[plan.id],
                "muted": now < plan.muted_until,
            })
        return {
            "plans": items,
            "pending": None if pending is None else {
                "id": pending.id,
                "kind": self.plans[pending.plan_id].kind,
            },
        }
