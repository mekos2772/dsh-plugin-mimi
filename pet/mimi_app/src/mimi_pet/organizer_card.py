"""整理卡片。文件系统操作交给线程池，主线程只负责勾选与确认。"""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from html import escape
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSize, QStandardPaths, Qt, QThreadPool, Signal, Slot
from PySide6.QtWidgets import (
    QFileDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QWidget,
)

from .expansion_cards import _Card
from .organizer import Batch, Organizer, Preview, Result, error_message, preview


class _Events(QObject):
    finished = Signal(object)


class _Job(QRunnable):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.events = _Events()

    def run(self):
        try:
            value = self.work()
        except Exception as exc:
            value = exc
        self.events.finished.emit(value)


class OrganizerCard(_Card):
    def __init__(self, parent: QWidget | None = None):
        super().__init__("桌面整理", parent)
        self.setMinimumWidth(280)
        self.setStyleSheet(self.styleSheet() + "QPushButton { padding: 6px 5px; }")
        self.service = Organizer()
        self._job = None
        self._batch = None
        self._paths = None
        self._unseen = False
        self.add_hint("按后缀移入当前目录的分类文件夹。只看这一层，不读内容，不上传。")
        self.folder = QLineEdit()
        self.folder.setReadOnly(True)
        self.folder.setAccessibleName("来源目录")
        self._root.addWidget(self.folder)

        row = self.add_row()
        self.choose_button = self._button(row, "选目录", self._choose)
        self.files_button = self._button(row, "选文件", self._choose_files)
        self.preview_button = self._button(row, "预览", self._preview)
        row.addStretch(1)
        self.toggle_button = self._button(row, "全选", self._toggle)
        self.items = QListWidget()
        self.items.setUniformItemSizes(True)
        self.items.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.items.setAccessibleName("分类目录与文件名")
        self.items.itemChanged.connect(self._selection)
        self._root.addWidget(self.items, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(36)
        self._root.addWidget(self.status)

        row = self.add_row()
        self.undo_button = self._button(row, "撤销上次", self._history)
        row.addStretch(1)
        self._button(row, "关闭", self.close)
        self.apply_button = self._button(row, "整理", self._apply, primary=True)
        self._selection()

    @staticmethod
    def _button(row, text, callback, *, primary=False):
        button = QPushButton(text)
        button.setAutoDefault(False)
        if not primary:
            button.setObjectName("secondary")
        button.clicked.connect(callback)
        row.addWidget(button)
        return button

    def sizeHint(self):
        return QSize(460, 470)

    @property
    def busy(self):
        return self._job is not None

    def open_card(self, paths=None):
        if self._job is not None or (paths is None and self._unseen):
            self._unseen = False
            self.show_centered()
            return
        self._unseen = False
        if paths is None:
            desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
            self._reset(desktop or str(Path.home() / "Desktop"))
        else:
            self._reset("")
        self.show_centered()
        if paths is not None:
            self._paths = paths
            self._preview()

    def _reset(self, path):
        self._paths = path
        self.folder.setText(path)
        self.items.clear()
        self._batch = None
        self._selection()
        self.status.setText("点「预览」查看分类，再勾选要移动的文件。")

    def _choose(self):
        path = QFileDialog.getExistingDirectory(
            self, "选择要整理的目录", self.folder.text(),
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks,
        )
        if path:
            self._reset(path)

    def _choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择同一目录的文件", self.folder.text())
        if paths:
            self.open_card(paths)

    def _preview(self):
        self._start("正在预览…", partial(preview, self._paths))

    def _history(self):
        self._start("正在读取上次整理记录…", self.service.last)

    def _busy(self, active):
        for widget in (self.choose_button, self.files_button, self.preview_button, self.items, self.undo_button):
            widget.setDisabled(active)
        self._selection()

    def _start(self, text, work):
        if self._job is not None:
            return
        self._job = _Job(work)
        self._job.events.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._busy(True)
        self.status.setText(text)
        QThreadPool.globalInstance().start(self._job)

    @Slot(object)
    def _finished(self, value):
        self._job = None
        self._busy(False)
        self._unseen = not self.isVisible() and isinstance(value, (Result, Exception))
        if isinstance(value, Exception):
            self._batch = None
            self.items.clear()
            self.status.setText(error_message(value))
        elif isinstance(value, Preview):
            self._render(value)
        elif isinstance(value, Result):
            self._batch = None
            self.items.clear()
            for issue in value.problems:
                self._line("未完成 · " + issue)
            for item in value.moved:
                self._line(("已还原 · " if self._undoing else f"已移入 {item.category} · ") + item.name)
            action = "还原" if self._undoing else "整理"
            detail = f"，有 {len(value.problems)} 条异常" if value.problems else ""
            self.status.setText(f"已{action} {len(value.moved)} 项{detail}。")
        elif isinstance(value, Batch):
            if self.isVisible() and self._confirm(value, undo=True):
                self._undoing = True
                self.folder.setText(str(value.root))
                self._paths = value.root
                self._start("正在还原…", partial(self.service.undo, value))
            else:
                self.status.setText("已取消撤销。")
        else:
            self.status.setText("暂无可撤销的整理记录。")
        self._selection()

    def _line(self, text, *, checkable=False):
        row = QListWidgetItem(text)
        row.setToolTip("<qt>" + escape(text) + "</qt>")
        if checkable:
            row.setCheckState(Qt.CheckState.Checked)
        else:
            row.setFlags(row.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
        self.items.addItem(row)

    def _render(self, plan):
        self.items.clear()
        self._batch = plan.batch
        self.folder.setText(str(plan.batch.root))
        for item in plan.batch.items:
            self._line(f"{item.category} / {item.name}", checkable=True)
        for issue in plan.problems:
            self._line("跳过 · " + issue)
        status = f"可整理 {len(plan.batch.items)} 项，跳过 {plan.skipped + len(plan.problems)} 项。"
        if plan.limited:
            status += "已达预览上限，可分批拖入。"
        elif plan.skipped:
            status += "仅整理常见格式的可见普通文件。"
        self.status.setText(status)

    def _checked(self):
        if self._batch is None:
            return ()
        return tuple(item for i, item in enumerate(self._batch.items)
                     if self.items.item(i).checkState() == Qt.CheckState.Checked)

    def _selection(self):
        count = len(self._checked())
        total = len(self._batch.items) if self._batch else 0
        self.apply_button.setText(f"整理 {count} 项" if count else "整理")
        self.apply_button.setEnabled(self._job is None and count > 0)
        self.toggle_button.setText("取消全选" if count and count == total else "全选")
        self.toggle_button.setEnabled(self._job is None and total > 0)

    def _toggle(self):
        all_checked = len(self._checked()) == len(self._batch.items)
        self.items.blockSignals(True)
        for i in range(len(self._batch.items)):
            self.items.item(i).setCheckState(Qt.CheckState.Unchecked if all_checked else Qt.CheckState.Checked)
        self.items.blockSignals(False)
        self._selection()

    def _confirm(self, batch, *, undo):
        count = len(batch.items)
        action = "确认还原" if undo else "确认移动"
        title = f"还原 {count} 个文件到原目录？" if undo else f"移动 {count} 个文件到分类目录？"
        box = _Card(title, self)
        box.setMinimumWidth(280)
        box.setModal(True)
        box.add_hint("同名或已修改的文件会保留在原处。" if undo else
                     "同名文件会跳过。仅保留最近一次整理的撤销记录。")
        details = QPlainTextEdit()
        details.setReadOnly(True)
        lines = [str(batch.root), "", *(f"{i.category} / {i.name}" for i in batch.items)]
        details.setPlainText("\n".join(lines))
        box._root.addWidget(details)
        row = box.add_row()
        row.addStretch(1)
        cancel = self._button(row, "取消", box.reject)
        cancel.setDefault(True)
        self._button(row, action, box.accept, primary=True)
        box.show_centered()
        cancel.setFocus()
        accepted = box.exec() == box.DialogCode.Accepted
        box.deleteLater()
        return accepted

    def _apply(self):
        selected = self._checked()
        if not selected:
            return
        batch = replace(self._batch, items=selected)
        if self._confirm(batch, undo=False):
            self._undoing = False
            self._start("正在整理…", partial(self.service.organize, batch))
