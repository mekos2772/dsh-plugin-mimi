"""Timer commands and reminder updates, with no desktop or persistent state."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mimi_pet.companion import CompanionService
from mimi_pet.companion_commands import parse_command
from mimi_pet.companion_protocol import CompanionActions


class TimerTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 31, 16, 36, 47).timestamp()
        self.service = CompanionService(wall_clock=lambda: self.now, monotonic=lambda: 0)
        self.actions = CompanionActions(self.service, default_minutes=45)

    def command(self, text):
        return self.actions.execute({"op": "command", "text": text})

    def test_default_length_and_navigation(self):
        self.command("开始专注！")
        self.assertEqual(self.service.focus.total_s, 45 * 60)
        self.command("暂停计时")
        self.assertEqual(self.actions.snapshot()["focus"]["status"], "paused")
        self.command("继续计时")
        self.assertTrue(self.service.running)
        self.command("取消专注")
        self.assertFalse(self.service.running)
        self.assertEqual(self.command("查看提醒")["section"], "reminders")
        for text in ("查看通知", "最近通知"):
            self.assertEqual(self.command(text)["section"], "notices")

    def test_short_durations(self):
        for text, minutes in (("专注半小时", 30), ("陪我专注 一个半小时", 90),
                              ("休息五分钟", 5),
                              ("专注二十五分钟", 25), ("专注 240 分钟", 240)):
            with self.subTest(text=text):
                command = parse_command(text, now=self.now)
                self.assertEqual(command.minutes, minutes)
        for text, minutes in (("20 分钟后 提醒我喝水", 20), ("半个小时后提醒我喝水", 30),
                              ("一个半小时后提醒我喝水", 90), ("两天后提醒我喝水", 2880)):
            with self.subTest(text=text):
                self.command(text)
                item = self.service.reminders[-1]
                self.assertEqual(item.due_at, self.now + minutes * 60)
                self.assertEqual(item.text, "喝水")

    def test_local_dates_and_next_occurrence(self):
        for text, due in (
            ("晚上七点半", datetime(2026, 12, 31, 19, 30)),
            ("明天下午三点半", datetime(2027, 1, 1, 15, 30)),
            ("明天早上九点零五分", datetime(2027, 1, 1, 9, 5)),
            ("明天 １８：００", datetime(2027, 1, 1, 18)),
            ("后天 中午 12:05", datetime(2027, 1, 2, 12, 5)),
            ("2027-01-02 14:30", datetime(2027, 1, 2, 14, 30)),
            ("09:00", datetime(2027, 1, 1, 9)),
        ):
            with self.subTest(text=text):
                self.command(text + " 提醒我开会")
                self.assertEqual(self.service.reminders[-1].due_at, due.timestamp())

    def test_invalid_inputs_remain_local_without_mutation(self):
        for text in ("专注1十分钟", "专注二五分钟", "专注-5分钟", "专注241分钟",
                     "0分钟后提醒我喝水", "明天下午25点提醒我开会", "24:30提醒我开会",
                     "明天早上八点六十分提醒我喝水", "今天09:00提醒我开会",
                     "2027-02-29 15:00 提醒我开会", "半小时后 提醒我", "09:00 提醒我"):
            with self.subTest(text=text):
                self.assertEqual(parse_command(text, now=self.now).kind, "error")
                with self.assertRaises(ValueError):
                    self.command(text)
        self.assertEqual(self.service.revision, 0)
        for chat in ("怎么提高专注力？", "下午喝什么好？", "请解释提醒功能"):
            self.assertIsNone(parse_command(chat, now=self.now))

    def test_edit_pending_while_quiet_then_deliver_once(self):
        self.service.set_quiet(True)
        self.command("1分钟后提醒我喝水")
        item = self.service.reminders[0]
        self.now += 61
        self.service.tick()
        self.assertIsNone(self.service.notification_batch())
        self.actions.execute({"op": "reminder.update", "id": item.id, "text": "倒水"})
        self.assertEqual((item.status, item.occurrence, item.due_at), ("due", 0, self.now - 1))
        self.service.set_quiet(False)
        message, ids = self.service.notification_batch()
        self.assertIn("倒水", message)
        self.assertEqual(len(ids), 1)
        self.service.mark_delivered(ids)
        self.service.update_reminder(item.id, text="装水")
        self.assertEqual(self.service.notices[0].text, message)
        self.assertIsNone(self.service.notification_batch())

    def test_snoozing_supersedes_pending_notification(self):
        self.command("1分钟后提醒我喝水")
        item = self.service.reminders[0]
        self.now += 61
        self.service.tick()
        self.actions.execute({"op": "reminder.snooze", "id": item.id, "minutes": 10})
        self.assertIsNone(self.service.notification_batch())
        self.now += 600
        self.service.tick()
        self.assertEqual(len(self.service.pending_notices), 1)
        self.assertEqual(item.occurrence, 1)
        self.actions.execute({"op": "reminder.update", "id": item.id, "status": "done"})
        self.assertIsNone(self.service.notification_batch())
        self.assertEqual(self.actions.snapshot()["reminders"], [])
