"""桌宠卡片与领域服务之间的协调。输入由卡片保留，服务确认成功后才关闭。"""

from pathlib import Path

from PySide6.QtWidgets import QFileDialog

from .expansion_cards import (
    HealthCard, HealthSettingsCard, NoteCard, NoteEditorCard, NotesCard,
    TaskCard, TaskListCard, WrapupCard,
)
from .expansion_store import user_data_root
from .notes import STATE_ACTIVE, STATE_ARCHIVED


class CardController:
    def __init__(self, window, hub, notify):
        self.hub = hub
        self.notify = notify
        self.note = NoteCard(window)
        self.editor = NoteEditorCard(window)
        self.notes = NotesCard(window)
        self.task = TaskCard(window)
        self.tasks = TaskListCard(window)
        self.wrapup = WrapupCard(window)
        self.health = HealthCard(window)
        self.settings = HealthSettingsCard(window)
        self._notes_version = self._tasks_version = -1

        window.feature_requested.connect(self.open)
        self.note.submitted.connect(self.add_note)
        self.editor.saved.connect(self.save_note)
        self.editor.save_copy.connect(self.save_copy)
        self.notes.new_note.connect(self.note.open_card)
        self.notes.refresh_requested.connect(self.refresh_notes)
        self.notes.open_note.connect(self.edit_note)
        self.notes.archive_note.connect(lambda nid, value: self.note_result(hub.notes.archive(nid, value)))
        self.notes.trash_note.connect(lambda nid: self.note_result(hub.notes.delete(nid)))
        self.notes.restore_note.connect(lambda nid: self.note_result(hub.notes.restore(nid)))
        self.notes.purge_note.connect(self.purge_note)
        self.notes.export_requested.connect(self.export_notes)
        self.task.submitted.connect(self.add_task)
        self.tasks.new_task.connect(self.task.open_card)
        self.tasks.refresh_requested.connect(self.refresh_tasks)
        self.tasks.task_action.connect(self.task_action)
        self.wrapup.submitted.connect(self.finish_day)
        self.settings.saved.connect(self.save_plan)
        self.health.response.connect(self.respond)

    def open(self, kind):
        if kind == "note":
            self.note.open_card()
        elif kind == "notes_list":
            self.refresh_notes()
            self.notes.show_centered()
            self.notes.query.setFocus()
        elif kind == "task_new":
            self.task.open_card()
        elif kind == "task_list":
            self.refresh_tasks()
            self.tasks.show_centered()
        elif kind == "wrapup":
            _, step = self.hub.wrapups.pending_next_step()
            self.wrapup.open_card(next_step=step)
        elif kind == "health_settings":
            plans = self.hub.health.summary()["plans"]
            for item in plans:
                plan = self.hub.health.plan_for(item["kind"])
                item["windows"] = [(w.start_minute, w.end_minute) for w in plan.windows]
            self.settings.open_card(plans)

    def refresh_visible(self):
        # 菜单、面板也能写入记录。仅在实际变更后重建可见列表。
        if self.notes.isVisible() and self.hub.notes.version != self._notes_version:
            self.refresh_notes()
        if self.tasks.isVisible() and self.hub.tasks.version != self._tasks_version:
            self.refresh_tasks()

    def add_note(self, body, tags):
        ok, message, _ = self.hub.add_note(body, tags=tags)
        if not ok:
            self.note.status.setText(message)
            return
        self.note.finish()
        self.notify(message)
        self.refresh_visible()

    def refresh_notes(self):
        book = self.hub.notes
        section = self.notes.section
        query = self.notes.query.text().strip().casefold()
        if section == "all":
            records = book.list(status=STATE_ACTIVE) + book.list(status=STATE_ARCHIVED)
            records.sort(key=lambda note: (not note.pinned, -note.updated_at))
        else:
            records = book.list(status=section)
        entries = []
        for note in records:
            tags = " ".join("#" + tag for tag in note.tags)
            if query and query not in f"{note.body} {tags}".casefold():
                continue
            archived = note.status == STATE_ARCHIVED
            label = ("[归档] " if archived and section == "all" else "") + note.title
            detail = " · ".join(part for part in (note.excerpt or note.title, tags) if part)
            entries.append((label, {"id": note.id, "title": note.title, "archived": archived, "detail": detail}))
        empty = {"all": "还没有便签，点「记一条」开始。", "archived": "没有归档便签。", "trashed": "回收站是空的。"}
        self.notes.fill(entries, "没有匹配的便签。" if query else empty[section])
        self._notes_version = book.version

    def edit_note(self, nid):
        note = self.hub.notes.get(nid)
        if note and note.status != "trashed":
            self.editor.open_note(note)

    def save_note(self, nid, body, tags, revision):
        ok, message = self.hub.notes.update(nid, body=body, tags=tags, expected_revision=revision)
        if not ok:
            self.editor.meta.setText(message)
            self.editor.copy_button.show()
            return
        self.editor.finish()
        self.note_result((ok, message))

    def save_copy(self, body, tags):
        ok, message, _ = self.hub.add_note(body, tags=tags)
        if not ok:
            self.editor.meta.setText(message)
            return
        self.editor.finish()
        self.note_result((True, "已另存为新便签。"))

    def purge_note(self, nid):
        result = self.hub.notes.purge(nid)
        if result[0]:
            self.editor.forget(nid)
        self.note_result(result)

    def note_result(self, result):
        ok, message = result
        if ok:
            self.refresh_visible()
        self.notes.feedback(message)
        self.notify(message)

    def export_notes(self):
        path, _ = QFileDialog.getSaveFileName(
            self.notes, "导出全部便签", str(user_data_root() / "notes-export.md"), "Markdown (*.md)",
        )
        if path:
            self.note_result(self.hub.notes.write_export(Path(path)))

    def add_task(self, title, steps):
        ok, message, _ = self.hub.start_task(title, steps)
        if not ok:
            self.task.status.setText(message)
            return
        self.task.finish()
        self.hub.request_animation("think_pencil", source="task")
        self.tasks.tabs.setCurrentIndex(0)
        self.refresh_visible()
        self.notify(message)

    def refresh_tasks(self):
        board = self.hub.tasks
        section = self.tasks.section
        labels = {"active": "进行中", "paused": "暂停", "queued": "待开始", "draft": "草稿"}
        records = board.open_tasks() if section == "open" else board.history(section)
        entries = []
        for task in records:
            step = task.current_step
            prefix = f"[{labels[task.status]}] " if section == "open" else ""
            detail = "当前步骤 · " + step.text if step else "已完成 · " + " / ".join(s.text for s in task.steps)
            entries.append((f"{prefix}{task.progress_text}  {task.title}", {
                "id": task.id, "step_id": step.id if step else "", "detail": detail,
                "status": task.status, "done": task.done_count,
            }))
        empty = {"open": "没有未完成的任务。", "completed": "还没有已完成的任务。", "cancelled": "没有已取消的任务。"}
        self.tasks.fill(entries, empty[section])
        self._tasks_version = board.version

    def task_action(self, op, tid, step_id):
        board = self.hub.tasks
        if op == "complete":
            ok, message = self.hub.complete_task_step(tid, step_id)
        elif op == "undo":
            ok, message = self.hub.undo_task_step(tid)
        else:
            action = {"activate": board.activate, "pause": board.pause,
                      "cancel": board.cancel, "reopen": board.reopen}[op]
            ok, message = action(tid)
        if ok and self.tasks.section != "open":
            self.tasks.tabs.setCurrentIndex(0)
        self.refresh_visible()
        self.tasks.feedback(message)
        self.notify(message)

    def finish_day(self, next_step, scene_choice):
        task = self.hub.tasks.active() if self.wrapup.keep_tasks.isChecked() else None
        notes = self.hub.notes.list()[:2]
        ok, message, _ = self.hub.finish_day(
            task_ids=[task.id] if task else [],
            title_snapshots=([task.title] if task else []) + [n.title for n in notes],
            note_ids=[n.id for n in notes], next_step=next_step, scene_choice=scene_choice,
        )
        if not ok:
            self.wrapup.status.setText(message)
            return
        self.wrapup.next_step.setModified(False)
        self.wrapup.status.clear()
        self.wrapup.accept()
        self.notify(message)

    def save_plan(self, kind, enabled, interval, cap, weekdays, windows):
        ok, message = self.hub.health.configure(
            kind, enabled=enabled, interval_minutes=interval, daily_display_cap=cap,
            weekdays=weekdays, windows=windows,
        )
        if not ok:
            self.settings.status.setText(message)
            return
        self.settings.accept()
        self.notify(message)

    def respond(self, action, oid, kind):
        planner = self.hub.health
        if action == "mute":
            ok, message = planner.mute_today(kind, occurrence_id=oid)
        else:
            handler = {"done": self.hub.complete_health, "snooze": planner.snooze,
                       "dismiss": planner.dismiss}[action]
            ok, message = handler(oid)
        if not ok or action != "dismiss":
            self.notify(message)

    def check_health(self, allowed):
        if not allowed:
            # 不生成会占用每日配额的新提醒，也不重复抢焦点。
            if self.health.occurrence_id:
                self.health.show_due(None)
            return
        due = self.hub.health_due()
        if due is None:
            if self.health.occurrence_id:
                self.health.show_due(None)
            return
        plan = self.hub.health.plans[due.plan_id]
        self.health.show_due({"id": due.id, "kind": plan.kind, "name": plan.name})

    def editing(self):
        return any(card.isVisible() for card in (self.note, self.editor, self.task, self.wrapup, self.settings))
