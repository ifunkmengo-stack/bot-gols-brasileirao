import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import bundesliga_lances as d


def page(key, games):
    return '<html><script id="ng-state" type="application/json">'+json.dumps({key: games})+"</script></html>"


def event(kind, time, minute, side, **detail):
    return dict(entryType=kind, entryDate=time, matchSection="SECOND_HALF",
                playtime={"minute": minute}, order=minute*100000000,
                side=side, detail=detail)


class BundesligaTests(unittest.TestCase):
    def setUp(self):
        f = dict(leagueName="Bundesliga", countryName="Germany", leagueYear="2026/2027", matchRound="11")
        self.url = d.board_url(f)
        self.game = dict(dflDatalibraryCompetitionId=d.COMPETITION, matchday=11, matchId="DFL-MAT-J043IW",
                         plannedKickOff="2026-11-29T14:30:00+0000", slugs={"slugLong":"sc-freiburg-vs-rb-leipzig"},
                         teams={"home":{"nameFull":"SC Freiburg","nameShort":"Freiburg"},
                                "away":{"nameFull":"RB Leipzig","nameShort":"Leipzig"}},
                         score={"home":{"live":2},"away":{"live":0}}, matchStatus="SECOND_HALF", minuteOfPlay={"minute":52})
        board = page("_getDataFromFirebase-/all/DFL-COM-000001/seasons/s/matchesmatchday1199", [self.game])
        self.ref, = d.board(board, self.url)
        self.key = "_getDataFromFirebase-/en/DFL-COM-000001/seasons/s/matchdays/d/slugs/slugLongsc-freiburg-vs-rb-leipzig2"
        self.game["liveBlogEntries"] = {
            "start":event("start_secondHalf", "2026-11-29T15:35:18Z", 46, "none", score={"home":2,"away":0}),
            "var":event("videoAssistant","2026-11-29T15:41:01Z",50,"none", decision="Penalty",score={"home":2,"away":0}),
            "article":event("freetext","2026-11-29T15:42:38Z",52,"none",
                            headline="Overturned",text="The referee goes to the monitor and decides to award Leipzig a penalty.")}

    def read(self, wall="2026-11-29T15:42:39Z"):
        return d.match(page(self.key, [self.game]), self.ref, d.epoch(wall))["events"]

    def test_explicit_beneficiary_after_var_and_kick(self):
        self.assertEqual([("PENALTY_AWARDED","away")],[(e["type"],e["side"]) for e in self.read()])
        self.game["liveBlogEntries"]["goal"] = event("goal","2026-11-29T15:42:43Z",53,"away",score={"home":2,"away":1},penalty=True)
        self.game["minuteOfPlay"]={"minute":53}
        self.game["score"]["away"]["live"]=1
        self.assertEqual([("SCORE_CONFIRMED","away")],[(e["type"],e["side"]) for e in self.read("2026-11-29T15:42:44Z")])

    def test_incomplete_identity_stale_status_or_divergent_score(self):
        self.assertEqual(self.read("2026-11-29T15:43:30Z"), [])
        self.game["score"]["away"]["live"] = 1
        self.assertEqual(self.read(), [])
        self.game["matchStatus"]="FINAL_WHISTLE"
        self.assertEqual(self.read(), [])
        self.ref["id"]="DFL-MAT-OTHER"
        with self.assertRaises(ValueError):
            self.read()

    def test_unattributed_var_and_check_are_silent(self):
        article=self.game["liveBlogEntries"]["article"]
        article["detail"]={"headline":"Under review", "text":"Penalty for Freiburg?"}
        self.assertEqual(self.read(), [])
        del self.game["liveBlogEntries"]["article"]
        self.assertEqual(self.read("2026-11-29T15:41:02Z"), [])

    def test_missed_kick_and_var_reversal_close_award(self):
        for kind,side,detail,expected in [("penaltySaved","home",{},"PENALTY_MISSED"),
                                          ("videoAssistant","none",{"decision":"No penalty"},"NO_PENALTY")]:
            self.game["liveBlogEntries"]["outcome"]=event(kind,"2026-11-29T15:42:42Z",53,side,**detail)
            self.assertEqual([(expected,"away")],[(e["type"],e["side"]) for e in self.read("2026-11-29T15:42:44Z")])

    def test_display_minute_is_normalized_for_cross_site_deduplication(self):
        award = next(event for event in self.read() if event["type"] == "PENALTY_AWARDED")
        self.assertEqual(award["time"], "51:00")

    def test_board_limited_to_selected_german_first_division(self):
        self.assertIn("2026-2027/11", self.url)
        self.assertIsNone(d.board_url(dict(countryName="Austria",leagueName="Bundesliga",leagueYear="2026/2027",matchRound="11")))
        self.assertIsNone(d.board_url(dict(countryName="Germany",leagueName="Bundesliga",leagueYear="2026/2027",matchRound="99")))

    def test_stale_http_response_preserves_binding_and_real_retry_after(self):
        url = self.ref["url"]
        with patch.object(d, "urlopen") as get:
            response = get.return_value.__enter__.return_value
            response.geturl.return_value = url
            response.headers = {"Date": "Sun, 29 Nov 2026 15:42:33 GMT", "Age": "90"}
            with patch.object(d.time, "time", return_value=d.epoch("2026-11-29T15:42:39Z")):
                with self.assertRaises(HTTPError) as caught:
                    d.fetch(url, timeout=3)
            self.assertEqual(caught.exception.code, 503)
            error = HTTPError(url, 429, "Retry later", {"Retry-After":"30"}, None)
            get.side_effect = error
            with self.assertRaises(HTTPError) as caught:
                d.fetch(url, timeout=3)
            self.assertIs(caught.exception, error)
