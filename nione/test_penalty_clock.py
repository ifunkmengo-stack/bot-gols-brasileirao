import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from penalty_clock import deadline_for


class PenaltyClockTests(unittest.TestCase):
    def setUp(self):
        self.award = 1795966762  # 2026-11-29 12:39:22 in Brasília.
        self.original = Mock(return_value=123)
        self.lances = SimpleNamespace(
            PENALTY_WINDOW=180, reported_time=lambda t: self.award if t else None,
            minute=lambda m: int(m) if m else None, playing=lambda f: f["playing"],
            penalty_deadline=self.original)

    def deadline(self, basis, clock, age, second=56, created="recorded", playing=True):
        fixture = dict(_penalty_clock_basis=basis, matchMinute=str(clock), playing=playing)
        with patch.dict(sys.modules, {"lances": self.lances}):
            return deadline_for(fixture, 48, second, created, self.award + age)

    def test_rb_leipzig_var_award_after_103_and_143_seconds(self):
        for age, clock in [(0,49), (103,51), (143,52), (179,52), (208,53)]:
            deadline = self.deadline("display", clock, age)
            self.assertEqual(deadline > self.award + age, age < 180)
            self.assertLessEqual(deadline, self.award + 180)

    def test_official_league_report_expires_even_if_still_queued(self):
        self.original.return_value = self.award + 180
        with patch.dict(sys.modules, {"lances": self.lances}):
            result = deadline_for({"_award_source": "bundesliga"}, 52, 0, "recorded", self.award + 9)
        self.assertEqual(result, self.award + 12)

    def test_other_clock_bases_and_future_or_stopped_clock(self):
        self.assertEqual(self.deadline("display", 52, 143), self.deadline("elapsed", 51, 143))
        self.assertLessEqual(self.deadline("display", 55, 35), self.award + 35)
        self.assertEqual(self.deadline("display", 42, 10), 0)
        self.assertEqual(self.deadline("display", 49, 10, playing=False), 0)
        self.assertEqual(self.deadline("display", 49, -30), 0)

    def test_estimated_or_incomplete_timestamps_keep_original_behavior(self):
        for basis, created, second in [(None, "estimated", 0), ("display", None, 56),
                                        ("elapsed", "recorded", None)]:
            self.assertEqual(self.deadline(basis, 51, 103, second, created), 123)
        self.assertEqual(self.original.call_count, 3)
