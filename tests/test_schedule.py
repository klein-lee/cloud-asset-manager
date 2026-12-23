import unittest
from datetime import datetime, timezone
from backend import schedule

def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)

class DailyScheduleTests(unittest.TestCase):
    def test_legacy_settings(self):
        self.assertEqual(schedule.mode({"interval":"24"}),"interval")
        self.assertEqual(schedule.mode({"interval":"0"}),"off")
        self.assertEqual(schedule.public({"interval":"24"})["daily_time"],"09:00")

    def test_daily_time_and_restart(self):
        s={"schedule_mode":"daily","daily_time":"09:00","interval":"24"}
        self.assertIsNone(schedule.daily_slot(s,utc("2026-12-20T00:59:59")))
        self.assertEqual(schedule.daily_slot(s,utc("2026-12-20T01:00:00")),"2026-12-20")
        s["last_daily_date"]="2026-12-20"
        self.assertIsNone(schedule.daily_slot(s,utc("2026-12-20T15:59:59")))
        self.assertIsNone(schedule.daily_slot(s,utc("2026-12-20T16:00:00")))
        self.assertEqual(schedule.daily_slot(s,utc("2026-12-21T01:00:00")),"2026-12-21")

    def test_configuration_after_due_does_not_launch_immediately(self):
        s={"schedule_mode":"daily","daily_time":"09:00","schedule_effective_at":"2026-12-20T07:30:00+00:00"}
        self.assertIsNone(schedule.daily_slot(s,utc("2026-12-20T07:31:00")))
        self.assertEqual(schedule.daily_slot(s,utc("2026-12-21T01:00:12")),"2026-12-21")
        s["daily_time"]="16:00"
        self.assertEqual(schedule.daily_slot(s,utc("2026-12-20T08:00:00")),"2026-12-20")

    def test_off_and_interval_not_daily(self):
        for mode in ["off","interval"]:
            self.assertIsNone(schedule.daily_slot({"schedule_mode":mode},utc("2026-12-20T01:00:00")))

if __name__=="__main__":
    unittest.main()
