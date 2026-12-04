import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from unittest.mock import patch
from zoneinfo import ZoneInfo

from penalty_text import canonical_award
from site_queue import SiteInbox, record_first_penalties, setup, take


class PenaltyTests(unittest.TestCase):
    def test_first_observation_preserves_original_score_for_each_site(self):
        with sqlite3.connect(":memory:") as db:
            setup(db)
            award = dict(type="PENALTY_AWARDED", side="away", time="48:56", createdAt="2026-11-29T15:39:22Z")
            kick = dict(type="SCORE_CONFIRMED", side="away", time="52:24")
            active = dict(score=(2, 0), playing=True, events=[award])
            settled = dict(score=(2, 1), playing=True, events=[award, kick])
            record_first_penalties(db, "game", 1, "espn", settled, 200)
            record_first_penalties(db, "game", 1, "espn", active, 100)
            record_first_penalties(db, "game", 1, "espn", settled, 300)
            record_first_penalties(db, "game", 1, "bundesliga", settled, 310)
            self.assertEqual(list(db.execute("""SELECT source,first_seen,away_score,resolved_on_arrival
                             FROM site_penalty_observations ORDER BY first_seen""")),
                             [("espn", 100, 0, 0), ("bundesliga", 310, 1, 1)])

    def test_explicit_award(self):
        for raw, expected in [
            ("Penalty awarded to Marseille.", "Marseille"),
            ("VAR Decision: Penalty Marseille.", "Marseille"),
            ("Pênalti para o Olympique de Marselha!", "Olympique de Marselha"),
            ("Pénalty accordé pour l’Olympique de Marseille.", "Olympique de Marseille"),
        ]:
            self.assertEqual(canonical_award(raw), f"Penalty {expected}.")

    def test_proposal_outcome_and_cancellation(self):
        for raw in ["Checking possible penalty for Marseille", "Penalty scored by Marseille.",
                    "Penalty for Marseille overturned.", "Penalty saved.", "Pênalti perdido.",
                    "Penalty for Marseille. Attempt saved.", "VAR Decision: No penalty.",
                    "Goal! Marseille converts the penalty.", "Penalty for Marseille?"]:
            self.assertEqual(canonical_award(raw), raw)

    def test_queue_commit_rollback_and_reselection(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "gols.sqlite3")
            db = sqlite3.connect(path)
            setup(db)
            db.execute("CREATE TABLE selected_games(game TEXT, added INTEGER, expires INTEGER)")
            db.execute("INSERT INTO selected_games VALUES('om', 1, ?)", (int(time.time())+600,))
            db.commit()
            out = SiteInbox(path, "om", 1)
            payload = ["espn", "om", 1, {"text": "Penalty Marseille."}]
            out.put(("external", payload))
            row = db.execute("SELECT id FROM site_inbox").fetchone()[0]
            self.assertEqual(take(db, row), ("external", payload))
            db.rollback()
            self.assertEqual(take(db, row), ("external", payload))
            db.commit()
            self.assertEqual(take(db, row), (None, None))
            db.commit()
            out.put(("external", payload))
            with db:
                db.execute("UPDATE selected_games SET added=2")
                self.assertEqual(take(db, row+1), (None, None))
            out.put(("external", payload))
            self.assertEqual(db.execute("SELECT count(*) FROM site_inbox").fetchone()[0], 0)
            db.close()


class IsolamentoTests(unittest.TestCase):
    def test_reader_sees_only_its_match_while_another_is_blocked(self):
        import importlib
        import threading
        from concurrent.futures import ThreadPoolExecutor
        fontes = ModuleType("fontes")
        fontes.selected = lambda db, now: [("om", 10), ("hull", 20)]
        blocked, release = threading.Event(), threading.Event()
        observed = {}
        def reader(path, source, leagues, clubs, inbox):
            if inbox.game == "hull":
                blocked.set()
                release.wait(3)
            with sqlite3.connect(":memory:") as db:
                db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")
                db.execute("INSERT INTO meta VALUES('site_mode','active')")
                observed[inbox.game] = sites.only_this_match(db, 0)
        fontes.worker = reader
        bot = ModuleType("bot")
        bot.LEAGUES, bot.CLUB_NAMES = {}, {}
        with patch.dict(sys.modules, {"bot": bot, "fontes": fontes}):
            sys.modules.pop("sites", None)
            sites = importlib.import_module("sites")
        with ThreadPoolExecutor(2) as pool:
            slow = pool.submit(sites.collect, "unused", "espn", ("hull", 20))
            try:
                self.assertTrue(blocked.wait(2))
                fast = pool.submit(sites.collect, "unused", "espn", ("om", 10))
                fast.result(timeout=2)
                self.assertEqual(observed, {"om": [("om", 10)]})
            finally:
                release.set()
            slow.result(timeout=2)
        self.assertEqual(observed["hull"], [("hull", 20)])


class PremierTests(unittest.TestCase):
    def test_hull_added_without_replacing_other_teams(self):
        import importlib
        bot = ModuleType("bot")
        selecao = ModuleType("selecao")
        selecao.BRASILIA = ZoneInfo("America/Sao_Paulo")
        selecao.start = lambda f: datetime.fromisoformat(f["kickoffUtc"]).astimezone(selecao.BRASILIA)
        seeds = []
        bot.seed_selected_game = lambda db, f, now: seeds.append(f["id"])
        with patch.dict(sys.modules, {"bot": bot, "selecao": selecao}):
            premier = importlib.import_module("premier")
        db = sqlite3.connect(":memory:")
        db.executescript("""CREATE TABLE goals(id INTEGER PRIMARY KEY);
         CREATE TABLE selected_games(game TEXT PRIMARY KEY,day TEXT,kickoff INTEGER,expires INTEGER,
                                    added INTEGER,after_goal INTEGER,fixture TEXT);
         INSERT INTO selected_games(game,day) VALUES('auxerre-marseille','2026-11-29');""")
        now = datetime(2026,11,29,14,0,tzinfo=timezone.utc)
        kick = now - timedelta(minutes=15)
        fixture = dict(id="palace-hull", apiId="123", leagueId=premier.LEAGUE,
                       kickoffUtc=kick.isoformat(), matchStatus="LIVE", homeTeamName="Crystal Palace",
                       awayTeamName="Hull City", homeTeamScore="0", awayTeamScore="0")
        class API:
            def get(self, path):
                if path=="fixtures/palace-hull":
                    return fixture
                if path.startswith("fixtures/date/2026-11-29?"):
                    return [fixture, dict(fixture, id="cup", leagueId="other")]
                return []
        self.assertEqual(premier.sync(db, API(), int(now.timestamp())), ["palace-hull"])
        self.assertEqual(premier.sync(db, API(), int(now.timestamp())), [])
        late = dict(fixture, id="outra-premier", homeTeamName="Arsenal", awayTeamName="Manchester City")
        self.assertEqual(premier.from_live(db, [fixture, late, dict(late, id="fora", leagueId="cup")],
                                          int(now.timestamp())), {"outra-premier"})
        self.assertEqual(premier.from_live(db, [late], int(now.timestamp())), set())
        self.assertEqual(seeds, ["palace-hull", "outra-premier"])
        self.assertEqual({r[0] for r in db.execute("SELECT game FROM selected_games")},
                         {"auxerre-marseille","palace-hull","outra-premier"})
        self.assertEqual(premier.next_sync(int(now.timestamp()),0), int(now.timestamp())+7200)
        local_end = datetime(2026,11,29,23,50,tzinfo=selecao.BRASILIA)
        self.assertEqual(premier.next_sync(int(local_end.timestamp()),0)-int(local_end.timestamp()),600)
        for failures, expected in ((0,60),(1,120),(20,7200)):
            self.assertEqual(premier.next_sync(500,failures,RuntimeError()),500+expected)
        error = RuntimeError()
        error.code, error.retry = 429, 12000
        self.assertEqual(premier.next_sync(500,0,error),12500)
        db.close()


if __name__ == "__main__":
    unittest.main()
