import unittest
from urllib.error import HTTPError

from espn_live import commentary_url, fetch_summary, use_added_time


class EspnLiveTests(unittest.TestCase):
    def test_added_time_distinguishes_award_and_kick(self):
        for display, raw, expected in [("45'+2'", 2700, 2820), ("45'+4'", 2700, 2940),
                                       ("45'+2'", 2805, 2805), ("5'", 289, 289)]:
            play = {"clock": {"value": raw, "displayValue": display}}
            use_added_time(play)
            self.assertEqual(play["clock"]["value"], expected)

    def test_fallback_preserves_event_and_respects_retry_after(self):
        url = "https://site.api.espn.com/apis/site/v2/sports/soccer/fra.1/summary?event=401876393"
        for retry in (False, True):
            calls = []
            def fetch(link, *, timeout):
                calls.append(link)
                if link == url:
                    raise HTTPError(link, 503, "Unavailable", {"Retry-After": "20"} if retry else {}, None)
                return "summary"
            if retry:
                with self.assertRaises(HTTPError):
                    fetch_summary(fetch)(url)
                self.assertEqual(calls, [url])
            else:
                self.assertEqual(fetch_summary(fetch)(url), "summary")
                self.assertEqual(calls, [url, url + "&lang=en&region=us"])


class PublicPageTests(unittest.TestCase):
    def test_json_outage_leaves_public_commentary_to_its_own_reader(self):
        url = "https://site.api.espn.com/apis/site/v2/sports/soccer/ger.1/summary?event=401884724"
        links = []
        def fetch(link, *, timeout):
            links.append(link)
            if len(links) == 1:
                raise TimeoutError()
            if len(links) == 2:
                raise HTTPError(link, 503, "Unavailable", {}, None)
            return "page"
        with self.assertRaises(HTTPError) as error:
            fetch_summary(fetch)(url)
        self.assertEqual(error.exception.code, 503)
        self.assertEqual(links, [url, url + "&lang=en&region=us"])
        self.assertEqual(commentary_url("401884724"),
                         "https://www.espn.com/soccer/commentary/_/gameId/401884724")
        for bad_id in ("", None, "401/other", "foo?event=401"):
            with self.assertRaises(ValueError):
                commentary_url(bad_id)

    def test_distinct_awards_if_intervening_kick(self):
        import sqlite3
        from penalty_text import same_espn_award
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE penalty_outcomes(game,side,minute,second,is_goal)")
            prior = [(39, 21)]
            self.assertTrue(same_espn_award(db, "g", "home", 39, 24, prior))
            db.execute("INSERT INTO penalty_outcomes VALUES('g','home',39,22,0)")
            self.assertFalse(same_espn_award(db, "g", "home", 39, 24, prior))
