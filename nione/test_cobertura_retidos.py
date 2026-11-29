import sqlite3
import unittest
from unittest.mock import Mock
import recibos


class CoberturaRetidos(unittest.TestCase):
    username = "legendaskwkwkek"
    chat = "-1003298645936"
    posted = 1795985419
    text = "🇧🇷 GOL DO SANTOS!\n⚽️ Neymar (2) (pênalti)\n🇧🇷 Vitória 1 x 3 Santos 🇧🇷\n🏆 Brasileirão Série A"
    other = "🇧🇷 GOL DO SANTOS SP!\n⚽️ Neymar\n🇧🇷 Vitoria BA 1 x 3 Santos SP 🇧🇷\n🏆 Brasileirão Série A"

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
            INSERT INTO meta VALUES ('goal_retry_health','1795985500,30'),
                ('public_channel','legendaskwkwkek'),('destination','-1003298645936');
            CREATE TABLE goals(id PRIMARY KEY,game,h,a,side,msg,sent,uncertain,cancelled,cancel_at,
                review_at,correction,stats_only);
            INSERT INTO goals VALUES(294,'vit-santos',1,3,'away',NULL,NULL,0,0,NULL,NULL,NULL,0);
            CREATE VIEW selected_goals AS SELECT * FROM goals;
            CREATE TABLE selected_games(game,kickoff,added,fixture);
            INSERT INTO selected_games VALUES('vit-santos',1795978800,1795969900,
                '{"countryName":"Brazil","homeTeamName":"Vitoria","awayTeamName":"Santos"}');
            CREATE TABLE games(id,home,away);
            INSERT INTO games VALUES('vit-santos','Vitória BA','Santos SP');
            CREATE TABLE goal_delivery_times(goal_id PRIMARY KEY,first_attempt,acknowledged,telegram_date);
            INSERT INTO goal_delivery_times VALUES(294,NULL,NULL,NULL);
            CREATE TABLE send_attempts(kind,event,attempted_at);
            CREATE TABLE incidents(id,msg);
        """)
        recibos.setup(self.db)
        self.db.commit()

    def hold(self):
        goal = self.db.execute("select * from goals where id=294").fetchone()
        recibos.remember_held(self.db,goal,self.text)

    def run_check(self, text=None, mid=489, peer=3298645936, posted=None):
        page = recibos.ChannelPage(self.username)
        page.posts[mid] = (text or self.other,self.posted if posted is None else posted)
        page.peers[mid] = peer
        return recibos.reconcile_held(self.db,self.username,self.chat,
                lambda path,channel: (page,self.posted+5))

    def test_neymar_489_before_first_post_preserves_ownership(self):
        self.hold()
        self.assertEqual(self.run_check(),1)
        self.assertEqual(tuple(self.db.execute("SELECT event,public_msg,chat,h,a,side FROM goal_channel_coverage").fetchone()),
                         (294,489,self.chat,1,3,"away"))
        self.assertEqual(tuple(self.db.execute("SELECT msg,sent,uncertain FROM goals").fetchone()),(None,None,0))
        self.assertEqual(tuple(self.db.execute("SELECT first_attempt,acknowledged,telegram_date FROM goal_delivery_times").fetchone()),
                         (None,None,None))
        self.assertEqual(self.run_check(),0)

    def test_other_game_score_side_competition_destination_and_var(self):
        self.hold()
        for text in (self.other.replace("Santos SP 🇧🇷","São Paulo 🇧🇷"),self.other.replace("1 x 3","2 x 3"),
                     self.other.replace("1 x 3","1 x 2"),self.other.replace("GOL DO SANTOS SP","GOL DO VITÓRIA"),
                     self.other.replace("Brasileirão Série A","Brasileirão Série B"),
                     self.other.replace("Vitoria BA 1 x 3 Santos SP","Santos SP 1 x 3 Vitoria BA"),
                     self.other.replace("GOL DO", "GOL ANULADO DO"),self.other.split("🏆")[0]):
            self.assertEqual(self.run_check(text),0,msg=text)
        self.assertEqual(self.run_check(peer=888),0)
        self.assertEqual(self.run_check(posted=1000),0)
        self.db.execute("INSERT INTO goals VALUES(288,'vit-santos',1,3,'away',NULL,NULL,0,1,?,NULL,NULL,0)",(self.posted+1,))
        self.assertEqual(self.run_check(),0)

    def test_no_read_on_normal_unheld_goals_or_reopened_selection(self):
        read = Mock(side_effect=AssertionError("unexpected public HTTP"))
        self.assertEqual(recibos.reconcile_held(self.db,self.username,self.chat,read),0)
        self.hold()
        self.db.execute("UPDATE selected_games SET added=added+500")
        self.assertEqual(recibos.reconcile_held(self.db,self.username,self.chat,read),0)
        self.hold()
        self.db.execute("DELETE FROM meta WHERE key='goal_retry_health'")
        self.assertEqual(recibos.reconcile_held(self.db,self.username,self.chat,read),0)
        read.assert_not_called()

    def test_no_coverage_if_attempted_cancelled_or_concurrently_reserved(self):
        self.hold()
        self.db.execute("UPDATE goals SET uncertain=1")
        self.assertEqual(self.run_check(),0)
        self.db.execute("UPDATE goals SET uncertain=0,cancelled=1")
        self.hold()
        self.assertEqual(self.run_check(),0)
        self.db.execute("UPDATE goals SET cancelled=0")
        self.hold()
        self.db.execute("UPDATE goal_delivery_times SET first_attempt=?", (self.posted+10,))
        self.assertEqual(self.run_check(),0)

    def test_read_failed_no_evidence_leaves_sender_free_to_reserve(self):
        self.hold()
        with self.assertRaises(OSError):
            recibos.reconcile_held(self.db,self.username,self.chat,Mock(side_effect=OSError("offline")))
        self.assertEqual(self.run_check(text="Sem publicação equivalente"),0)
        self.assertEqual(tuple(self.db.execute("SELECT msg,sent,uncertain FROM goals").fetchone()),(None,None,0))
        self.assertFalse(self.db.execute("SELECT 1 FROM goal_channel_coverage").fetchone())

    def test_cancel_while_reading_cannot_record_stale_evidence(self):
        self.hold()
        def cancel_and_return(*_):
            with self.db:
                self.db.execute("UPDATE goals SET cancelled=1 WHERE id=294")
            page = recibos.ChannelPage(self.username)
            page.posts[489]=(self.other,self.posted)
            page.peers[489]=3298645936
            return page,self.posted+5
        self.assertEqual(recibos.reconcile_held(self.db,self.username,self.chat,cancel_and_return),0)
        self.assertFalse(self.db.execute("SELECT 1 FROM goal_channel_coverage").fetchone())
