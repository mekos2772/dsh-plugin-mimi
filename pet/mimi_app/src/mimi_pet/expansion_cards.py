"""功能卡片的 Qt 界面：便签、三步任务、下班收尾、健康卡。

单独一个模块而不是塞进 qt_window：这些卡片有输入框、多行文本和按钮组，
和桌宠窗口的生命周期完全不同，混在一起会让右键菜单那部分越来越难维护。

约定：
* 卡片只是编辑器，不持有业务状态；提交都交给 ExpansionHub。
* 中文输入法安全：用 QLineEdit / QPlainTextEdit 的原生行为，Enter 不拦截
  组合输入；提交用按钮或 Ctrl+Enter。
* 关闭卡片不丢已输入内容：草稿留在控件里，重新打开还在。
"""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QListWidget, QListWidgetItem,
    QMessageBox, QTabBar, QTimeEdit,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

CARD_QSS = """
QDialog { background: #ffffff; }
QLabel { color: #262a38; font-size: 13px; }
QLabel#hint { color: #788499; font-size: 11px; }
QTabBar::tab { padding: 6px 10px; color: #4a5266; background: #eef1f7; }
QTabBar::tab:selected { background: #5d81df; color: white; }
QListWidget::item { padding: 6px; }
QListWidget::item:selected { background: #dfe8ff; color: #27488a; }
QPushButton#day { background: #eef1f7; color: #4a5266; padding: 5px 6px; }
QPushButton#day:checked { background: #5d81df; color: white; }
QCheckBox, QComboBox, QSpinBox, QTimeEdit { color: #262a38; background: white; }
QLineEdit, QPlainTextEdit, QListWidget {
    background: #f7f8fb; border: 1px solid #d9dee9; border-radius: 6px;
    padding: 6px; color: #262a38; font-size: 13px;
}
QPushButton {
    background: #5d81df; color: #ffffff; border: none; border-radius: 6px;
    padding: 6px 14px; font-size: 13px;
}
QPushButton#secondary { background: #eef1f7; color: #4a5266; }
QPushButton:disabled { background: #dfe3ec; color: #9aa3b5; }
"""


class _Card(QDialog):
    """卡片基类：无边框、置顶、居中偏下、Esc 关闭。"""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setStyleSheet(CARD_QSS)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Dialog
        )
        self.setModal(False)
        self.setMinimumWidth(340)
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(14, 12, 14, 12)
        self._root.setSpacing(8)
        heading = QLabel(title)
        heading.setStyleSheet("font-size: 15px; font-weight: 600;")
        self._root.addWidget(heading)

    def add_hint(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("hint")
        label.setWordWrap(True)
        self._root.addWidget(label)
        return label

    def add_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self._root.addLayout(row)
        return row

    def show_centered(self) -> None:
        self.adjustSize()
        parent = self.parentWidget()
        screen = QGuiApplication.screenAt(parent.frameGeometry().center()) if parent else None
        screen = screen or self.screen() or QGuiApplication.primaryScreen()
        if screen:
            area = screen.availableGeometry()
            self.resize(min(self.width(), area.width()), min(self.height(), area.height()))
            self.move(area.x() + (area.width() - self.width()) // 2,
                      area.y() + int((area.height() - self.height()) * 0.62))
        self.show()
        self.raise_()
        self.activateWindow()


class NoteCard(_Card):
    """F01 快速记一条。"""

    submitted = Signal(str, list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("记一下", parent)
        self.body = QPlainTextEdit()
        self.body.setPlaceholderText("先记下来，稍后再整理。Ctrl+Enter 保存。")
        self.body.setFixedHeight(110)
        self.body.setTabChangesFocus(True)
        self._root.addWidget(self.body)

        self.tags = QLineEdit()
        self.tags.setPlaceholderText("标签，逗号分隔（可留空）")
        self._root.addWidget(self.tags)

        self.status = self.add_hint("")
        row = self.add_row()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondary")
        cancel.clicked.connect(self.close)
        row.addWidget(cancel)
        save = QPushButton("记下")
        save.setDefault(True)
        save.clicked.connect(self._submit)
        row.addWidget(save)

    def _submit(self) -> None:
        text = self.body.toPlainText().strip()
        if not text:
            self.status.setText("内容不能为空。")
            return
        raw = self.tags.text().strip()
        tags = [t.strip() for t in raw.replace("，", ",").split(",") if t.strip()]
        self.submitted.emit(text, tags)

    def finish(self) -> None:
        self.body.clear()
        self.tags.clear()
        self.status.setText("")
        self.close()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self._submit()
            return
        super().keyPressEvent(event)

    def open_card(self) -> None:
        self.show_centered()
        self.body.setFocus()


class TaskCard(_Card):
    """F02 把一个任务拆成最多三步。"""

    submitted = Signal(str, list)

    STEPS = 3

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("陪我做件事", parent)
        self.add_hint("最多三步。开始后只显示当前一步，完成由你自己打勾。")
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("要做的事，例如：把扩展文档写完")
        self._root.addWidget(self.title_edit)

        self.step_edits: list[QLineEdit] = []
        for index in range(self.STEPS):
            edit = QLineEdit()
            edit.setPlaceholderText(f"第 {index + 1} 步" + ("（可留空）" if index else ""))
            self._root.addWidget(edit)
            self.step_edits.append(edit)

        self.status = self.add_hint("")
        row = self.add_row()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondary")
        cancel.clicked.connect(self.close)
        row.addWidget(cancel)
        start = QPushButton("开始陪我做")
        start.setDefault(True)
        start.clicked.connect(self._submit)
        row.addWidget(start)

    def _submit(self) -> None:
        title = self.title_edit.text().strip()
        steps = [e.text().strip() for e in self.step_edits if e.text().strip()]
        if not title:
            self.status.setText("先写一句要做的事。")
            return
        if not steps:
            self.status.setText("至少写一步。")
            return
        self.submitted.emit(title, steps)

    def finish(self) -> None:
        self.title_edit.clear()
        for edit in self.step_edits:
            edit.clear()
        self.status.setText("")
        self.close()

    def open_card(self, *, title: str = "", step: str = "") -> None:
        if title:
            self.title_edit.setText(title)
        if step:
            self.step_edits[0].setText(step)
        self.show_centered()
        (self.step_edits[0] if title else self.title_edit).setFocus()


class WrapupCard(_Card):
    """F03 下班收尾：留下什么、明天第一步、小空间。"""

    submitted = Signal(str, str)   # (next_step, scene_choice)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("今天到这里", parent)
        self.add_hint("按你想要的方式结束。不关电脑，也不取消还在跑的任务。")

        self.next_step = QLineEdit()
        self.next_step.setPlaceholderText("明天第一步（可留空）")
        self._root.addWidget(self.next_step)

        self.scene = QComboBox()
        self.scene.addItem("小空间保持原样", "keep")
        self.scene.addItem("把小空间收起来", "hide")
        self.scene.addItem("只关掉小灯", "lamp_off")
        self._root.addWidget(self.scene)

        self.keep_tasks = QCheckBox("在收尾记录中附上当前任务")
        self.keep_tasks.setChecked(True)
        self._root.addWidget(self.keep_tasks)

        self.status = self.add_hint("")
        row = self.add_row()
        row.addStretch(1)
        cancel = QPushButton("再想想")
        cancel.setObjectName("secondary")
        cancel.clicked.connect(self.close)
        row.addWidget(cancel)
        done = QPushButton("收好今天")
        done.setDefault(True)
        done.clicked.connect(self._submit)
        row.addWidget(done)

    def _submit(self) -> None:
        self.submitted.emit(
            self.next_step.text().strip(), self.scene.currentData() or "keep"
        )

    def open_card(self, *, next_step: str = "") -> None:
        if not self.next_step.isModified():
            self.next_step.setText(next_step)
        self.show_centered()
        self.next_step.setFocus()


class HealthCard(_Card):
    """F08 一张健康小卡：做过了 / 稍后 / 今天先关。"""

    response = Signal(str, str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("休息一下", parent)
        self.message = QLabel("")
        self.message.setWordWrap(True)
        self._root.addWidget(self.message)

        row = self.add_row()
        mute = QPushButton("今天先关")
        mute.setObjectName("secondary")
        mute.clicked.connect(lambda: self.respond("mute"))
        row.addWidget(mute)
        row.addStretch(1)
        later = QPushButton("稍后 10 分钟")
        later.setObjectName("secondary")
        later.clicked.connect(lambda: self.respond("snooze"))
        row.addWidget(later)
        done = QPushButton("做过了")
        done.setDefault(True)
        done.clicked.connect(lambda: self.respond("done"))
        row.addWidget(done)
        self.occurrence_id = ""
        self.kind = ""
        self.rejected.connect(lambda: self.respond("dismiss"))

    def respond(self, action: str) -> None:
        if self.occurrence_id:
            oid, self.occurrence_id = self.occurrence_id, ""
            self.hide()
            self.response.emit(action, oid, self.kind)

    def show_due(self, due: dict | None) -> None:
        if not due:
            self.occurrence_id = ""
            self.hide()
        elif due["id"] != self.occurrence_id:
            self.occurrence_id, self.kind = due["id"], due["kind"]
            self.message.setText(f"{due['name']}时间到啦，要不要一起？（Esc 跳过本次）")
            self.show_centered()


class HealthSettingsCard(_Card):
    """F08 计划配置：间隔、时段、每日上限。"""

    saved = Signal(str, bool, int, int, list, list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("健康小卡设置", parent)
        self._root.setSpacing(5)
        self.add_hint("每种提醒单独保存，跨午夜的时段按开始日计算。")
        self.kind = QComboBox()
        for key, label in (("water", "喝口水"), ("eyes", "看看远处"), ("stretch", "活动肩颈")):
            self.kind.addItem(label, key)
        form = QFormLayout()
        form.addRow("提醒什么", self.kind)
        self.enabled = QCheckBox("开启这项提醒")
        form.addRow("", self.enabled)
        self.interval = QSpinBox()
        self.interval.setRange(15, 180)
        self.interval.setSingleStep(5)
        self.interval.setValue(60)
        self.interval.setSuffix(" 分钟")
        form.addRow("间隔", self.interval)
        self.cap = QSpinBox()
        self.cap.setRange(1, 8)
        self.cap.setValue(4)
        self.cap.setSuffix(" 次/天")
        form.addRow("每日上限", self.cap)
        week = QHBoxLayout()
        week.setSpacing(3)
        self.days = []
        for day in "一二三四五六日":
            button = QPushButton(day)
            button.setObjectName("day")
            button.setAccessibleName("周" + day)
            button.setCheckable(True)
            button.setAutoDefault(False)
            week.addWidget(button)
            self.days.append(button)
        form.addRow("每周", week)
        self.second = QCheckBox("时段二")
        self.hours = []
        for label in ("时段一", self.second):
            row = QHBoxLayout()
            start, end = QTimeEdit(), QTimeEdit()
            for control in (start, end):
                control.setDisplayFormat("HH:mm")
                if label is self.second:
                    self.second.toggled.connect(control.setEnabled)
            row.addWidget(start)
            row.addWidget(QLabel("至"))
            row.addWidget(end)
            form.addRow(label, row)
            self.hours.append((start, end))
        self._root.addLayout(form)
        self.status = self.add_hint("")
        self.plans = {}
        self.kind.currentIndexChanged.connect(self._load_plan)

        row = self.add_row()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondary")
        cancel.clicked.connect(self.close)
        row.addWidget(cancel)
        save = QPushButton("保存")
        save.setDefault(True)
        save.clicked.connect(self._submit)
        row.addWidget(save)

    def _submit(self) -> None:
        days = [i for i, day in enumerate(self.days, 1) if day.isChecked()]
        windows = [(start.time().msecsSinceStartOfDay() // 60000, end.time().msecsSinceStartOfDay() // 60000)
                   for start, end in self.hours[:2 if self.second.isChecked() else 1]]
        self.saved.emit(self.kind.currentData(), self.enabled.isChecked(),
                        self.interval.value(), self.cap.value(), days, windows)

    def _load_plan(self):
        plan = self.plans.get(self.kind.currentData())
        if plan:
            self.enabled.setChecked(plan["enabled"])
            self.interval.setValue(plan["interval_minutes"])
            self.cap.setValue(plan["daily_cap"])
            for index, button in enumerate(self.days, 1):
                button.setChecked(index in plan["weekdays"])
            self.second.setChecked(len(plan["windows"]) > 1)
            for index, controls in enumerate(self.hours):
                period = plan["windows"][index] if index < len(plan["windows"]) else (19 * 60, 21 * 60)
                for control, minute in zip(controls, period):
                    control.setTime(QTime(minute // 60, minute % 60))
                    control.setEnabled(index == 0 or self.second.isChecked())
            self.status.setText("今天已静音。" if plan["muted"] else "保存当前选中的计划。")

    def open_card(self, plans):
        self.plans = {p["kind"]: p for p in plans}
        self._load_plan()
        self.show_centered()


class _ListCard(_Card):
    """只渲染列表中的文本，固定操作区留给当前选择，避免每行创建一组按钮。"""

    def __init__(self, title, sections, parent=None):
        super().__init__(title, parent)
        self.setMinimumWidth(380)
        self._root.setSpacing(6)
        self.tabs = QTabBar()
        self.tabs.setExpanding(True)
        for label, key in sections:
            self.tabs.setTabData(self.tabs.addTab(label), key)
        self._root.addWidget(self.tabs)
        self.items = QListWidget()
        self.items.setUniformItemSizes(True)
        self.items.setMinimumHeight(72)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._root.addWidget(self.items, 1)
        self.detail = self.add_hint("")
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setFixedHeight(42)
        self.detail.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.status = self.add_hint("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setFixedHeight(32)
        self.actions = self.add_row()
        self.footer = self.add_row()
        self.footer.addStretch(1)
        self.button("关闭", self.close, footer=True)
        self.items.currentRowChanged.connect(self._selection_changed)
        self.tabs.currentChanged.connect(self._section_changed)

    def sizeHint(self):
        return QSize(460, 480)

    @property
    def section(self):
        return self.tabs.tabData(self.tabs.currentIndex())

    def _section_changed(self):
        self.items.setCurrentRow(-1)
        self.feedback("")
        self.refresh_requested.emit()

    def button(self, text, callback, *, primary=False, footer=False):
        button = QPushButton(text)
        button.setAutoDefault(False)
        if not primary:
            button.setObjectName("secondary")
        button.clicked.connect(lambda _checked=False: callback())
        if footer:
            self.footer.insertWidget(0, button)
        else:
            self.actions.addWidget(button)
        return button

    def feedback(self, message):
        self.status.setText(message)
        self.status.setToolTip(message)

    def selected(self):
        item = self.items.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def fill(self, entries, empty_text):
        old_id = (self.selected() or {}).get("id")
        row = self.items.currentRow()
        with QSignalBlocker(self.items):
            self.items.clear()
            for title, data in entries:
                item = QListWidgetItem(title, self.items)
                item.setData(Qt.ItemDataRole.UserRole, data)
                item.setToolTip(title)
                if data["id"] == old_id:
                    row = self.items.count() - 1
            self.items.setCurrentRow(min(max(0, row), self.items.count() - 1))
        self._selection_changed()
        if not entries:
            self.detail.setToolTip("")
            self.detail.setText(empty_text)


class NotesCard(_ListCard):
    refresh_requested = Signal()
    open_note = Signal(str)
    archive_note = Signal(str, bool)
    trash_note = Signal(str)
    new_note = Signal()
    restore_note = Signal(str)
    purge_note = Signal(str)
    export_requested = Signal()

    def __init__(self, parent=None):
        super().__init__("便签", [("全部", "all"), ("归档", "archived"), ("回收站", "trashed")], parent)
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索标题、正文或标签")
        self.query.setClearButtonEnabled(True)
        self.query.textChanged.connect(self._section_changed)
        self._root.insertWidget(2, self.query)
        self.edit = self.button("编辑", self._edit, primary=True)
        self.archive = self.button("归档", self._archive)
        self.trash = self.button("删除", lambda: self.trash_note.emit(self.selected()["id"]))
        self.restore = self.button("恢复", lambda: self.restore_note.emit(self.selected()["id"]), primary=True)
        self.purge = self.button("永久删除…", self._purge)
        self.button("导出全部…", self.export_requested.emit, footer=True)
        self.button("记一条", self.new_note.emit, primary=True, footer=True)
        self.items.itemActivated.connect(self._edit)
        self.query.returnPressed.connect(self._edit)

    def _edit(self):
        if self.selected() and self.section != "trashed":
            self.open_note.emit(self.selected()["id"])

    def _archive(self):
        note = self.selected()
        self.archive_note.emit(note["id"], not note["archived"])

    def _purge(self):
        note = self.selected()
        if not note:
            return
        reply = QMessageBox.question(
            self, "永久删除", f"永久删除「{note['title']}」？删除后无法恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.purge_note.emit(note["id"])

    def _selection_changed(self):
        note = self.selected()
        trash = self.section == "trashed"
        for btn in (self.edit, self.archive, self.trash):
            btn.setVisible(bool(note) and not trash)
        for btn in (self.restore, self.purge):
            btn.setVisible(bool(note) and trash)
        if note:
            self.archive.setText("取消归档" if note["archived"] else "归档")
            self.detail.setText(note["detail"])
            self.detail.setToolTip(note["detail"])


class NoteEditorCard(_Card):
    saved = Signal(str, str, str, int)
    save_copy = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__("编辑便签", parent)
        self._note_id = ""
        self._revision = 0
        self._drafts = {}
        self.body = QPlainTextEdit()
        self.body.setFixedHeight(150)
        self._root.addWidget(self.body)
        self.tags = QLineEdit()
        self.tags.setPlaceholderText("标签，逗号分隔（可留空）")
        self._root.addWidget(self.tags)
        self.meta = self.add_hint("")
        row = self.add_row()
        self.copy_button = QPushButton("另存副本")
        self.copy_button.clicked.connect(lambda: self.save_copy.emit(self.body.toPlainText(), self.tags.text()))
        row.addWidget(self.copy_button)
        row.addStretch(1)
        cancel = QPushButton("关闭")
        cancel.setObjectName("secondary")
        cancel.clicked.connect(self.close)
        row.addWidget(cancel)
        save = QPushButton("保存")
        save.setDefault(True)
        save.clicked.connect(self._submit)
        row.addWidget(save)

    def _submit(self):
        self.saved.emit(self._note_id, self.body.toPlainText(), self.tags.text(), self._revision)

    def _remember(self):
        if self._note_id and (self.body.document().isModified() or self.tags.isModified()):
            self._drafts[self._note_id] = (self.body.toPlainText(), self.tags.text(), self._revision)

    def finish(self):
        self._drafts.pop(self._note_id, None)
        self._note_id = ""
        self.accept()

    def forget(self, nid):
        self._drafts.pop(nid, None)
        if self._note_id == nid:
            self.finish()
            self.body.clear()
            self.tags.clear()

    def open_note(self, note):
        self._remember()
        self._note_id = note.id
        draft = self._drafts.get(note.id)
        body, tags, self._revision = draft or (note.body, ", ".join(note.tags), note.revision)
        self.body.setPlainText(body)
        self.tags.setText(tags)
        conflict = self._revision != note.revision
        self.copy_button.setVisible(conflict)
        self.meta.setText("原便签已更改，请另存副本。" if conflict else
                          "已恢复本次运行中的草稿。" if draft else "正文最多 2000 字，最多 5 个标签。")
        self.show_centered()
        self.body.setFocus()


class TaskListCard(_ListCard):
    refresh_requested = Signal()
    task_action = Signal(str, str, str)
    new_task = Signal()

    def __init__(self, parent=None):
        super().__init__("陪我做件事", [("未完成", "open"), ("已完成", "completed"), ("已取消", "cancelled")], parent)
        self.controls = {}
        for op, text in (("complete", "完成这一步"), ("activate", "接着做"), ("pause", "暂停"),
                         ("undo", "撤销上一步"), ("cancel", "取消任务"), ("reopen", "恢复任务")):
            self.controls[op] = self.button(text, lambda key=op: self._act(key),
                                             primary=op in ("complete", "activate", "reopen"))
        self.button("新任务", self.new_task.emit, primary=True, footer=True)
        self._click_guard = QTimer(self)
        self._click_guard.setSingleShot(True)
        self._click_guard.timeout.connect(lambda: self.controls["complete"].setEnabled(True))

    def _act(self, op):
        task = self.selected()
        if task:
            if op == "complete":
                # 列表会同步换成下一步，双击的第二下不能误勾新步骤。
                self.controls["complete"].setEnabled(False)
                self._click_guard.start(QApplication.doubleClickInterval())
            self.task_action.emit(op, task["id"], task["step_id"])

    def _selection_changed(self):
        task = self.selected()
        visible = set()
        if task:
            self.detail.setText(task["detail"])
            self.detail.setToolTip(task["detail"])
            status = task["status"]
            if status == "active":
                visible = {"complete", "pause", "cancel"}
                if task["done"]:
                    visible.add("undo")
            elif status == "completed":
                visible = {"undo"}
            elif status == "cancelled":
                visible = {"reopen"}
            else:
                visible = {"activate", "cancel"}
        for op, button in self.controls.items():
            button.setVisible(op in visible)
