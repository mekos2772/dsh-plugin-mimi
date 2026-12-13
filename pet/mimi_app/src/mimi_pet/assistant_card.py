"""Mimi 的今日视图。查看和编辑在本机完成，发送端只接收用户确认的文本。"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit,
    QPushButton, QStackedWidget, QTabBar, QVBoxLayout, QWidget,
)

from .expansion_cards import _Card
from .today import agenda, plan_draft, task_draft, work_draft


def _row(parent):
    layout = QHBoxLayout()
    layout.setSpacing(5)
    parent.addLayout(layout)
    return layout


def _button(row, text, callback, *, primary=False):
    button = QPushButton(text)
    if not primary:
        button.setObjectName("secondary")
    button.setAutoDefault(False)
    button.clicked.connect(lambda _checked=False: callback())
    row.addWidget(button)
    return button


class AssistantCard(_Card):
    def __init__(self, parent, hub, companion, cards, chat, organize):
        super().__init__("Mimi  ·  今日助手", parent)
        self.hub, self.companion, self.cards = hub, companion, cards
        self.chat = chat
        self.service = companion.service
        self._version = None
        self.entries = []
        self._answer = ""
        self._root.setSpacing(5)
        self._heading = self._root.itemAt(0).widget()
        self.setStyleSheet(self.styleSheet() + """
            QPushButton {padding: 5px 7px;}
            QPushButton:hover {background: #466ed4;}
            QPushButton#secondary:hover {background: #dee7fb;}
            QPushButton#secondary:disabled {color: #8996aa; background: #f4f6fa;}
            QLabel#hint {color: #53637a; font-size: 12px;}
            QListWidget::item {padding: 4px 5px;}
        """)
        self.tabs = QTabBar()
        self.tabs.addTab("今日清单")
        self.tabs.addTab("问 Mimi")
        nav = self.add_row()
        nav.addWidget(self.tabs, 1)
        _button(nav, "整理桌面", organize)
        _button(nav, "关闭", self.close)
        self.pages = QStackedWidget()
        self._root.addWidget(self.pages, 1)
        today = self._page()
        self.summary = QLabel()
        self.summary.setObjectName("hint")
        today.addWidget(self.summary)
        focus = _row(today)
        self.timer_button = _button(focus, "开始专注", self.focus_action, primary=True)
        self.quiet_button = _button(focus, "勿扰", self.toggle_quiet)
        _button(focus, "新任务", lambda: cards.open("task_new"))
        _button(focus, "便签", lambda: cards.open("notes_list"))
        self.items = QListWidget()
        self.items.setAccessibleName("到期提醒、未完成任务、今日提醒和最近五条便签")
        self.items.setUniformItemSizes(True)
        self.items.setMinimumHeight(58)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        today.addWidget(self.items, 1)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setObjectName("hint")
        self.detail.setWordWrap(True)
        self.detail.setFixedHeight(33)
        today.addWidget(self.detail)
        actions = _row(today)
        self.take = _button(actions, "完成", self.act, primary=True)
        self.snooze = _button(actions, "稍后 10 分钟", self.defer)
        self.ask = _button(actions, "请 AI 帮忙", self.ask_selected)
        self.plan = _button(actions, "AI 排今天", lambda: self.draft(plan_draft(self.entries)))
        quick = _row(today)
        self.quick = QLineEdit()
        self.quick.setPlaceholderText("记一下 买菜 / 20 分钟后提醒我喝水")
        self.quick.setAccessibleName("本地指令，不会发给 AI")
        self.quick.returnPressed.connect(self.local)
        quick.addWidget(self.quick, 1)
        _button(quick, "本地执行", self.local, primary=True)
        self.items.currentRowChanged.connect(self.select)
        ai = self._page()
        self.connection = QLabel()
        self.connection.setObjectName("hint")
        ai.addWidget(self.connection)
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMaximumBlockCount(400)
        self.history.setMinimumHeight(46)
        self.history.setPlaceholderText("这里保留本次运行中的桌宠对话。选中一段回答，可以转成便签或任务草稿。")
        self.history.setAccessibleName("本次桌宠对话")
        ai.addWidget(self.history, 2)
        result = _row(ai)
        self.save_answer = _button(result, "保存回答", self.save_reply)
        self.to_task = _button(result, "回答转任务", self.convert)
        self.history.selectionChanged.connect(self.selection_changed)
        self.clear = _button(result, "清空显示", self.clear_history)
        self.save_answer.setEnabled(False)
        self.to_task.setEnabled(False)
        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText("先编辑问题，点击发送才会交给 DSH 的 Mimi 会话。")
        self.prompt.setAccessibleName("即将发送给桌宠 AI 的文本")
        self.prompt.setMinimumHeight(52)
        self.prompt.setTabChangesFocus(True)
        ai.addWidget(self.prompt, 1)
        send = _row(ai)
        self.note_input = _button(send, "草稿存便签", self.save_input)
        self.task_input = _button(send, "草稿转任务", lambda: self.prepare_task(self.prompt.toPlainText()))
        self.send = _button(send, "发送给 Mimi", self.submit, primary=True)
        self.tabs.currentChanged.connect(self.pages.setCurrentIndex)
        self.feedback = self.add_hint("")
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.feedback.setFixedHeight(32)
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.timeout.connect(self.select)
        self._refresh = QTimer(self)
        self._refresh.setInterval(1000)
        self._refresh.timeout.connect(self.refresh)

    def sizeHint(self):
        return QSize(478, 524)

    def _page(self):
        page = QWidget()
        self.pages.addWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        return layout

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self._refresh.start()

    def hideEvent(self, event):
        self._refresh.stop()
        super().hideEvent(event)

    def say(self, text):
        self.feedback.setText(text)
        self.feedback.setToolTip(text)

    def open_card(self, *, ai=False):
        self.tabs.setCurrentIndex(int(ai))
        screen = self.parentWidget().screen()
        if screen:
            size = screen.availableGeometry().size()
            self._heading.setVisible(size.height() >= 460)
            self.setMinimumHeight(min(480, max(320, size.height() - 14)))
            self.setMinimumWidth(min(460, max(320, size.width() - 14)))
        self.refresh()
        self.show_centered()
        (self.prompt if ai else self.quick).setFocus()

    def refresh(self):
        service = self.service
        now = datetime.fromtimestamp(service.wall_clock())
        focus = service.focus
        enabled = self.companion.actions.enabled
        self.timer_button.setEnabled(enabled and not service.system_blocked)
        self.quiet_button.setEnabled(enabled)
        self.quiet_button.setText("关闭勿扰" if service.quiet else "开启勿扰")
        timer = f"专注 {self.companion.actions.default_minutes} 分钟"
        if focus and focus.status in ("running", "paused"):
            timer = ("暂停" if service.running else "继续") + focus.label + " " + service.remaining_text()
        self.timer_button.setText(timer)
        if self.chat.mode != "agent":
            state = "工作模式 · 请从 Harness 切到桌宠模式后发送"
        elif self.chat.connected:
            state = "已连接 DSH · 发送到 Mimi 专属会话"
        else:
            state = "DSH 未连接 · 可离线记便签、建任务"
        self.connection.setText(state)
        self.send.setEnabled(self.chat.connected and self.chat.mode == "agent" and not self.chat.sending)
        signature = (self.hub.notes.version, self.hub.tasks.version, service.revision, now.date())
        if signature == self._version:
            return
        self._version = signature
        old = self.selected()
        self.entries = agenda(self.hub, service)
        counts = [sum(e.kind == kind for e in self.entries) for kind in ("task", "reminder", "note")]
        self.summary.setText(f"{now:%m 月 %d 日}    待办 {counts[0]}    提醒 {counts[1]}    最近便签 {counts[2]}")
        row = 0
        with QSignalBlocker(self.items):
            self.items.clear()
            for i, entry in enumerate(self.entries):
                self.items.addItem(entry.label)
                if old and old.key == entry.key and old.kind == entry.kind:
                    row = i
            self.items.setCurrentRow(row if self.entries else -1)
        self.select()

    def selected(self):
        row = self.items.currentRow()
        return self.entries[row] if 0 <= row < len(self.entries) else None

    def select(self):
        entry = self.selected()
        self.take.setEnabled(bool(entry) and not self._delay.isActive())
        self.take.setText(entry.action if entry else "完成")
        self.snooze.setVisible(bool(entry and entry.overdue))
        self.ask.setEnabled(bool(entry))
        detail = entry.detail if entry else "今天还没有安排。可以新建任务，或在下方输入“专注半小时”。"
        self.detail.setToolTip(detail)
        self.detail.setText("  ·  ".join(detail.splitlines())[:100])

    def act(self):
        entry = self.selected()
        if not entry:
            return
        if entry.kind == "note":
            self.cards.edit_note(entry.key)
            return
        if entry.kind == "reminder":
            self.execute({"op": "reminder.update", "id": entry.key, "status": "done"})
        else:
            ok, message = (self.hub.complete_task_step(entry.key, entry.step_id)
                           if entry.step_id else self.hub.tasks.activate(entry.key))
            self.say(message)
            self.refresh()
        self.take.setEnabled(False)
        self._delay.start(QApplication.doubleClickInterval())

    def defer(self):
        entry = self.selected()
        if entry and entry.overdue:
            self.execute({"op": "reminder.snooze", "id": entry.key, "minutes": 10})

    def execute(self, action):
        ok, message = self.companion.run_local(action)
        self.say(message)
        self.refresh()
        return ok

    def focus_action(self):
        focus = self.service.focus
        op = "start"
        if focus and focus.status in ("running", "paused"):
            op = "pause" if self.service.running else "resume"
        self.execute({"op": "focus." + op})

    def toggle_quiet(self):
        self.execute({"op": "quiet.set", "enabled": not self.service.quiet})

    def local(self):
        text = self.quick.text().strip()
        if not text:
            return
        ok, message = self.chat.local(text, explicit=True)
        if ok:
            self.quick.clear()
        self.say(message)
        self.refresh()

    def draft(self, text):
        if not text.strip():
            return
        if self.prompt.isReadOnly():
            self.say("正在发送，请等发送结束后再添加内容。")
            self.open_card(ai=True)
            return
        existing = self.prompt.toPlainText()
        if existing.strip() and existing != text:
            answer = QMessageBox.question(
                self, "保留当前草稿？", "已有未发送的内容。要用新内容替换吗？选择“否”将保留原稿。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.say("已保留原稿，新内容未加入。")
                self.open_card(ai=True)
                return
        self.prompt.setPlainText(text)
        self.say("草稿仅在本地。可编辑后再发送给 Mimi。")
        self.open_card(ai=True)

    def submit(self):
        raw = self.prompt.toPlainText()
        if not raw.strip():
            self.say("先写下你想问的事。")
            return
        if len(raw) > 12000:
            self.say("问题过长，请分成每次 12000 字以内。")
            return
        self.send.setEnabled(False)
        self.prompt.setReadOnly(True)
        self.note_input.setEnabled(False)
        self.task_input.setEnabled(False)
        self.say("正在发送至 Mimi 专属会话…")

        def sent(ok, message):
            self.prompt.setReadOnly(False)
            self.note_input.setEnabled(True)
            self.task_input.setEnabled(True)
            if ok:
                self.history.appendPlainText("你  ·  " + raw)
                if self.prompt.toPlainText() == raw:
                    self.prompt.clear()
            self.say(message)
            self.refresh()

        self.chat.send(raw, sent)

    def reply(self, text):
        self._answer = text
        self.history.appendPlainText("Mimi  ·  " + text)
        self.save_answer.setEnabled(True)
        self.to_task.setEnabled(True)
        self.say("可以选中回答中的文字保存，未选择时使用最近一条回复。")

    def clear_history(self):
        self._answer = ""
        self.history.clear()
        self.save_answer.setEnabled(False)
        self.to_task.setEnabled(False)
        self.say("已清空本地显示，DSH 会话记录仍保留。")

    def selection_changed(self):
        selected = self.history.textCursor().hasSelection()
        self.save_answer.setText("保存选区" if selected else "保存回答")
        self.to_task.setText("选区转任务" if selected else "回答转任务")
        self.save_answer.setEnabled(selected or bool(self._answer))
        self.to_task.setEnabled(selected or bool(self._answer))

    def _selection(self):
        text = self.history.textCursor().selectedText().replace("\u2029", "\n")
        return text.strip() or self._answer

    def save_reply(self):
        self.save_note(self._selection())

    def save_input(self):
        if self.save_note(self.prompt.toPlainText()):
            self.prompt.clear()

    def save_note(self, text):
        ok, message, _ = self.hub.add_note(text)
        self.say(message)
        if ok:
            self.cards.refresh_visible()
            self.refresh()
        return ok

    def convert(self):
        self.prepare_task(self._selection())

    def prepare_task(self, text):
        title, parts = task_draft(text)
        if not parts:
            self.say("请先输入内容或选中一段回答。")
            return
        card = self.cards.task
        if card.title_edit.text() or any(e.text() for e in card.step_edits):
            card.open_card()
            card.status.setText("已有未提交的任务，先处理这份草稿。")
            return
        card.open_card(title=title)
        for edit, step in zip(card.step_edits, parts):
            edit.setText(step)
        card.status.setText("已填入前 3 行，每步最多 160 字。请核对后再开始。")

    def ask_selected(self):
        if self.selected():
            self.draft(work_draft(self.selected()))
