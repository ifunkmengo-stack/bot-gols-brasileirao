import json
import queue
import sqlite3
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

import bot
import placar_gol
import tempo_real


class OfficialScoreTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        bot.initial_db(self.db)
        kick = datetime.fromtimestamp(self.now - 20, timezone.utc).isoformat()
        self.f = dict(id="m", apiId="123", leagueId=next(iter(bot.LEAGUES)), kickoffUtc=kick,
                      homeTeamId="h", awayTeamId="a", homeTeamName="Mandante", awayTeamName="Visitante",
                      matchStatus="LIVE", homeTeamScore="0", awayTeamScore="0", updatedAt=kick)
        self.db.execute("INSERT INTO selected_games(game,day,kickoff,expires,added,after_goal,fixture) VALUES(?,?,?,?,?,0,?)",
                        ("m",bot.selecao.start(self.f).date().isoformat(), self.now-20, self.now+3600,
                         self.now-30,json.dumps(self.f)))
        bot.seed_selected_game(self.db,self.f,self.now)
        self.selection = [dict(game="m", verified=None, kickoff=self.now-20, fixture=json.dumps(self.f))]

    def test_score_without_names_then_websocket_edits_same_message(self):
        inbox, api, tg = queue.Queue(), Mock(), Mock()
        api.reset = None
        score = dict(self.f, homeTeamScore="1")
        api.get.return_value = [dict(score,id="unselected"),score]
        placar_gol.LeagueBoards().fetch(api,inbox,self.selection,{"m"},self.now)
        self.assertEqual(inbox.get_nowait(), ("league_score", score))
        self.assertTrue(inbox.empty())
        self.assertTrue(placar_gol.advance(self.db,score,self.now,self.now-30))
        tg.call.return_value = {"message_id": 42, "date":self.now}
        bot.deliver(self.db,tg,"local")
        self.assertIn("Autor a confirmar | 👟 -",tg.call.call_args.kwargs["text"])
        self.assertFalse(placar_gol.advance(self.db,score,self.now,self.now-30))
        event = dict(type="GOAL",score="1 - 0",home_scorer="Carlos Silva")
        for assist in (None,"Pedro Souza"):
            if assist:
                event["home_assist"] = assist
            partial = tempo_real.fixture_update(dict(match_id="123",events=[event]),self.f)
            bot.ingest(self.db,partial,self.now,self.now-30,feed="websocket")
            bot.deliver(self.db,tg,"local")
            self.assertIn("Carlos Silva | 👟 " + (assist or "-"),tg.call.call_args.kwargs["text"])
            self.assertEqual(tg.call.call_args.kwargs["message_id"],42)
        self.assertEqual([c.args[0] for c in tg.call.call_args_list],["sendMessage","editMessageText","editMessageText"])

    def test_no_replay_or_projection_from_ambiguous_or_older_board(self):
        self.assertFalse(placar_gol.advance(self.db,dict(self.f,homeTeamScore=1,awayTeamScore=1),self.now,self.now-30))
        self.assertFalse(placar_gol.advance(self.db,dict(self.f,homeTeamScore=1,updatedAt=None),self.now,self.now-30))
        bot.ingest(self.db,self.f,self.now,self.now-30)
        self.assertFalse(placar_gol.advance(self.db,dict(self.f,homeTeamScore=1,updatedAt="2020-01-01T00:00:00Z"),self.now,self.now-30))
        self.assertEqual(self.db.execute("select count(*) from goals").fetchone()[0],0)
