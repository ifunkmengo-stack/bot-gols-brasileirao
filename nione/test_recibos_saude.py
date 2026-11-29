import unittest
from unittest.mock import patch

import recibos
import test_recibos
from canal_publico import RetryHealth


class TelegramError(Exception):
    def __init__(self, code, retry=0):
        self.code = code
        self.retry = retry


class SaudeAntesDeReenviar(unittest.TestCase):
    def setUp(self):
        fixture = test_recibos.RecibosTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.db = fixture.db
        self.now = 1200
        self.calls = []
        self.answer = {"id": 100, "is_bot": True}
        self.health = RetryHealth(self, clock=lambda: self.now)
        self.decision = ("absent", None)

    def call(self, method):
        self.assertFalse(self.db.in_transaction, "getMe deve acontecer fora da transação")
        self.assertEqual(method, "getMe")
        self.calls.append(method)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def cycle(self):
        with patch.object(recibos, "public_evidence", return_value=self.decision):
            result = recibos.reconcile_one(self.db, "canal", -10085,
                                           now=self.now, retry_health=self.health)
        self.health.check(self.db)
        return result

    def test_failure_keeps_original_attempt_and_clock_across_restart(self):
        self.answer = TelegramError(503)
        self.assertFalse(self.cycle())
        self.assertEqual(self.fixture.goal(), (None, 1))
        self.assertEqual(self.calls, ["getMe"])
        self.health = RetryHealth(self, clock=lambda: self.now)
        self.now += 15
        self.assertFalse(self.cycle())
        self.assertEqual(len(self.calls), 1)
        self.now += 35
        self.answer = {"id": 123, "is_bot": True}
        self.assertFalse(self.cycle())
        self.assertEqual(self.db.execute("SELECT attempted_at FROM send_attempts").fetchone()[0], 1000)
        self.assertEqual(self.fixture.goal(), (None, 1))
        self.assertEqual(len(self.calls), 2)
        self.now += 3
        self.assertTrue(self.cycle())
        self.assertEqual(self.fixture.goal(), (None, 0))
        self.assertEqual(self.db.execute("SELECT count(*) FROM send_attempts").fetchone()[0], 0)
        self.assertFalse(self.cycle())
        self.assertEqual(len(self.calls), 2)

    def test_new_channel_read_can_recover_receipt_after_probe(self):
        self.assertFalse(self.cycle())
        self.assertEqual(self.calls, ["getMe"])
        self.decision = ("found", 184, 1003)
        self.now += 3
        self.assertTrue(self.cycle())
        self.assertEqual(self.fixture.goal(), (184, 0))

    def test_repeated_failures_honor_large_retry_after_and_cap_local_backoff(self):
        self.answer = TelegramError(429, 320)
        self.assertFalse(self.cycle())
        self.now += 300
        self.assertFalse(self.cycle())
        self.assertEqual(len(self.calls), 1)
        self.now += 32
        self.answer = TelegramError(503)
        for delay in (30, 60, 120, 120):
            self.assertFalse(self.cycle())
            stored = self.db.execute("SELECT value FROM meta WHERE key='goal_retry_health'").fetchone()[0]
            resume, previous = map(int, stored.split(","))
            self.assertEqual(previous, delay)
            self.assertGreaterEqual(resume, self.now + delay)
            self.now = resume + 5
        self.assertEqual(self.fixture.goal(), (None, 1))

    def test_no_probe_for_inconclusive_or_positive_evidence(self):
        self.decision = None
        self.assertFalse(self.cycle())
        self.decision = ("found", 125, 1004)
        self.now += 90
        self.assertTrue(self.cycle())
        self.assertEqual(self.fixture.goal(), (125, 0))
        self.assertFalse(self.cycle())
        self.assertEqual(self.calls, [])

    def test_tail_alone_does_not_call_bot_api(self):
        self.decision = ("tail", (110, self.now, self.now))
        self.assertFalse(self.cycle())
        self.assertEqual(self.calls, [])
        self.now += recibos.TAIL_INTERVAL
        self.decision = ("tail", (110, self.now, self.now))
        self.assertFalse(self.cycle())
        self.assertEqual(self.calls, ["getMe"])
        self.assertEqual(self.fixture.goal(), (None, 1))
        self.now += 3
        self.decision = ("tail", (110, self.now, self.now))
        self.assertTrue(self.cycle())

    def test_unexpected_response_is_not_health_evidence(self):
        self.answer = {"id": 7, "is_bot": False}
        self.assertFalse(self.cycle())
        self.assertEqual(self.fixture.goal(), (None, 1))
        self.assertEqual(self.db.execute("SELECT attempted_at FROM send_attempts").fetchone()[0], 1000)
