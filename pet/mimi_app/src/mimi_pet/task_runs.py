"""F02 三步任务陪跑：用户自己拆步骤，Mimi 只陪当前一步。

设计边界（对应 docs/expansion/FEATURE-SPEC.md）：
* 最多 3 步，不自动拆解、不自动判定完成、不推断用户在做什么。
* 同时只允许一个 active 任务；其余进 queued/paused。
* 完成事件用 operation_id 去重：连点、重试、重启都不会重复播动画。
* 取消不扣好感、不播负面反馈。

Qt-free。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field, replace

from .debug_log import dbg
from .expansion_store import JsonStore

SCHEMA_VERSION = 1
MAX_STEPS = 3
TITLE_LIMIT = 80
STEP_LIMIT = 160
OPEN_TASK_LIMIT = 20

STATUS_DRAFT = "draft"
STATUS_QUEUED = "queued"
STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"
STATUS_COMPLETED = "completed"
STATUS_CANCELLED = "cancelled"

STEP_PENDING = "pending"
STEP_DONE = "done"

EVENT_STEP_DONE = "task.step.completed"
EVENT_TASK_DONE = "task.run.completed"


class TaskError(ValueError):
    """可以直接展示给用户的内容错误。"""


@dataclass
class Step:
    id: str
    text: str
    status: str = STEP_PENDING
    completed_at: float = 0.0


@dataclass
class TaskRun:
    id: str
    title: str
    steps: list[Step] = field(default_factory=list)
    status: str = STATUS_DRAFT
    source_note_id: str = ""
    focus_session_id: str = ""
    revision: int = 1
    created_at: float = 0.0
    updated_at: float = 0.0
    #: 已消费的完成事件，防止重启后重播动画
    emitted_events: list[str] = field(default_factory=list)

    @property
    def current_step(self) -> Step | None:
        for step in self.steps:
            if step.status == STEP_PENDING:
                return step
        return None

    @property
    def last_done_step(self) -> Step | None:
        done = (step for step in reversed(self.steps) if step.status == STEP_DONE)
        return max(done, key=lambda step: step.completed_at, default=None)

    @property
    def done_count(self) -> int:
        return sum(1 for s in self.steps if s.status == STEP_DONE)

    @property
    def progress_text(self) -> str:
        return f"{self.done_count}/{len(self.steps)}"

    @property
    def is_open(self) -> bool:
        return self.status in (STATUS_DRAFT, STATUS_QUEUED, STATUS_ACTIVE, STATUS_PAUSED)


def _now() -> float:
    return time.time()


def _clean(text: str, *, limit: int, what: str) -> str:
    value = (text or "").strip()
    if not value:
        raise TaskError(f"{what}不能为空。")
    if len(value) > limit:
        raise TaskError(f"{what}最多 {limit} 个字。")
    return value


class TaskBoard:
    """任务集合与当前聚焦任务。"""

    def __init__(self, store: JsonStore | None = None, *, clock=_now) -> None:
        self.store = store or JsonStore.for_user_file(
            "task_runs.json", schema_version=SCHEMA_VERSION, override_env="MIMI_TASKS_PATH"
        )
        self.clock = clock
        self.tasks: dict[str, TaskRun] = {}
        self.version = 0
        self._counts_version = -1
        self._counts = (0, 0)
        self.active_id = ""
        self.error = ""
        self._load()

    # ------------------------------------------------------------ 持久化

    def _load(self) -> None:
        payload = self.store.load()
        self.error = self.store.error
        for raw in payload.get("tasks", []):
            try:
                steps = [
                    Step(
                        id=str(s["id"]),
                        text=str(s["text"]),
                        status=str(s.get("status", STEP_PENDING)),
                        completed_at=float(s.get("completed_at", 0.0)),
                    )
                    for s in raw.get("steps", [])
                ]
                task = TaskRun(
                    id=str(raw["id"]),
                    title=str(raw["title"]),
                    steps=steps,
                    status=str(raw.get("status", STATUS_DRAFT)),
                    source_note_id=str(raw.get("source_note_id", "")),
                    focus_session_id=str(raw.get("focus_session_id", "")),
                    revision=int(raw.get("revision", 1)),
                    created_at=float(raw.get("created_at", 0.0)),
                    updated_at=float(raw.get("updated_at", 0.0)),
                    emitted_events=list(raw.get("emitted_events", [])),
                )
            except (KeyError, TypeError, ValueError) as exc:
                dbg(f"task entry rejected: {exc}")
                continue
            if not task.steps or len(task.steps) > MAX_STEPS:
                dbg(f"task {task.id}: step count out of range; skipped")
                continue
            self.tasks[task.id] = task
        active = str(payload.get("active_id", ""))
        for task in self.tasks.values():
            if task.status == STATUS_ACTIVE:
                if task.id == active:
                    self.active_id = active
                else:
                    task.status = STATUS_PAUSED

    def _commit(self, *updates: TaskRun, active_id: str | None = None) -> bool:
        """同一次写入提交任务及其活动指针；失败时不改变当前进度。"""
        current_id = self.active_id if active_id is None else active_id
        pending = self.tasks.copy()
        pending.update((task.id, task) for task in updates)
        payload = {"active_id": current_id, "tasks": [asdict(t) for t in pending.values()]}
        if not self.store.save(payload):
            self.error = "任务保存失败，请检查文件权限或磁盘空间后重试。"
            return False
        self.error = ""
        self.version += 1
        self.active_id = current_id
        for task in updates:
            if task.id in self.tasks:
                vars(self.tasks[task.id]).update(vars(task))
            else:
                self.tasks[task.id] = task
        return True

    def _changed(self, task: TaskRun, **changes) -> TaskRun:
        return replace(task, updated_at=self.clock(), revision=task.revision + 1, **changes)

    # ------------------------------------------------------------ 查询

    def get(self, task_id: str) -> TaskRun | None:
        return self.tasks.get(task_id)

    def active(self) -> TaskRun | None:
        return self.tasks.get(self.active_id) if self.active_id else None

    def _status_counts(self) -> tuple[int, int]:
        # 避免为计数排序全部历史。只缓存整数，当前任务和步骤始终从活对象读取。
        if self._counts_version == self.version:
            return self._counts
        opened = completed = 0
        for task in self.tasks.values():
            if task.is_open:
                opened += 1
            elif task.status == STATUS_COMPLETED:
                completed += 1
        self._counts = (opened, completed)
        self._counts_version = self.version
        return self._counts

    def open_count(self) -> int:
        return self._status_counts()[0]

    def open_tasks(self) -> list[TaskRun]:
        return sorted(
            (t for t in self.tasks.values() if t.is_open),
            key=lambda t: (t.status != STATUS_ACTIVE, -t.updated_at),
        )

    def completed(self, *, limit: int = 20) -> list[TaskRun]:
        return self.history(STATUS_COMPLETED)[:limit]

    def history(self, status: str) -> list[TaskRun]:
        return sorted((t for t in self.tasks.values() if t.status == status),
                      key=lambda t: -t.updated_at)

    # ------------------------------------------------------------ 创建

    def create(
        self,
        title: str,
        steps: list[str],
        *,
        source_note_id: str = "",
        start: bool = True,
    ) -> tuple[TaskRun | None, str]:
        clean_title = _clean(title, limit=TITLE_LIMIT, what="任务标题")
        if not steps:
            raise TaskError("至少写一步再开始。")
        if len(steps) > MAX_STEPS:
            raise TaskError(f"最多拆成 {MAX_STEPS} 步。")
        clean_steps = [_clean(s, limit=STEP_LIMIT, what="步骤") for s in steps]
        if self.open_count() >= OPEN_TASK_LIMIT:
            return None, f"还没结束的任务有 {OPEN_TASK_LIMIT} 个，先完成或取消一些吧。"

        now = self.clock()
        task = TaskRun(
            id=uuid.uuid4().hex[:12],
            title=clean_title,
            steps=[Step(id=uuid.uuid4().hex[:8], text=s) for s in clean_steps],
            status=STATUS_QUEUED,
            source_note_id=source_note_id,
            created_at=now,
            updated_at=now,
        )
        if start:
            ok, message = self._activate(task)
            return (self.tasks[task.id] if ok else None), message
        if not self._commit(task):
            return None, self.error
        return task, "记下了。"

    # ------------------------------------------------------------ 状态流转

    def activate(self, task_id: str) -> tuple[bool, str]:
        task = self.tasks.get(task_id)
        if task is None:
            return False, "没有找到这个任务。"
        if not task.is_open:
            return False, "这个任务已经结束了。"
        return self._activate(task)

    def _activate(self, task: TaskRun) -> tuple[bool, str]:
        current = self.active()
        updates = [self._changed(task, status=STATUS_ACTIVE)]
        if current is not None and current.id != task.id:
            updates.append(self._changed(current, status=STATUS_PAUSED))
        step = task.current_step
        if step is None:
            return False, "没有待完成的步骤。"
        if not self._commit(*updates, active_id=task.id):
            return False, self.error
        return True, f"现在只做这一步：{step.text}"

    def pause(self, task_id: str) -> tuple[bool, str]:
        task = self.tasks.get(task_id)
        if task is None:
            return False, "没有找到这个任务。"
        if task.status != STATUS_ACTIVE:
            return False, "这个任务当前不在进行中。"
        if not self._commit(self._changed(task, status=STATUS_PAUSED), active_id=""):
            return False, self.error
        return True, "先停在这儿，回来接着做。"

    def complete_step(self, task_id: str, step_id: str = "") -> tuple[bool, dict]:
        """勾掉一步。返回 (ok, payload)，payload 带是否需要播动画。

        连点同一个步骤只会生效一次：第二次会看到状态已是 done 并直接返回。
        """
        task = self.tasks.get(task_id)
        if task is None:
            return False, {"message": "没有找到这个任务。"}
        step = task.current_step
        if step_id:
            match = next((s for s in task.steps if s.id == step_id), None)
            if match is None:
                return False, {"message": "没有找到这一步。"}
            step = match
        if step is None:
            return False, {"message": "这个任务没有待完成的步骤了。"}
        if step.status == STEP_DONE:
            return True, {"message": "这一步已经完成过了。", "already": True}

        if task.id != self.active_id or task.status != STATUS_ACTIVE:
            return False, {"message": "请先在任务列表里接着做这件事。"}
        if step is not task.current_step:
            return False, {"message": "请按顺序完成当前步骤。"}

        done = replace(step, status=STEP_DONE, completed_at=self.clock())
        updated = self._changed(task, steps=[done if s is step else s for s in task.steps])
        finished = updated.current_step is None
        if finished:
            updated.status = STATUS_COMPLETED
            event = EVENT_TASK_DONE
            message = f"「{task.title}」全部完成。"
        else:
            event = EVENT_STEP_DONE
            message = f"完成一步，接下来：{updated.current_step.text}"
        key = f"{task.id}:{event}:{updated.revision}"
        updated.emitted_events = [*task.emitted_events, key]
        if not self._commit(updated, active_id="" if finished else task.id):
            return False, {"message": self.error}
        return True, {
            "message": message,
            "event": event,
            "event_key": key,
            "finished": finished,
            "task_id": task.id,
            "step_id": step.id,
        }

    def undo_step(self, task_id: str) -> tuple[bool, str]:
        """撤销最近完成的一步；不扣分、不播负面动作。"""
        task = self.tasks.get(task_id)
        if task is None:
            return False, "没有找到这个任务。"
        last = task.last_done_step
        if last is None:
            return False, "还没有已完成步骤可以撤销。"
        if task.status == STATUS_CANCELLED:
            return False, "请先恢复已取消的任务。"
        if not task.is_open and self.open_count() >= OPEN_TASK_LIMIT:
            return False, "任务列表已满，请先完成或取消一个任务。"
        pending = replace(last, status=STEP_PENDING, completed_at=0.0)
        active_id = self.active_id or task.id
        updated = self._changed(
            task, steps=[pending if s is last else s for s in task.steps],
            status=STATUS_ACTIVE if active_id == task.id else STATUS_PAUSED,
        )
        if not self._commit(updated, active_id=active_id):
            return False, self.error
        return True, f"已撤销「{last.text}」，可以重做。"

    def cancel(self, task_id: str) -> tuple[bool, str]:
        task = self.tasks.get(task_id)
        if task is None or not task.is_open:
            return False, "这个任务已经结束了。"
        active = "" if self.active_id == task_id else self.active_id
        if not self._commit(self._changed(task, status=STATUS_CANCELLED), active_id=active):
            return False, self.error
        return True, "已取消，可在「已取消」中恢复。"

    def reopen(self, task_id: str) -> tuple[bool, str]:
        task = self.tasks.get(task_id)
        if task is None:
            return False, "没有找到这个任务。"
        if task.status == STATUS_COMPLETED:
            return self.undo_step(task_id)
        if task.status != STATUS_CANCELLED:
            return False, "这个任务还在。"
        if self.open_count() >= OPEN_TASK_LIMIT:
            return False, "任务列表已满，请先完成或取消一个任务。"
        if not self._commit(self._changed(task, status=STATUS_PAUSED)):
            return False, self.error
        return True, "已恢复，在「未完成」中点接着做。"

    def attach_focus(self, task_id: str, focus_session_id: str) -> None:
        task = self.tasks.get(task_id)
        if task is not None:
            self._commit(self._changed(task, focus_session_id=focus_session_id))

    # ------------------------------------------------------------ 摘要

    def summary(self) -> dict:
        opened, completed = self._status_counts()
        active = self.active()
        current = active.current_step if active else None
        return {
            "active": None if active is None else {
                "id": active.id,
                "title": active.title,
                "progress": active.progress_text,
                "current": current.text if current else "",
                "steps": [
                    {"id": s.id, "text": s.text, "done": s.status == STEP_DONE}
                    for s in active.steps
                ],
            },
            "open_count": opened,
            "completed_count": min(completed, 1000),  # 保持原有摘要上限
        }
