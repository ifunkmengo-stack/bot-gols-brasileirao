import base64
import json
import sqlite3
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from recibos import (ChannelPage, TAIL_INTERVAL, observe_site, penalty_retry_allowed,
                    reconcile_one, remember, setup)


class RecibosTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE meta(key,value); INSERT INTO meta VALUES('destination','-10085');
            CREATE TABLE send_attempts(kind,event,preceding_msg,attempted_at);
            INSERT INTO send_attempts VALUES('goals',9,110,1000);
            CREATE TABLE goals(id,msg,sent,uncertain,cancelled,review_at,correction);
            CREATE VIEW selected_goals AS SELECT * FROM goals;
            INSERT INTO goals VALUES(8,110,'GOL anterior',0,0,NULL,NULL),(9,NULL,NULL,1,0,NULL,NULL);
            CREATE TABLE incidents(id INTEGER PRIMARY KEY,kind,game,added,side,minute,award_second,
                publish_until,msg,sent,uncertain);
            CREATE TABLE games(id,h,a);
            CREATE TABLE selected_games(game,added,expires);
            CREATE TABLE verified_results(game);
            CREATE TABLE external_scores(game,added,source,h,a,checked);
            CREATE TABLE penalty_reports(incident,source,minute,second);
        """)
        setup(self.db)
        remember(self.db, "goals", 9, "GOL do Barcelona!\nDeportivo 1 x 3 Barcelona")
        self.db.commit()
        self.window = ChannelPage("canal")
        self.window.posts[110] = ("GOL anterior", 950)
        self.window.peers[110] = 85
        self.latest = self.window
        self.missing = ChannelPage("canal")
        self.missing.errors = ["Post not found", "Post not found"]
        self.seen = 1100
        self.requests = []

    def read(self, path, channel):
        self.requests.append(path)
        if path.endswith("embed=1"):
            return self.missing, self.seen
        return (self.window if "after=" in path else self.latest), self.seen

    def check(self):
        return reconcile_one(self.db, "canal", -10085, self.read, self.seen)

    def goal(self):
        return tuple(self.db.execute("SELECT msg,uncertain FROM goals WHERE id=9").fetchone())

    def tail(self):
        row = self.db.execute("""SELECT anchor,last_msg,attempted_at,first_seen,second_seen
            FROM goal_receipt_tails WHERE event=9""").fetchone()
        return tuple(row) if row else None

    def test_delayed_index_requires_two_independent_tail_observations(self):
        # The real Haaland post still appeared missing in both views 48s after acceptance.
        self.seen = 1048
        self.assertFalse(self.check())
        self.assertEqual(self.requests, ["s/canal?after=109", "s/canal", "canal/111?embed=1"])
        self.assertEqual(self.tail(), (110, 110, 1000, 1048, None))
        self.seen += TAIL_INTERVAL-1
        self.assertFalse(self.check())
        self.assertEqual(self.goal(), (None, 1))
        self.seen += 40
        self.assertTrue(self.check())
        self.assertEqual(self.goal(), (None, 0))
        self.assertEqual(self.tail(), (110, 110, 1000, 1048, self.seen))

    def test_tail_changes_restart_observation_but_receipt_chain_can_release_immediately(self):
        self.assertFalse(self.check())
        self.seen += TAIL_INTERVAL
        self.db.execute("INSERT INTO incidents(msg,sent) VALUES(111,'Cedo')")
        self.window.posts[111] = ("Cedo", 1020)
        self.window.peers[111] = 85
        self.db.commit()
        self.assertFalse(self.check())
        self.assertEqual(self.tail(), (110, 111, 1000, self.seen, None))
        self.seen += 35
        self.db.execute("INSERT INTO incidents(msg,sent) VALUES(112,'Posterior')")
        self.db.commit()
        self.window.posts[112] = ("Posterior", 1100)
        self.assertTrue(self.check())
        self.assertEqual(self.requests[-1], "s/canal?after=109")
        self.assertIsNone(self.tail())

    def test_inconclusive_read_drops_the_previous_observation(self):
        for failure in ("error", "incomplete"):
            with self.subTest(failure=failure):
                self.db.execute("UPDATE goal_receipt_checks SET next_check=0")
                self.db.commit()
                self.assertFalse(self.check())
                self.assertIsNotNone(self.tail())
                self.seen += TAIL_INTERVAL
                if failure == "error":
                    def unavailable(path, channel):
                        raise OSError("unavailable")
                    with self.assertRaises(OSError):
                        reconcile_one(self.db, "canal", -10085, unavailable, self.seen)
                else:
                    self.missing.errors = []
                    self.assertFalse(self.check())
                    self.missing.errors = ["Post not found"]
                self.assertIsNone(self.tail())
                self.assertEqual(self.goal(), (None, 1))
                self.seen += 300

    def test_new_attempt_cannot_inherit_previous_tail(self):
        self.assertFalse(self.check())
        self.seen += 200
        self.db.execute("UPDATE send_attempts SET attempted_at=1111")
        remember(self.db, "goals", 9, "Atualizado")
        self.db.commit()
        self.assertFalse(self.check())
        self.assertEqual(self.tail(), (110, 110, 1111, self.seen, None))
        self.assertEqual(self.goal(), (None, 1))

    def test_embed_can_identify_an_accepted_send_even_when_listing_lags(self):
        self.seen = 1048
        self.assertFalse(self.check())
        self.missing.posts[111] = ("GOL do Barcelona!\nDeportivo 1 x 3 Barcelona", 1002)
        self.missing.peers[111] = 85
        self.missing.errors = []
        self.seen += 20
        self.assertTrue(self.check())
        self.assertEqual(self.goal(), (111, 0))
        self.assertIsNone(self.tail())

    def test_binding_an_exact_publication_does_not_send_it_twice(self):
        self.window.posts[111] = ("GOL do Barcelona!\nDeportivo 1 x 3 Barcelona", 1002)
        self.window.peers[111] = 85
        self.assertTrue(self.check())
        self.assertEqual(self.goal(), (111, 0))
        self.assertEqual(self.requests, ["s/canal?after=109"])

    def test_unknown_post_blocks_release_and_backoff_survives_a_new_send(self):
        self.window.posts[111] = ("Outro post", 1030)
        self.window.peers[111] = 85
        self.assertFalse(self.check())
        before = len(self.requests)
        remember(self.db, "goals", 9, "versão posterior")
        self.db.commit()
        self.assertFalse(self.check())
        self.assertEqual(before, len(self.requests))
        self.assertEqual(self.goal(), (None, 1))

    def test_missing_mid_range_refuses_absence(self):
        self.window.posts[112] = ("Outro", 1048)
        self.assertFalse(self.check())
        self.assertEqual(self.goal(), (None, 1))

    def test_recent_publication_proves_older_interval_with_contiguous_receipts(self):
        self.window.posts[111] = ("Próximo", 1050)
        self.db.execute("INSERT INTO incidents(msg,sent) VALUES(111,'Próximo')")
        self.db.commit()
        self.assertTrue(self.check())
        self.assertEqual(self.requests, ["s/canal?after=109"])

    def test_stale_or_wrong_channel_or_incomplete_embed_leaves_pending(self):
        before = self.window.posts[110]
        for age, peer, text, missing in [(25, 85, before[0], True), (100, 86, before[0], True),
                                         (100, 85, "Outro", True), (100, 85, before[0], False)]:
            self.seen = 1000 + age
            self.window.peers[110] = peer
            self.window.posts[110] = (text, before[1])
            self.missing.errors = ["Post not found"] if missing else []
            self.db.execute("UPDATE goal_receipt_checks SET next_check=0")
            self.db.commit()
            self.assertFalse(self.check())
            self.assertEqual(self.goal(), (None, 1))

    def test_newer_attempt_after_request_is_never_released(self):
        def race(path, channel):
            if path.endswith("embed=1"):
                with self.db:
                    self.db.execute("UPDATE send_attempts SET attempted_at=1090")
            return self.read(path, channel)
        self.assertFalse(reconcile_one(self.db, "canal", -10085, race, self.seen))
        self.assertEqual(self.goal(), (None, 1))

    def penalty(self):
        self.db.execute("UPDATE goals SET uncertain=0 WHERE id=9")
        self.db.execute("INSERT INTO incidents VALUES(9,'penalty','f',900,'away',48,56,1180,NULL,NULL,1)")
        self.db.execute("INSERT INTO games VALUES('f',2,0)")
        self.db.execute("INSERT INTO selected_games VALUES('f',900,1800)")
        self.db.execute("INSERT INTO penalty_reports VALUES(9,'espn',48,56)")
        self.db.execute("INSERT INTO send_attempts VALUES('incidents',9,110,1000)")
        remember(self.db, "incidents", 9, "Pênalti para o RB Leipzig!")
        self.db.commit()

    def live(self, checked=None, playing=True, score=(2,0)):
        data = dict(playing=playing, final=False, score=score,
                    events=[dict(type="PENALTY_AWARDED", side="away", time="48:56")])
        observe_site(self.db, "f", 900, "espn", data, self.seen if checked is None else checked)

    def incident(self):
        return self.db.execute("SELECT * FROM incidents WHERE id=9").fetchone()

    def later_receipt(self):
        self.db.execute("INSERT INTO incidents(msg,sent) VALUES(111,'Outro gol')")
        self.window.posts[111] = ("Outro gol", 1060)
        self.window.peers[111] = 85
        self.db.commit()

    def test_bind_delivered_penalty_even_after_goal_and_reselection(self):
        self.penalty()
        self.db.execute("UPDATE incidents SET publish_until=0 WHERE id=9")
        self.db.execute("DELETE FROM selected_games")
        self.db.commit()
        self.window.posts[111] = ("Pênalti para o RB Leipzig!", 1001)
        self.window.peers[111] = 85
        self.assertTrue(self.check())
        self.assertEqual(self.incident()["msg"],111)
        self.assertEqual(self.goal(),(None,0))
        self.assertEqual(self.db.execute("SELECT event FROM send_attempts WHERE kind='goals'").fetchone()[0],9)

    def test_rearm_penalty_only_with_reaffirmed_live_award_and_fixed_deadline(self):
        self.penalty()
        self.later_receipt()
        self.live()
        with patch.dict("sys.modules", {"lances": SimpleNamespace(penalty_resolved=lambda db, row: False)}):
            self.assertTrue(self.check())
            self.assertEqual(self.incident()["publish_until"],1180)
            self.assertTrue(penalty_retry_allowed(self.db, self.incident(), self.seen))
            self.assertFalse(penalty_retry_allowed(self.db, self.incident(), self.seen+13))
            self.live(self.seen+15, playing=False)
            self.live(self.seen+16)
            self.assertFalse(penalty_retry_allowed(self.db, self.incident(), self.seen+16))

    def test_public_absence_does_not_allow_unsupported_late_or_settled_penalty(self):
        self.penalty()
        self.later_receipt()
        for case in ("outcome","stale","interrupt","scored","verified","selection","expiry","original_deadline","divergence"):
            with self.subTest(case=case):
                snapshot=sqlite3.connect(":memory:")
                self.db.backup(snapshot)
                try:
                    self.live(self.seen-14 if case=="stale" else self.seen)
                    if case=="interrupt":
                        self.live(playing=False)
                    elif case=="scored":
                        self.db.execute("UPDATE games SET a=1")
                    elif case=="verified":
                        self.db.execute("INSERT INTO verified_results VALUES('f')")
                    elif case=="selection":
                        self.db.execute("UPDATE selected_games SET added=998")
                    elif case=="expiry":
                        self.db.execute("UPDATE incidents SET publish_until=1001")
                    elif case=="original_deadline":
                        self.db.execute("UPDATE penalty_receipt_state SET deadline=1001")
                    elif case=="divergence":
                        self.db.execute("INSERT INTO external_scores VALUES('f',900,'ge',2,1,1100)")
                    self.db.commit()
                    rule = SimpleNamespace(penalty_resolved=lambda db,row: case=="outcome")
                    with patch.dict("sys.modules",{"lances":rule}):
                        self.assertTrue(self.check())
                    self.assertEqual(self.incident()["publish_until"],0)
                    self.assertIsNone(self.incident()["msg"])
                finally:
                    self.db.rollback()
                    snapshot.backup(self.db)
                    snapshot.close()

    def test_widget_extracts_exact_peer_timestamp_message_and_error(self):
        view = base64.urlsafe_b64encode(json.dumps({"p": 110, "c": -85}).encode()).decode().rstrip("=")
        p = ChannelPage("Canal")
        p.feed(f'<div class="tgme_widget_message" data-post="canal/110" data-view="{view}">'
               '<div class="tgme_widget_message_text js-message_text">Gol!<br/>⚽️ Raphinha</div>'
               '<time datetime="1970-01-01T00:16:40+00:00"></time></div>'
               '<div class="tgme_widget_message_error">Post not found</div>')
        self.assertEqual(p.posts, {110: ("Gol!\n⚽️ Raphinha", 1000)})
        self.assertEqual(p.peers, {110: 85})
        self.assertEqual(p.errors, ["Post not found"])
