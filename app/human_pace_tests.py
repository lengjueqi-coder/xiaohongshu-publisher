"""拟人节奏、验证冷却与频率上限的单测。"""
import json
import time
import unittest

import human_pace


class FakeDB:
    def __init__(self, attempts):
        self.attempts = attempts

    def execute(self, sql, params=()):
        return self

    def fetchall(self):
        return [(json.dumps(self.attempts),)]


class FakeApp:
    def __init__(self, attempts=None, settings=None):
        self.settings = dict(settings or {})
        self.attempts = attempts or []

    def db_get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def db_set_setting(self, key, value):
        self.settings[key] = value

    def db_connection(self):
        db = FakeDB(self.attempts)

        class Ctx:
            def __enter__(self_inner):
                return db

            def __exit__(self_inner, *args):
                return False

        return Ctx()

    def now_iso(self):
        return "2026-12-15T22:00:00"


def stamp(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - seconds_ago))


class ConfigTests(unittest.TestCase):
    def test_only_known_values_are_merged(self):
        app = FakeApp(settings={"human_pace": {"hover_ms": 500, "unknown": 1, "typo_rate": -1}})
        pace = human_pace.config(app)
        self.assertEqual(pace["hover_ms"], 500)
        self.assertNotIn("unknown", pace)
        self.assertEqual(pace["typo_rate"], human_pace.DEFAULTS["typo_rate"], "负值要退回默认")

    def test_broken_payload_falls_back_to_defaults(self):
        app = FakeApp(settings={"human_pace": "not-a-dict"})
        self.assertEqual(human_pace.config(app), human_pace.DEFAULTS)


class CooldownTests(unittest.TestCase):
    def test_cooldown_blocks_until_it_expires(self):
        app = FakeApp()
        human_pace.start_cooldown(app, "Profile 814", minutes=10)
        self.assertGreater(human_pace.cooldown_remaining(app, "Profile 814"), 500)
        with self.assertRaisesRegex(ValueError, "冷却中"):
            human_pace.ensure_allowed(app, "Profile 814")
        human_pace.clear_cooldown(app, "Profile 814")
        self.assertEqual(human_pace.cooldown_remaining(app, "Profile 814"), 0)
        human_pace.ensure_allowed(app, "Profile 814")

    def test_expired_cooldown_does_not_block(self):
        app = FakeApp(settings={"captcha_cooldown_until:Profile 814": time.time() - 5})
        human_pace.ensure_allowed(app, "Profile 814")


class LimitTests(unittest.TestCase):
    def _submit(self, seconds_ago):
        return {"action": "submit", "result": "captcha", "at": stamp(seconds_ago)}

    def test_hourly_limit_stops_extra_attempts(self):
        app = FakeApp(attempts=[self._submit(60), self._submit(120)])
        with self.assertRaisesRegex(ValueError, "本小时"):
            human_pace.ensure_allowed(app, "Profile 814")

    def test_old_attempts_do_not_count(self):
        app = FakeApp(attempts=[self._submit(7200), self._submit(7300)])
        human_pace.ensure_allowed(app, "Profile 814")

    def test_daily_limit_stops_after_many_attempts(self):
        app = FakeApp(attempts=[self._submit(4000 + i * 900) for i in range(6)])
        with self.assertRaisesRegex(ValueError, "今天"):
            human_pace.ensure_allowed(app, "Profile 814")

    def test_other_actions_are_not_counted(self):
        app = FakeApp(attempts=[{"action": "refresh", "at": stamp(30)}] * 5)
        human_pace.ensure_allowed(app, "Profile 814")

    def test_queue_waits_for_hourly_allowance_instead_of_starting_the_form(self):
        app = FakeApp(attempts=[self._submit(60), self._submit(120), self._submit(4000)])
        self.assertAlmostEqual(human_pace.next_attempt_in(app, "Default"), 3480, delta=2)
        with self.assertRaisesRegex(ValueError, "本小时"):
            human_pace.ensure_allowed(app, "Default")

    def test_daily_cap_and_cooldown_can_outlast_shorter_group_gap(self):
        app = FakeApp(attempts=[self._submit(4000 + i * 900) for i in range(6)])
        self.assertAlmostEqual(human_pace.next_attempt_in(app, "Default"), 86400-8500, delta=2)
        app.attempts.clear()
        human_pace.start_cooldown(app, "Default", 10)
        self.assertAlmostEqual(human_pace.next_attempt_in(app, "Default"), 600, delta=2)
        human_pace.clear_cooldown(app, "Default")
        self.assertEqual(human_pace.next_attempt_in(app, "Default"), 0)


class LogTests(unittest.TestCase):
    def test_actions_are_recorded_with_time(self):
        app = FakeApp()
        human_pace.note(app, "Profile 814", "submit-captcha", "human-click")
        rows = human_pace.recent(app, "Profile 814")
        self.assertEqual(rows[-1]["action"], "submit-captcha")
        self.assertEqual(rows[-1]["at"], "2026-12-15T22:00:00")


if __name__ == "__main__":
    unittest.main()
