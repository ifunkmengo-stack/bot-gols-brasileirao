import sqlite3
import unittest
from types import SimpleNamespace

import cobertura_ao_vivo as coverage


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE games(id,final_step);
            CREATE TABLE selected_games(game,kickoff,expires);
            CREATE TABLE verified_results(game,stamp);
            INSERT INTO meta VALUES('ws_online','0');""")
        self.api = SimpleNamespace(remaining=233, reset=86400)
        self.poll = coverage.OutagePoll()

    def test_live_window_and_healthy_socket_spend_nothing(self):
        self.assertFalse(self.poll.reserve(self.db, self.api, 300, live=False))
        self.db.execute("UPDATE meta SET value='1' WHERE key='ws_online'")
        self.db.execute("INSERT INTO meta VALUES('ws_subscriptions','10')")
        self.assertFalse(self.poll.reserve(self.db, self.api, 300, live=True))
        self.assertEqual(self.db.execute("SELECT count(*) FROM meta WHERE key LIKE 'goal_extra%'").fetchone()[0],0)

    def test_partial_socket_keeps_aggregate_coverage_for_seven_live_fixtures(self):
        self.db.execute("UPDATE meta SET value='1' WHERE key='ws_online'")
        self.db.execute("INSERT INTO meta VALUES('ws_subscriptions','1')")
        self.assertTrue(self.poll.reserve(self.db, self.api, 300, live=7))
        self.assertFalse(self.poll.reserve(self.db, self.api, 319, live=7))
        self.db.execute("UPDATE meta SET value='7' WHERE key='ws_subscriptions'")
        self.assertFalse(self.poll.reserve(self.db, self.api, 320, live=7))
        self.db.execute("UPDATE meta SET value='1' WHERE key='ws_subscriptions'")
        self.api.remaining = 11
        self.assertFalse(self.poll.reserve(self.db, self.api, 321, live=7))
        self.assertFalse(self.poll.reserve(self.db, self.api, 322, live=0))

    def test_extra_checks_respect_retry_after_even_after_restart(self):
        self.db.execute("UPDATE meta SET value='1' WHERE key='ws_online'")
        self.db.execute("INSERT INTO meta VALUES('ws_subscriptions','1')")
        for code, retry, wait in [(503, 90, 90), (429, 120, 120), (429, 0, 300)]:
            with self.subTest(code=code, retry=retry):
                self.db.execute("DELETE FROM meta WHERE key LIKE 'goal_%'")
                self.assertEqual(self.poll.delay_after_error(
                    self.db, 1000.4, SimpleNamespace(code=code, retry=retry), 20), wait)
                fresh = coverage.OutagePoll()
                self.assertFalse(fresh.reserve(self.db, self.api, 1000 + wait, live=7))
                self.assertTrue(fresh.reserve(self.db, self.api, 1001 + wait, live=7))

    def test_budget_and_interval_persist_until_reset(self):
        self.api.remaining = 47  # reserve 12 calls, then 2 extra probes are affordable
        self.assertTrue(self.poll.reserve(self.db, self.api, 100, True))
        self.assertFalse(self.poll.reserve(self.db, self.api, 119, True))
        self.assertTrue(self.poll.reserve(self.db, self.api, 120, True))
        self.assertFalse(coverage.OutagePoll().reserve(self.db, self.api, 160, True))
        self.api.reset = 172800
        self.assertTrue(self.poll.reserve(self.db, self.api, 86600, True))
        self.api.remaining = 10
        self.assertFalse(self.poll.reserve(self.db,self.api,86660,True))

    def test_without_fresh_headers_only_one_call_per_utc_day_even_after_restart(self):
        self.api.remaining = self.api.reset = None
        self.assertTrue(self.poll.reserve(self.db, self.api, 1000, True))
        self.assertFalse(coverage.OutagePoll().reserve(self.db, self.api, 1100, True))
        self.assertTrue(self.poll.reserve(self.db, self.api, 86401, True))

    def test_fixture_windows_do_not_poll_before_kickoff_or_after_final_checks(self):
        rows = [("pre",1500,0), ("live",100,0), ("review",200,2), ("done",300,3)]
        self.db.executemany("INSERT INTO games VALUES(?,?)", [(g,step) for g,k,step in rows])
        self.db.executemany("INSERT INTO selected_games VALUES(?,?,2000)", [(g,k) for g,k,step in rows])
        self.db.executemany("INSERT INTO verified_results VALUES(?,750)", [("review",),("done",)])
        self.assertEqual([r["game"] for r in coverage.pending(self.db, 1000, 3)], ["live", "review"])
        self.assertEqual(coverage.pending(self.db, 60, 3), [])
        self.assertEqual(coverage.pending(self.db, 2050, 3), [])


class CountryLatencyTests(unittest.TestCase):
    def test_score_arrives_while_country_lookup_is_blocked(self):
        import json
        import queue
        import sys
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        labels = {"Brazil": "🇧🇷", "England": "🏴"}
        bot = SimpleNamespace(country_flag=labels.get)
        fixture = dict(id="game", homeTeamId="h", awayTeamId="a", homeTeamScore=0,
                       awayTeamScore=1, awayTeam={"name": "away"})
        selected = [dict(game="game", added=73, fixture=json.dumps(dict(
            id="game", homeTeamId="h", homeTeam={"country": "Brazil"}, awayTeamId="a")))]
        inbox = queue.Queue()
        blocked, released = threading.Event(), threading.Event()
        def enrich(items, api, cache, snapshots):
            blocked.set()
            released.wait(3)
            items[0]["awayTeam"]["country"] = "England"
        with patch.dict(sys.modules, {"bot": bot}), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(coverage.publish_live, inbox, [fixture], selected, enrich, None, {})
            try:
                self.assertTrue(blocked.wait(1))
                kind, live = inbox.get(timeout=1)
                self.assertEqual((kind,live[0]["awayTeamScore"]),("live",1))
                self.assertEqual(live[0]["homeTeam"]["country"], "Brazil")
            finally:
                released.set()
            pending.result(timeout=2)
            self.assertNotIn("country", live[0]["awayTeam"])
            self.assertNotIn("country", fixture["awayTeam"])
            self.assertEqual(inbox.get(timeout=1), ("countries", [("game",73,"away","a","England")]))

    def test_extra_poll_does_not_fetch_metadata(self):
        import queue
        import sys
        from unittest.mock import Mock, patch
        inbox = queue.Queue()
        enrich = Mock()
        with patch.dict(sys.modules, {"bot": SimpleNamespace(country_flag=lambda country: None)}):
            coverage.publish_live(inbox, [{"id":"g"}], [], enrich, None, {}, True)
        self.assertEqual(inbox.get_nowait()[0], "live")
        enrich.assert_not_called()

    def test_country_updates_preserve_new_score_and_validate_current_selection(self):
        import json
        import sys
        from unittest.mock import patch
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""CREATE TABLE games(id,league,h,a,hflag,aflag);
            CREATE TABLE selected_games(game,added,expires,fixture);
            INSERT INTO games VALUES('g','L',2,3,'BRA','?');""")
        fixture = {"awayTeamId":"123","homeTeamId":"other","awayTeam":{}}
        db.execute("INSERT INTO selected_games VALUES('g',80,1000,?)",(json.dumps(fixture),))
        bot = SimpleNamespace(country_flag=lambda c: c, LEAGUES={"L":{}},
                              team=lambda f,s,l: ("away", f[s+"Team"]["country"]))
        with patch.dict(sys.modules, {"bot":bot}):
            changes = [("g",80,"away","123","England"),("g",79,"away","123","wrong selection"),
                       ("g",80,"away","different","wrong team")]
            coverage.update_countries(db, changes, 999)
        self.assertEqual(tuple(db.execute("SELECT h,a,hflag,aflag FROM games").fetchone()),(2,3,"BRA","England"))
