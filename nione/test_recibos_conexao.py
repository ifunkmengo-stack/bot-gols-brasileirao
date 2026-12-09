import sqlite3
import unittest
from email.utils import formatdate
from urllib.error import HTTPError
from unittest.mock import patch

import recibos


def unavailable(code=503, headers=None):
    return HTTPError("https://t.me/", code, "indisponível", headers or {}, None)


class PublicEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(anchor=20, text="Gol do Celta", attempted_at=1000)
        self.known = {20: "Gol anterior"}
        self.history = recibos.ChannelPage("canal")
        self.history.posts[20] = ("Gol anterior", 950)
        self.history.peers[20] = 85
        self.missing = recibos.ChannelPage("canal")
        self.missing.errors.append("Post not found")
        self.paths = {
            "s/canal?after=19": self.history, "s/canal": self.history,
            "s/canal/20": self.history, "canal/21?embed=1": self.missing,
        }

    def read(self, path, username):
        result = self.paths[path]
        if isinstance(result, Exception):
            raise result
        return result, 1100

    def check(self):
        return recibos.public_evidence("canal", -10085, self.row, self.known, self.read)

    def test_exact_embed_is_enough_when_every_listing_is_down(self):
        for path in self.paths:
            self.paths[path] = unavailable()
        post = recibos.ChannelPage("canal")
        post.posts[21] = ("Gol do Celta", 1001)
        self.paths["canal/21?embed=1"] = post
        with self.assertRaises(HTTPError):
            self.check()
        post.peers[21] = 85
        self.assertEqual(self.check(), ("found", 21, 1001))
        # If two IDs carry the same text and time window, neither can be bound.
        post.posts[22] = post.posts[21]
        post.peers[22] = 85
        self.assertIsNone(self.check())

    def test_centered_history_can_replace_failed_history_for_tail(self):
        self.paths["s/canal?after=19"] = unavailable()
        self.assertEqual(self.check(), ("tail", (20, 1100, 1100)))
        self.paths["s/canal/20"] = unavailable()
        with self.assertRaises(HTTPError):
            self.check()

    def test_unsynchronized_other_view_invalidates_tail(self):
        extra = recibos.ChannelPage("canal")
        extra.posts[21] = ("Outra publicação", 1003)
        extra.peers[21] = 85
        self.paths["s/canal/20"] = extra
        self.assertIsNone(self.check())

    def test_known_later_receipt_can_prove_absence_despite_listing_errors(self):
        self.paths["s/canal?after=19"] = self.paths["s/canal/20"] = unavailable()
        self.history.posts[21] = ("Próxima publicação", 1050)
        self.history.peers[21] = 85
        self.known[21] = "Próxima publicação"
        self.assertEqual(self.check(), ("absent", None))


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE meta(key PRIMARY KEY,value); INSERT INTO meta VALUES('destination','-10085');
            CREATE TABLE send_attempts(kind,event,preceding_msg,attempted_at);
            INSERT INTO send_attempts VALUES('goals',3,20,1000),('incidents',1,20,999);
            CREATE TABLE goals(id PRIMARY KEY,msg,sent,uncertain,cancelled,review_at,correction);
            INSERT INTO goals VALUES(2,20,'anterior',0,0,NULL,NULL),(3,NULL,NULL,1,0,NULL,NULL);
            CREATE VIEW selected_goals AS SELECT * FROM goals;
            CREATE TABLE incidents(id PRIMARY KEY,kind,msg,sent,uncertain);
            INSERT INTO incidents VALUES(1,'penalty',NULL,NULL,1);
        """)
        recibos.setup(self.db)
        recibos.remember(self.db, "goals", 3, "gol")
        self.db.commit()

    def check(self, now):
        return recibos.reconcile_one(self.db, "canal", -10085, now=now, include_incidents=False)

    def test_transient_failures_never_force_five_minute_wait(self):
        with patch.object(recibos, "public_evidence", side_effect=unavailable()) as check:
            for stamp in (1050, 1065, 1095, 1125, 1155, 1185):
                with self.assertRaises(HTTPError):
                    self.check(stamp)
            self.assertEqual(check.call_count, 6)
            self.assertEqual(self.db.execute("SELECT next_check FROM goal_receipt_checks WHERE event=3").fetchone()[0], 1215)
            self.assertTrue(all(call.args[2]["kind"] == "goals" for call in check.call_args_list))
        self.assertEqual(self.db.execute("SELECT uncertain FROM goals WHERE id=3").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM penalty_receipt_checks").fetchone()[0], 0)

    def test_each_new_send_gets_its_own_backoff(self):
        self.db.execute("UPDATE goal_receipt_checks SET checks=7,next_check=1500 WHERE event=3")
        recibos.remember(self.db, "goals", 3, "gol")
        def schedule():
            return tuple(self.db.execute(
                "SELECT attempted_at,checks,next_check FROM goal_receipt_checks WHERE event=3").fetchone())
        self.assertEqual(schedule(), (1000,7,1500))
        self.db.execute("UPDATE send_attempts SET attempted_at=1200 WHERE kind='goals'")
        recibos.remember(self.db, "goals", 3, "gol")
        self.assertEqual(schedule(), (1200,0,0))

    def test_upgrade_caps_old_check_without_shortening_global_cooldown_or_proof(self):
        now = self.db.execute("SELECT unixepoch()").fetchone()[0]
        self.db.execute("UPDATE goal_receipt_checks SET next_check=? WHERE event=3", (now+298,))
        self.db.execute("INSERT INTO goal_receipt_tails VALUES(3,1000,20,20,1050,NULL)")
        self.db.execute("INSERT INTO meta VALUES('public_reads_resume',?)",(str(now+600),))
        recibos.setup(self.db)
        wait = self.db.execute("SELECT next_check FROM goal_receipt_checks WHERE event=3").fetchone()[0]-now
        self.assertIn(wait,(30,31))
        self.assertEqual(self.db.execute("SELECT first_seen FROM goal_receipt_tails WHERE event=3").fetchone()[0],1050)
        self.assertFalse(self.check(now+299))

    def test_rate_limit_is_shared_and_persisted_until_retry_after(self):
        with patch.object(recibos, "public_evidence", side_effect=unavailable(429, {"Retry-After":"119"})) as check:
            with self.assertRaises(HTTPError):
                self.check(1050)
            self.assertFalse(self.check(1168))
            self.assertEqual(check.call_count, 1)
        with patch.object(recibos, "public_evidence", return_value=None) as check:
            self.assertFalse(self.check(1169))
            check.assert_called_once()
        self.assertEqual(recibos.retry_delay(unavailable(503, {"Retry-After":formatdate(1250, usegmt=True)}), 1200), 51)
        self.assertEqual(recibos.retry_delay(unavailable(429), 1200), 60)

    def test_public_timestamp_is_written_for_real_confirmed_id(self):
        self.db.execute("CREATE TABLE goal_delivery_times(goal_id PRIMARY KEY,telegram_date)")
        self.db.execute("INSERT INTO goal_delivery_times VALUES(3,NULL)")
        self.db.commit()
        with patch.object(recibos, "public_evidence", return_value=("found",21,1002)):
            self.assertTrue(self.check(1050))
        self.assertEqual(tuple(self.db.execute("SELECT msg,uncertain FROM goals WHERE id=3").fetchone()), (21,0))
        self.assertEqual(self.db.execute("SELECT telegram_date FROM goal_delivery_times WHERE goal_id=3").fetchone()[0], 1002)
