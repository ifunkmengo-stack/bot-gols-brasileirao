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
        self.now += 5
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

    def test_repeated_failures_honor_large_retry_after_and_check_live_recovery(self):
        self.answer = TelegramError(429, 320)
        self.assertFalse(self.cycle())
        self.now += 300
        self.assertFalse(self.cycle())
        self.assertEqual(len(self.calls), 1)
        self.now += 32
        self.answer = TelegramError(503)
        for delay in (5, 5, 5, 5):
            self.assertFalse(self.cycle())
            stored = self.db.execute("SELECT value FROM meta WHERE key='goal_retry_health'").fetchone()[0]
            resume, previous = map(int, stored.split(","))
            self.assertEqual(previous, delay)
            self.assertGreaterEqual(resume, self.now + delay)
            self.now = max(resume + 1, self.now + 31)
        self.assertEqual(self.fixture.goal(), (None, 1))

    def test_fresh_absence_can_release_one_proved_event_during_503(self):
        import canal_publico
        from unittest.mock import Mock
        event, attempted = self.db.execute("SELECT event,attempted_at FROM send_attempts").fetchone()
        row = {"event": event, "attempted_at": attempted}
        with patch.object(canal_publico, "_active_receipts", (Mock(is_alive=lambda: True), self.health)):
            canal_publico.pause_sends(self.db, TelegramError(503), self.now - 30)
            self.assertFalse(self.health.permit(self.db, row, self.now - 20))
            canal_publico.extend_deadline(self.db, "goal_write_retry_after", self.now + 10)
            self.assertFalse(self.health.permit(self.db, row, self.now))
            self.now += 11
            self.assertTrue(self.health.permit(self.db, row, self.now))
            self.assertFalse(self.health.permit(self.db, row, self.now))
            self.assertFalse(canal_publico.hold_new_goal(self.db, event))
            self.assertIsNone(self.db.execute("SELECT value FROM meta WHERE key='goal_proven_retry'").fetchone())

    def test_proved_absence_does_not_wait_two_minutes_after_failed_send(self):
        import canal_publico
        from unittest.mock import Mock

        event, attempted = self.db.execute("SELECT event,attempted_at FROM send_attempts").fetchone()
        row = {"event": event, "attempted_at": attempted}
        canal_publico.pause_sends(self.db, TelegramError(503), attempted)
        with patch.object(canal_publico, "_active_receipts", (Mock(is_alive=lambda: True), self.health)):
            self.now = attempted + recibos.GRACE + 1
            self.assertFalse(self.health.permit(self.db, row, attempted + recibos.GRACE - 1))
            self.assertTrue(self.health.permit(self.db, row, self.now))
            self.assertFalse(self.health.permit(self.db, row, self.now))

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

    def test_only_the_active_sender_worker_can_hold_unattempted_goals(self):
        import canal_publico
        from unittest.mock import Mock
        worker = Mock()
        worker.is_alive.return_value = True
        with patch.object(canal_publico, "_active_receipts", (worker, self.health)):
            self.assertFalse(canal_publico.hold_new_goal(self.db))
            canal_publico.pause_sends(self.db, TelegramError(503), self.now)
            self.assertTrue(canal_publico.hold_new_goal(self.db))
            self.assertFalse(self.health.check(self.db))
            self.assertEqual(self.calls, [])
            self.now += 17
            self.assertTrue(self.health.check(self.db))
            self.assertFalse(canal_publico.hold_new_goal(self.db))
            self.assertFalse(self.health.check(self.db))
            self.assertEqual(self.calls, ["getMe"])
            canal_publico.pause_sends(self.db, TelegramError(503), self.now)
            worker.is_alive.return_value = False
            self.assertFalse(canal_publico.hold_new_goal(self.db))
        self.assertFalse(canal_publico.hold_new_goal(self.db))

    def test_first_post_can_recover_when_getme_alone_fails(self):
        import canal_publico
        from unittest.mock import Mock
        self.db.execute("CREATE TABLE goal_delivery_times(goal_id INTEGER PRIMARY KEY,first_attempt INTEGER)")
        self.db.execute("INSERT INTO goals(id,msg,uncertain) VALUES(21,NULL,0),(22,NULL,0),(23,NULL,0)")
        self.db.execute("INSERT INTO goal_delivery_times VALUES(23,999)")
        self.db.commit()
        with patch.object(canal_publico, "_active_receipts", (Mock(is_alive=lambda: True),self.health)):
            canal_publico.pause_sends(self.db,TelegramError(503),self.now)
            self.assertTrue(canal_publico.hold_new_goal(self.db,21))
            for _ in range(3):
                self.now += 6
                canal_publico.pause_sends(self.db,TelegramError(503),self.now,probe=True)
            self.assertTrue(canal_publico.hold_new_goal(self.db,23))  # Has a previous attempt
            self.assertFalse(canal_publico.hold_new_goal(self.db,21))
            self.assertTrue(canal_publico.hold_new_goal(self.db,22))
            with self.db:
                canal_publico.acknowledge_send(self.db,self.now)
            self.assertFalse(canal_publico.hold_new_goal(self.db,22))
            self.assertEqual(self.fixture.goal(), (None,1))

    def test_provider_retry_after_prevents_first_write_even_after_another_ack(self):
        import canal_publico
        from unittest.mock import Mock
        self.db.execute("CREATE TABLE goal_delivery_times(goal_id INTEGER PRIMARY KEY,first_attempt INTEGER)")
        self.db.execute("INSERT INTO goals(id,msg,uncertain) VALUES(21,NULL,0)")
        self.db.commit()
        with patch.object(canal_publico, "_active_receipts", (Mock(is_alive=lambda: True),self.health)):
            canal_publico.pause_sends(self.db,TelegramError(429,180),self.now,probe=True)
            self.now += 170
            with self.db: canal_publico.acknowledge_send(self.db,self.now)
            self.assertTrue(canal_publico.hold_new_goal(self.db,21))
            self.now += 12
            self.assertFalse(canal_publico.hold_new_goal(self.db,21))

    def test_slow_public_read_does_not_block_read_only_health_probe(self):
        import sqlite3
        import tempfile
        import threading
        import time
        from pathlib import Path
        from types import SimpleNamespace
        import canal_publico

        public_started = threading.Event()
        release_read = threading.Event()
        recovery = threading.Event()
        health_done = threading.Event()
        calls = []

        def telegram(method):
            if not public_started.wait(3):
                raise AssertionError("leitura do canal não iniciou")
            calls.append(method)
            return {"id": 123, "is_bot": True}

        def delayed_read(*args):
            public_started.set()
            release_read.wait(5)
            return None

        def finish_single_iteration(_):
            if threading.current_thread().name == "saude-bot-telegram":
                health_done.set()
            raise SystemExit

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "gols.sqlite3"
            with sqlite3.connect(path) as copy:
                self.db.backup(copy)
                canal_publico.pause_sends(copy, TelegramError(503), 900)
            health = RetryHealth(SimpleNamespace(call=telegram), clock=lambda: 1200)
            self.assertFalse(health.permit(self.db, {"event": 9, "attempted_at": 1000}, 1180))
            with (patch.object(recibos, "public_evidence", side_effect=delayed_read),
                  patch.object(recibos, "watch_held", return_value=None),
                  patch.object(recibos, "time", SimpleNamespace(time=time.time, sleep=finish_single_iteration))):
                thread = recibos.start(path, -10085, "canal", recovery.set, retry_health=health)
                try:
                    self.assertTrue(public_started.wait(3))
                    self.assertTrue(recovery.wait(3), "getMe esperou a consulta pública terminar")
                    self.assertEqual(calls, ["getMe"])
                    with sqlite3.connect(path) as check:
                        self.assertEqual(check.execute("SELECT msg,uncertain FROM goals WHERE id=9").fetchone(), (None, 1))
                        self.assertIsNone(canal_publico.send_cooldown(check))
                finally:
                    release_read.set()
                    thread.join(4)
                    self.assertTrue(health_done.wait(4))

    def test_probe_retries_confirmed_demand_without_another_public_read(self):
        self.answer = TelegramError(503)
        self.assertFalse(self.cycle())
        self.assertEqual(self.calls, ["getMe"])
        self.now += 6
        self.answer = {"is_bot": True, "id": 123}
        self.assertTrue(self.health.check(self.db))
        self.assertEqual(self.calls, ["getMe", "getMe"])
        self.assertFalse(self.health.check(self.db))
        self.assertEqual(self.fixture.goal(), (None, 1))
