import base64
import json
import sqlite3
import unittest

from recibos import ChannelPage, reconcile_one, remember, setup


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
            CREATE TABLE incidents(msg,sent);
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

    def test_complete_recent_proof_can_release_even_without_a_new_channel_post(self):
        self.assertTrue(self.check())
        self.assertEqual(self.goal(), (None, 0))
        self.assertEqual(self.requests, ["s/canal?after=109", "s/canal", "canal/111?embed=1"])

    def test_binding_an_exact_publication_does_not_send_it_twice(self):
        self.window.posts[111] = ("GOL do Barcelona!\nDeportivo 1 x 3 Barcelona", 1002)
        self.window.peers[111] = 85
        self.assertTrue(self.check())
        self.assertEqual(self.goal(), (111, 0))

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
        self.db.execute("INSERT INTO incidents VALUES(111,'Próximo')")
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
