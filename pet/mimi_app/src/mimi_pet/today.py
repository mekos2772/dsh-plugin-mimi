"""本地今日清单和显式 AI 草稿。只组合用户选择的记录。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re


@dataclass(frozen=True)
class Entry:
    kind: str
    key: str
    label: str
    detail: str
    action: str
    step_id: str = ""
    overdue: bool = False


def agenda(hub, service) -> list[Entry]:
    today = datetime.fromtimestamp(service.wall_clock()).date()
    due, later = [], []
    for item in service.active_reminders:
        stamp = datetime.fromtimestamp(item.due_at)
        overdue = item.status == "due"
        if not overdue and stamp.date() != today:
            continue
        prefix = "到期" if overdue else "提醒"
        time = stamp.strftime("%H:%M" if stamp.date() == today else "%m/%d %H:%M")
        (due if overdue else later).append(Entry(
            "reminder", item.id, f"{prefix}  {time}   {item.text}", item.text, "完成提醒", overdue=overdue,
        ))
    tasks = []
    for task in hub.tasks.open_tasks():
        step = task.current_step
        if step is None:
            continue
        active = task.status == "active"
        title = "进行中" if active else "待办"
        details = [s.text for s in task.steps if s.status == "pending"]
        tasks.append(Entry(
            "task", task.id, f"{title}  {task.progress_text}   {task.title}",
            task.title + "\n" + "\n".join(details), "完成这一步" if active else "接着做",
            step.id if active else "",
        ))
    notes = [Entry("note", n.id, f"便签   {n.title}", n.body, "编辑便签")
             for n in hub.notes.list()[:5]]
    return due + tasks + later + notes


def plan_draft(entries: list[Entry]) -> str:
    items = [entry for entry in entries if entry.kind != "note"]
    if not items:
        return "我今天想完成以下事情，请帮我排出轻重缓急，留出休息时间。\n"
    return ("请只给出今天的建议顺序和第一步，不要执行操作。以下是待办与提醒资料。\n"
            + "\n".join(f"- {entry.label}" for entry in items))


def work_draft(entry: Entry) -> str:
    goal = "提炼要点" if entry.kind == "note" else "建议下一步"
    return (f"请根据以下资料{goal}，最多列三条，每行一条。只提供建议，不执行操作。\n\n"
            + entry.detail)


def task_draft(text: str) -> tuple[str, list[str]]:
    """生成可编辑的三步草稿，永远不直接勾选或写入任务。"""
    parts = [re.sub(r"^\s*(?:[-•*]+|\d+[.、)）])\s*", "", s).strip() for s in text.splitlines()]
    parts = [s for s in parts if s]
    if not parts:
        return "", []
    return parts[0][:80], [s[:160] for s in parts[:3]]
