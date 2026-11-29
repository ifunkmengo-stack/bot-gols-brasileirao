import unittest
from urllib.error import HTTPError

from espn_live import fetch_summary, use_added_time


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
