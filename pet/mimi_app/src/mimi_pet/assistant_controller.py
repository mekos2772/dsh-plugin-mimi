"""协调今日助手、桌面整理和头顶输入。文件操作始终独立于 AI 会话。"""
from __future__ import annotations

import re

from .assistant_card import AssistantCard
from .companion_commands import parse_command
from .organizer_card import OrganizerCard


class AssistantController:
    def __init__(self, window, hub, companion, cards, integration, panel):
        self.window, self.hub, self.companion = window, hub, companion
        window.assistant = self
        self.cards, self.integration, self.panel = cards, integration, panel
        self._assistant = None
        self._organizer = None
        window.feature_requested.connect(self.open)
        window.text_dropped.connect(self.drop_text)
        window.files_dropped.connect(self.organize)
        panel.send_requested.connect(self.quick_send)
        integration.on_reply = self.reply

    @property
    def connected(self):
        return self.integration.connected

    @property
    def mode(self):
        return self.integration.mode

    @property
    def sending(self):
        return self.integration.sending

    @property
    def assistant(self):
        if self._assistant is None:
            self._assistant = AssistantCard(self.window, self.hub, self.companion, self.cards, self, self.organize)
        return self._assistant

    def active(self):
        return any(card is not None and card.isVisible() for card in (self._assistant, self._organizer))

    def open(self, kind):
        if kind == "assistant":
            self.assistant.open_card()
        elif kind == "organize":
            self.organize()

    @property
    def organizing(self):
        return self._organizer is not None and self._organizer.busy

    def organize(self, paths=None):
        if self._organizer is None:
            self._organizer = OrganizerCard(self.window)
        self._organizer.open_card(paths)

    def drop_text(self, text):
        if len(text) > 12000:
            self.window.bubble_requested.emit("请分段拖入，每次不超过 12000 字。", "companion")
            return
        self.assistant.draft(text)

    def local(self, raw, *, explicit=False):
        """显式本地输入永远不转发 AI。头顶输入仅处理明确的本地指令。"""
        text = raw.strip()
        if text in ("今日助手", "今天做什么", "今日清单", "今天的安排"):
            self.assistant.open_card()
            return True, "已打开今日清单。"
        if text in ("整理桌面", "桌面整理", "整理文件"):
            self.organize()
            return True, "请选择文件，预览后再确认。"
        if text in ("全部便签", "查看便签", "任务列表", "查看任务"):
            self.cards.open("notes_list" if "便签" in text else "task_list")
            return True, "已打开记录。"
        note = re.fullmatch(r"(?:记一下|记一条|便签)[：:\s]+(.+)", text, re.S)
        if note:
            ok, message, _ = self.hub.add_note(note[1])
            return ok, message
        task = re.fullmatch(r"(?:新建任务|待办|任务)[：:\s]+(.+)", text, re.S)
        if task:
            title, *steps = [x.strip() for x in re.split(r"[|｜]", task[1])]
            ok, message, _ = self.hub.start_task(title, steps or [title], start=False)
            return ok, message
        if parse_command(text, now=self.companion.service.wall_clock()) is not None:
            return self.companion.run_local({"op": "command", "text": text})
        if explicit:
            return False, "试试“便签 买牛奶”“待办 报告｜调研｜写作”或“专注半小时”。聊天请点「问 Mimi」。"
        return None

    def send(self, text, done):
        self.integration.send_async(text, done, agent_only=True)

    def quick_send(self, text):
        panel = self.panel
        if self.mode == "agent":
            local = self.local(text)
            if local is not None:
                ok, message = local
                if ok:
                    panel.quick_input.clear()
                self.window.bubble_requested.emit(message, "companion")
                return
        agent = self.mode == "agent"
        panel.set_busy(True, "发送中…")

        def sent(ok, message):
            if ok:
                if panel.quick_input.text().strip() == text:
                    panel.quick_input.clear()
                if agent:
                    self.assistant.history.appendPlainText("你  ·  " + text)
            panel.set_busy(ok, "思考中…")
            self.window.bubble_requested.emit(message, "companion")

        self.integration.send_async(text, sent)

    def reply(self, text):
        self.panel.set_busy(False)
        if self.mode == "agent":
            self.assistant.reply(text)
