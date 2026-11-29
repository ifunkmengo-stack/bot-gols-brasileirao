import sqlite3
import unittest
from unittest.mock import patch
import recibos


def page(*rows):
    p = recibos.ChannelPage("arena")
    for mid, stamp, text in rows:
        p.peers[mid]=77
        p.posts[mid]=(text,stamp)
    return p


class CoberturaSemantica(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
            CREATE TABLE meta(key PRIMARY KEY,value);
            INSERT INTO meta VALUES('destination','-10077');
            CREATE TABLE selected_games(game,kickoff,fixture);
            INSERT INTO selected_games VALUES('jogo',500,'{"countryName":"Brazil","awayTeamName":"Flamengo RJ"}');
            CREATE TABLE games(id,home,away); INSERT INTO games VALUES('jogo','Coritiba','Flamengo RJ');
            CREATE TABLE goals(id PRIMARY KEY,game,h,a,side,msg,sent,uncertain,cancelled,review_at,correction,cancel_at);
            CREATE VIEW selected_goals AS SELECT * FROM goals;
            INSERT INTO goals VALUES(7,'jogo',1,1,'away',NULL,NULL,1,0,NULL,NULL,NULL);
            INSERT INTO goals VALUES(6,'jogo',1,0,'home',20,'primeiro gol',0,0,NULL,NULL,NULL);
            CREATE TABLE incidents(id PRIMARY KEY,kind,msg,sent,uncertain);
            CREATE TABLE send_attempts(kind,event,preceding_msg,attempted_at);
            INSERT INTO send_attempts VALUES('goals',7,20,2400);
            CREATE TABLE goal_delivery_times(goal_id,telegram_date,acknowledged);
            INSERT INTO goal_delivery_times VALUES(7,NULL,NULL);
        """)
        recibos.setup(self.db)
        self.original="🇧🇷 GOL DO FLAMENGO!\n⚽️ Pedro Guilherme (pênalti)\n🇧🇷 Coritiba 1 x 1 Flamengo 🇧🇷\n🏆 Brasileirão"
        self.other="🚨 GOL DO FLAMENGO!\n⚽ Pedro\n🇧🇷 Coritiba 1–1 Flamengo RJ 🇧🇷\n🏆 Brasileirão"
        recibos.remember(self.db,"goals",7,self.original)
        self.db.commit()
        self.row=dict(event=7,kind="goals",text=self.original,anchor=20,attempted_at=2400)
        self.identity=recibos.goal_identity(self.db,self.row)
        self.row["goal_identity"]=self.identity

    def check(self,text,stamp=2064,peer=77):
        p=page((458,stamp,text))
        p.peers[458]=peer
        return recibos.coverage_in_pages({"s/arena":(p,2500)},-10077,self.row)

    def test_same_official_score_and_both_teams_by_side_published_before_new_attempt(self):
        self.assertEqual(self.check(self.other),("covered",458,2064))
        for text in (self.other.replace("GOL DO FLAMENGO","GOL DO CORITIBA"),
                     self.other.replace("Coritiba 1–1 Flamengo RJ","Flamengo 1–1 Coritiba"),
                     self.other.replace("1–1","0–1"), self.other.replace("1–1","1–0"),
                     self.other.replace("GOL DO","GOL ANULADO DO"),
                     self.other.replace("GOL DO FLAMENGO!", "🧤 Pedro finalizou, o goleiro salvou!"),
                     self.other.replace("Coritiba 1–1","Corinthians 1–1")):
            self.assertIsNone(self.check(text))
        self.assertIsNone(self.check(self.other,stamp=300))
        self.assertIsNone(self.check(self.other,peer=88))

    def test_coverage_ledger_does_not_bind_or_edit_other_publishers_message(self):
        with patch.object(recibos,"public_evidence",return_value=self.check(self.other)):
            self.assertTrue(recibos.reconcile_one(self.db,"arena",-10077,now=2500,include_incidents=False))
        self.assertEqual(tuple(self.db.execute("select msg,sent,uncertain from goals where id=7").fetchone()),(None,None,0))
        self.assertEqual(tuple(self.db.execute("select telegram_date,acknowledged from goal_delivery_times").fetchone()),(None,None))
        self.assertEqual(tuple(self.db.execute("select event,public_msg,side,h,a from goal_channel_coverage").fetchone()),
                         (7,458,"away",1,1))

    def test_recent_page_and_pagination_fail_closed_and_detect_hidden_same_game(self):
        latest=page((50,2500,"last"),(49,2020,"other"),(48,1800,"other"))
        older=page((47,1300,self.other),(46,495,"before kickoff"))
        def read(path,_):
            return older,2510
        self.assertEqual(recibos.coverage_until_latest("arena",-10077,self.row,{"s/arena":(latest,2510)},read),
                         ("covered",47,1300))
        older.posts[47]=("outside unrelated",1300)
        self.assertEqual(recibos.coverage_until_latest("arena",-10077,self.row,{"s/arena":(latest,2510)},read),("clear",))
        del older.posts[47]
        self.assertIsNone(recibos.coverage_until_latest("arena",-10077,self.row,{"s/arena":(latest,2510)},read))
        latest.posts[46]=("sentinel",495)
        embed=page((47,1300,self.other))
        self.assertEqual(recibos.coverage_until_latest("arena",-10077,self.row,{"s/arena":(latest,2510)},
                        lambda path,_:(embed,2510) if path=="arena/47?embed=1" else (older,2510)),("covered",47,1300))

    def test_recurring_score_after_var_needs_new_post(self):
        self.db.execute("insert into goals values(5,'jogo',1,1,'away',NULL,NULL,0,1,NULL,NULL,2300)")
        self.row["goal_identity"]=recibos.goal_identity(self.db,self.row)
        self.assertIsNone(self.check(self.other))
        self.assertEqual(self.check(self.other,2390),("covered",458,2390))
