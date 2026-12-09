import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import site_queue

try:
    import bot
except ModuleNotFoundError:
    bot = None


class ResumeTests(unittest.TestCase):
    def test_only_transition_to_active_sets_replay_boundaries(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE incidents(id INTEGER PRIMARY KEY);
                INSERT INTO incidents VALUES (9);""")
            site_queue.configure_mode(db, True, 100)
            site_queue.configure_mode(db, False, 110)
            site_queue.configure_mode(db, False, 130)
            self.assertEqual(dict(db.execute("SELECT * FROM meta")), {"site_mode": "paused"})
            site_queue.configure_mode(db, True, 145)
            db.execute("INSERT INTO incidents VALUES (10)")
            site_queue.configure_mode(db, True, 190)
            self.assertEqual(dict(db.execute("SELECT * FROM meta")), {
                "site_mode": "active", "sites_resumed_at": "145", "site_incident_floor": "9",
            })


@unittest.skipUnless(bot, "Teste de integração com a imagem do remetente")
class SenderTests(unittest.TestCase):
    def test_old_environment_flag_cannot_route_penalties_to_goal_bot(self):
        subprocess.run(
            [sys.executable, "-c", "import bot; assert bot.LANCES_ATIVOS is False"],
            cwd=Path(bot.__file__).parent,
            env=dict(os.environ, NIONE_LANCES="1"),
            check=True,
        )

    def test_site_process_waits_for_sender_and_stops_active_match_on_pause(self):
        import sites
        with closing(sqlite3.connect(":memory:")) as db:
            with patch.object(sites,"all_selected",return_value=[("jogo",123)]) as selection:
                self.assertEqual(sites.active_selection(db,0), ())
                db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")
                self.assertEqual(sites.active_selection(db,1), ())
                selection.assert_not_called()
                sites.context.match = ("jogo",123)
                db.execute("INSERT INTO meta VALUES('site_mode','active')")
                self.assertEqual(sites.only_this_match(db,2), [("jogo",123)])
                db.execute("UPDATE meta SET value='paused' WHERE key='site_mode'")
                self.assertEqual(sites.active_selection(db,3), ())
                with self.assertRaises(sites.SelectionEnded):
                    sites.only_this_match(db,4)
                self.assertEqual(selection.call_count, 1)

    def test_503_retries_without_history_and_edits_the_acknowledged_post(self):
        with closing(sqlite3.connect(":memory:")) as db:
            bot.initial_db(db)
            now = int(time.time())
            fixture = json.dumps({"homeTeamName": "Mandante", "awayTeamName": "Visitante"})
            db.execute("""INSERT INTO games(id,league,home,away,hflag,aflag,h,a,baseline,seen)
                VALUES('m',?,'Mandante','Visitante','🇧🇷','🇧🇷',2,0,0,?)""",
                (next(iter(bot.LEAGUES)), now))
            db.execute("""INSERT INTO selected_games(game,day,kickoff,expires,added,after_goal,fixture)
                VALUES('m','2026-11-30',?,?,?,0,?)""",(now-60,now+7200,now-60,fixture))
            db.executemany("INSERT INTO goals(game,h,a,side,scorer) VALUES('m',?,0,'home',?)",
                           [(1, "Carlos Silva"), (2, "Rui Santos")])
            telegram = Mock()
            telegram.call.side_effect = [bot.ApiError(503), {"message_id":41, "date":now},
                                         {"message_id":42, "date":now+5}, True]
            with patch.object(time, "time", return_value=now):
                self.assertTrue(bot.deliver(db, telegram, 1))
                bot.deliver(db, telegram, 1)
                self.assertEqual(telegram.call.call_count, 2)
            with patch.object(time, "time", return_value=now+5):
                bot.deliver(db, telegram, 1)
                db.execute("UPDATE goals SET assist='Pedro Souza' WHERE h=1")
                bot.deliver(db, telegram, 1)
                bot.deliver(db, telegram, 1)
            self.assertEqual([v.args[0] for v in telegram.call.call_args_list],
                             ["sendMessage"]*3 + ["editMessageText"])
            self.assertEqual(telegram.call.call_args.kwargs["message_id"],42)
            self.assertEqual(db.execute("SELECT count(*) FROM send_attempts").fetchone()[0],0)

    def test_new_goal_and_assist_edit_while_incidents_wait(self):
        with closing(sqlite3.connect(":memory:")) as db:
            bot.initial_db(db)
            now = int(time.time())
            fixture = {"homeTeamName": "Mandante", "awayTeamName": "Visitante"}
            db.execute("""INSERT INTO games(id,league,home,away,hflag,aflag,h,a,baseline,seen)
                VALUES('m',?,'Mandante','Visitante','🇧🇷','🇧🇷',1,0,0,?)""",
                       (next(iter(bot.LEAGUES)),now))
            db.execute("""INSERT INTO selected_games(game,day,kickoff,expires,added,after_goal,fixture)
                VALUES('m','2026-11-29',?,?,?,0,?)""", (now-60,now+7200,now-60,json.dumps(fixture)))
            db.execute("""INSERT INTO goals(game,h,a,side,scorer) VALUES('m',1,0,'home','Carlos Silva')""")
            db.executemany("""INSERT INTO incidents(game,added,kind,side,minute,player,msg,sent,source)
                VALUES('m',?,'red','away',1,'Rui Santos',?,?,'espn')""",
                           [(now-60,None,None),(now-60,8,"red card")])
            telegram = Mock()
            telegram.call.return_value = {"message_id": 9, "date": now}
            with patch.object(bot, "LANCES_ATIVOS", False):
                bot.deliver(db, telegram, 1)
                db.execute("UPDATE goals SET assist='Pedro Souza'")
                bot.deliver(db, telegram, 1)
            self.assertEqual([call.args[0] for call in telegram.call.call_args_list],
                             ["sendMessage", "editMessageText"])
            self.assertEqual(telegram.call.call_args.kwargs["message_id"], 9)
            self.assertIn("Pedro Souza", telegram.call.call_args.kwargs["text"])
            self.assertEqual([r[0] for r in db.execute("SELECT msg FROM incidents ORDER BY id")], [None,8])
            site_queue.configure_mode(db, False, now)
            site_queue.configure_mode(db, True, now+1)
            with patch.object(bot, "LANCES_ATIVOS", True):
                bot.deliver(db, telegram, 1)
            self.assertEqual([call.args[0] for call in telegram.call.call_args_list].count("sendMessage"), 1)

    def test_selecting_games_uses_only_goal_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = dict(GOALBOT_DB=str(Path(tmp)/"test.db"),GOAL_API_KEY="test",
                          TELEGRAM_BOT_TOKEN="test",TELEGRAM_CHAT_ID="test")
            with (patch.dict(os.environ, config), patch.object(sys,"argv",["bot","--selecionar","2026-11-29","m"]),
                  patch.object(bot,"LANCES_ATIVOS",False), patch.object(bot.selecao,"replace_day",return_value=[]) as select,
                  patch.object(bot.fontes,"register_sources") as sites):
                bot.main()
            self.assertEqual(select.call_args.args[2], ["m"])
            sites.assert_not_called()


if __name__ == "__main__":
    unittest.main()
