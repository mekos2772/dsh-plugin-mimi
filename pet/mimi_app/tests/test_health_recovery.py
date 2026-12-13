"""健康小卡的时钟边界、历史数据和用户操作。只使用临时存储。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from mimi_pet.expansion_store import JsonStore
from mimi_pet.health_plans import (
    GLOBAL_DAILY_CAP, STALE_AFTER_S, STATUS_COMPLETED, STATUS_DISMISSED,
    STATUS_DUE, STATUS_EXPIRED, STATUS_SCHEDULED, HealthPlanner,
)


class HealthRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.store = JsonStore(Path(temp) / "health.json", schema_version=1)
        self.now = datetime(2026, 10, 29, 9, 30).timestamp()  # 周四
        self.reload()
        self.planner.ensure_defaults()

    def reload(self):
        self.planner = HealthPlanner(self.store, clock=lambda: self.now)

    def enable(self, kind="water", **settings):
        ok, message = self.planner.configure(kind, enabled=True, **settings)
        self.assertTrue(ok, message)

    def water(self):
        return next(p for p in self.planner.summary()["plans"] if p["kind"] == "water")

    def assert_inactive(self, oid):
        planner = self.planner
        for action in (planner.complete, planner.dismiss, planner.snooze):
            self.assertFalse(action(oid)[0], action.__name__)
        self.assertFalse(planner.mute_today("water", occurrence_id=oid)[0])

    def test_each_snooze_starts_at_click_even_after_reload(self):
        self.assertIsNone(self.planner.due())  # 刚扫描后修改配置要立刻生效
        self.enable(interval_minutes=15)
        card = self.planner.due()
        self.assertEqual(self.planner.summary()["pending"], {"id": card.id, "kind": "water"})
        for n in (1, 2):
            self.now += 7 * 60 + .25
            old_id = card.id
            self.assertTrue(self.planner.snooze(old_id)[0])
            self.assert_inactive(old_id)
            self.assertIsNone(self.planner.summary()["pending"])
            self.reload()
            self.now += 599.875
            self.assertIsNone(self.planner.due())
            self.now += .125
            card = self.planner.due()
            self.assertNotEqual(card.id, old_id)
            self.assertEqual(card.snooze_count, n)
            self.assert_inactive(old_id)
            self.assertEqual(self.water()["used_today"], n + 1)
        self.assertIn("两次", self.planner.snooze(card.id)[1])
        self.now += 600
        self.assertIsNone(self.planner.due())

    def test_old_actions_cannot_change_a_dismissed_or_completed_card(self):
        self.enable(interval_minutes=15)
        first = self.planner.due()
        self.assertTrue(self.planner.dismiss(first.id)[0])
        self.assert_inactive(first.id)
        self.assertEqual(first.status, STATUS_DISMISSED)
        self.now += 15 * 60
        second = self.planner.due()
        self.assert_inactive(first.id)
        self.assertTrue(self.planner.complete(second.id)[0])
        self.assert_inactive(second.id)
        self.assertEqual(second.status, STATUS_COMPLETED)
        self.assertFalse(self.water()["muted"])

    def test_mute_and_disable_cancel_pending_and_snoozed_cards(self):
        for mute in (False, True):
            for snooze in (False, True):
                with self.subTest(mute=mute, snooze=snooze):
                    self.assertTrue(self.store.save({}))
                    self.reload()
                    self.planner.ensure_defaults()
                    self.enable()
                    card = self.planner.due()
                    if snooze:
                        self.assertTrue(self.planner.snooze(card.id)[0])
                    if mute:
                        ok, _ = self.planner.mute_today("water", occurrence_id=None if snooze else card.id)
                    else:
                        ok, message = self.planner.configure("water", enabled=False)
                        self.assertIn("关闭", message)
                    self.assertTrue(ok)
                    self.assertEqual(card.status, STATUS_EXPIRED)
                    self.assertIsNone(self.planner.summary()["pending"])
                    self.reload()
                    self.assert_inactive(card.id)
                    self.now += 3600
                    self.assertIsNone(self.planner.due())
                    self.assertEqual(self.water()["enabled"], mute)
                    self.assertEqual(self.water()["muted"], mute)

    def test_current_card_wins_over_another_plans_snooze(self):
        self.enable()
        self.enable("eyes")
        water = self.planner.due()
        self.assertTrue(self.planner.snooze(water.id)[0])
        eyes = self.planner.due()
        self.assertNotEqual(water.plan_id, eyes.plan_id)
        self.now += 600
        self.reload()
        self.assertEqual(self.planner.due().id, eyes.id)
        self.assertEqual(self.planner.summary()["pending"]["id"], eyes.id)
        self.assertFalse(self.planner.mute_today("water", occurrence_id=eyes.id)[0])
        self.assertTrue(self.planner.dismiss(eyes.id)[0])
        self.assertEqual(self.planner.due().plan_id, water.plan_id)
        self.assertEqual(sum(o.status == STATUS_DUE for o in self.planner.occurrences.values()), 1)

    def test_stale_card_cannot_be_completed_before_the_next_tick(self):
        self.enable(interval_minutes=15)
        card = self.planner.due()
        self.now += STALE_AFTER_S + 1
        self.assert_inactive(card.id)
        self.assertEqual(card.status, STATUS_EXPIRED)
        self.assertIsNone(self.planner.due())
        self.now += 15 * 60
        self.assertNotEqual(self.planner.due().id, card.id)

    def test_snooze_does_not_survive_sleep(self):
        self.enable(interval_minutes=60)
        card = self.planner.due()
        self.planner.snooze(card.id)
        self.now += 600 + STALE_AFTER_S + 1
        self.reload()
        self.assertIsNone(self.planner.due())
        self.assertEqual(self.planner.occurrences[card.id].status, STATUS_EXPIRED)

    def test_snooze_does_not_cross_window_end_or_midnight(self):
        self.now = datetime(2026, 10, 29, 17, 50).timestamp()
        self.enable()
        card = self.planner.due()
        self.assertNotIn("10 分钟后", self.planner.snooze(card.id)[1])
        self.assertEqual(card.status, STATUS_EXPIRED)
        self.enable("eyes", windows=[(23 * 60, 60)], weekdays=[4])
        self.now = datetime(2026, 10, 29, 23, 55).timestamp()
        card = self.planner.due()
        self.planner.snooze(card.id)
        self.assertEqual(card.status, STATUS_EXPIRED)
        self.now += 600
        self.assertIsNone(self.planner.due())

    def test_overnight_window_uses_start_weekday_and_new_day_quota(self):
        self.now = datetime(2026, 10, 29, 23, 59).timestamp()
        self.enable(windows=[(23 * 60, 60)], weekdays=[4], interval_minutes=15)
        card = self.planner.due()
        self.now += 60
        self.assertIsNone(self.planner.summary()["pending"])
        self.assert_inactive(card.id)
        self.assertEqual(self.water()["used_today"], 0)
        self.now += 15 * 60
        self.assertNotEqual(self.planner.due().id, card.id)

    def test_edit_preserves_today_mute_until_local_midnight(self):
        self.now = datetime(2026, 10, 29, 23, 59).timestamp()
        self.enable(windows=[(23 * 60, 60)], weekdays=[4])
        self.assertTrue(self.planner.mute_today("water")[0])
        self.enable(interval_minutes=30, daily_display_cap=2)
        self.reload()
        plan = self.water()
        self.assertTrue(plan["muted"])
        self.assertEqual((plan["interval_minutes"], plan["daily_cap"]), (30, 2))
        self.now += 60
        self.assertFalse(self.water()["muted"])
        self.assertIsNotNone(self.planner.due())

    def test_no_extra_snooze_when_plan_or_global_quota_is_used(self):
        self.enable(daily_display_cap=1)
        card = self.planner.due()
        self.assertNotIn("10 分钟后", self.planner.snooze(card.id)[1])
        self.assertEqual(card.status, STATUS_EXPIRED)
        self.enable("eyes", daily_display_cap=8, interval_minutes=15)
        for _ in range(GLOBAL_DAILY_CAP - 2):
            self.assertTrue(self.planner.dismiss(self.planner.due().id)[0])
            self.now += 15 * 60
        card = self.planner.due()
        self.assertNotIn("10 分钟后", self.planner.snooze(card.id)[1])
        self.now += 600
        self.assertIsNone(self.planner.due())

    def test_legacy_disabled_old_and_duplicate_pending_cards_are_retired(self):
        self.enable()
        self.enable("eyes")
        data = self.store.load()
        legacy = []
        for kind, status, age in (("stretch", STATUS_DUE, 20), ("water", STATUS_DUE, 86400),
                                  ("water", STATUS_DUE, 40), ("eyes", STATUS_DUE, 30),
                                  ("stretch", STATUS_SCHEDULED, 601)):
            legacy.append({
                "id": f"old-{age}", "plan_id": self.planner.plan_for(kind).id,
                "local_date": datetime.fromtimestamp(self.now - age).date().isoformat(),
                "scheduled_at": self.now - age, "status": status,
                "snooze_count": int(status == STATUS_SCHEDULED),
            })
        data["occurrences"] = legacy
        self.assertTrue(self.store.save(data))
        self.reload()
        self.assertIn(self.planner.due().id, {"old-30", "old-40"})
        self.assertEqual(sum(o.status == STATUS_DUE for o in self.planner.occurrences.values()), 1)
        for age in (20, 86400, 601):
            self.assertEqual(self.planner.occurrences[f"old-{age}"].status, STATUS_EXPIRED)

    def test_invalid_settings_are_atomic_and_save_error_is_reported(self):
        plan = self.planner.plan_for("water")
        before = self.planner.summary()
        for fields in ({"daily_display_cap": 9}, {"weekdays": []}, {"windows": [(60, 60)]}):
            ok, _ = self.planner.configure("water", enabled=True, interval_minutes=20, **fields)
            self.assertFalse(ok)
            self.assertEqual(self.planner.summary(), before)
        with patch.object(self.store, "save", return_value=False):
            ok, message = self.planner.configure("water", enabled=True, interval_minutes=25)
            self.assertFalse(ok)
            self.assertIn("保存失败", message)
            self.assertEqual(self.planner.summary(), before)
        self.enable(interval_minutes=25)
        self.assertTrue(plan.enabled)
        self.assertEqual(plan.interval_minutes, 25)
        self.enable("eyes", interval_minutes=90, daily_display_cap=7)
        self.reload()
        self.assertEqual(self.water()["interval_minutes"], 25)
        eyes = next(p for p in self.planner.summary()["plans"] if p["kind"] == "eyes")
        self.assertEqual((eyes["enabled"], eyes["interval_minutes"], eyes["daily_cap"]), (True, 90, 7))

    def test_failed_mute_still_closes_in_this_session(self):
        self.enable()
        card = self.planner.due()
        with patch.object(self.store, "save", return_value=False):
            ok, message = self.planner.mute_today("water", occurrence_id=card.id)
            self.assertFalse(ok)
            self.assertIn("保存失败", message)
            self.assertIsNone(self.planner.due())
            self.assertTrue(self.water()["muted"])
        self.assert_inactive(card.id)

    def test_window_start_and_clock_rollback_bypass_empty_scan_cache(self):
        self.enable()
        opening = datetime(2026, 10, 29, 9).timestamp()
        self.now = opening - .125
        self.assertIsNone(self.planner.due())
        self.now = opening
        first = self.planner.due()
        self.assertIsNotNone(first)
        self.now -= 60
        self.assertIsNone(self.planner.due())
        self.assert_inactive(first.id)
        self.now = opening
        self.assertIsNone(self.planner.due())
        self.now += 3600
        self.assertIsNotNone(self.planner.due())

    def test_dismiss_overdue_card_does_not_trigger_immediate_replacement(self):
        self.enable(interval_minutes=15)
        first = self.planner.due()
        self.now += 20 * 60
        self.assertTrue(self.planner.dismiss(first.id)[0])
        self.assertIsNone(self.planner.due())
        self.reload()
        self.now += 15 * 60
        self.assertIsNotNone(self.planner.due())

    def test_failed_disable_keeps_card_closed_but_warns_about_restart(self):
        self.enable()
        card = self.planner.due()
        with patch.object(self.store, "save", return_value=False):
            ok, message = self.planner.configure("water", enabled=False)
            self.assertFalse(ok)
            self.assertIn("保存失败", message)
            self.assertFalse(self.water()["enabled"])
            self.assertIsNone(self.planner.due())
        self.assert_inactive(card.id)
        self.reload()
        self.assertTrue(self.water()["enabled"])

    def test_legacy_snooze_still_fires_ten_minutes_after_scheduled_at(self):
        self.enable()
        plan = self.planner.plan_for("water")
        data = self.store.load()
        data["occurrences"] = [{
            "id": "legacy", "plan_id": plan.id, "status": STATUS_SCHEDULED,
            "local_date": "2026-10-29", "scheduled_at": self.now - 599, "snooze_count": 1,
        }]
        self.assertTrue(self.store.save(data))
        self.reload()
        self.assertIsNone(self.planner.due())
        self.now += 1
        card = self.planner.due()
        self.assertNotEqual(card.id, "legacy")
        self.assertEqual(card.snooze_count, 1)
        self.assertEqual(self.water()["used_today"], 2)
        self.assert_inactive("legacy")

    def test_frame_polling_reuses_card_and_does_not_rescan_history(self):
        class History(dict):
            def values(self):
                raise AssertionError("同一张卡轮询时不应扫描全部记录")

        self.enable()
        card = self.planner.due()
        with patch.object(self.planner, "occurrences", History(self.planner.occurrences)):
            for _ in range(60):
                self.now += 1 / 60
                self.assertEqual(self.planner.due().id, card.id)
        self.assertEqual(self.water()["used_today"], 1)
