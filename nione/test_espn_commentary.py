import unittest
from copy import deepcopy
from datetime import datetime

from espn_commentary import add_commentary_events

# Freiburg x RB Leipzig, ESPN 401884724. These are the relevant fields from
# commentary 52–56; the source provided no "play" in rows 53 and 54.
FREIBURG = {"id": "401884724", "home": ["Freiburg", "SC Freiburg"], "away": ["RB Leipzig"]}
ANCHOR = "2026-11-29T15:39:16Z"
NOW = datetime.fromisoformat(ANCHOR.replace("Z", "+00:00")).timestamp() + 4


def line(sequence, value, label, text):
    return dict(sequence=sequence, time={"value": value, "displayValue": label}, text=text)


SHOT = line(52, 2930, "49'", "Attempt blocked. Benjamin Henrichs (RB Leipzig) left footed shot from the centre of the box is blocked. Assisted by Antonio Nusa.")
SHOT["play"] = dict(period={"number": 2}, wallclock=ANCHOR, clock=SHOT["time"])
CONCEDED = line(53, 2933, "49'", "Penalty conceded by Derry Scherhant (Freiburg) after a foul in the penalty area.")
AWARD = line(54, 2933, "49'", "Penalty RB Leipzig. Benjamin Henrichs draws a foul in the penalty area.")
VAR = line(55, 2936, "49'", "VAR Decision: Penalty RB Leipzig.")
SCORED = line(56, 3144, "53'", "Goal! Freiburg 2, RB Leipzig 1. Christopher Nkunku (RB Leipzig) converts the penalty with a right footed shot to the high centre of the goal.")
EARLIER = dict(type="PENALTY_AWARDED", side="away", time="48:56", createdAt="2026-11-29T15:39:22Z")


def decide(text, aliases):
    # The integration uses the production parser. This stub only recognizes
    # the two explicit sentences from this game and checks its team inputs.
    if aliases["away"] == FREIBURG["away"] and text in (CONCEDED["text"], AWARD["text"]):
        return "PENALTY_AWARDED", "away"


def read(records, *, now=NOW, playing=True, period=2, clock="49'", known=()):
    data = {"header": {"competitions": [{"status": {"period": period, "displayClock": clock}}]},
            "commentary": records}
    detail = {"playing": playing, "events": list(known)}
    return add_commentary_events(data, FREIBURG, detail, decide, now=now)["events"]


class UnstructuredCommentaryTests(unittest.TestCase):
    def test_real_concession_and_award_share_clock_and_conservative_time(self):
        events = read([SHOT, CONCEDED, AWARD])
        self.assertEqual(events, [dict(type="PENALTY_AWARDED", side="away", time="48:53", createdAt=ANCHOR)])
        self.assertEqual(read([SHOT, dict(AWARD, sequence=53)]), events)

    def test_stale_clock_end_or_wrong_period(self):
        for kwargs in (dict(now=NOW+80), dict(now=NOW-10), dict(period=1), dict(clock="53'"),
                       dict(clock="HT"), dict(playing=False)):
            self.assertEqual(read([SHOT, CONCEDED], **kwargs), [])
        first_half_anchor = deepcopy(SHOT)
        first_half_anchor["play"]["period"]["number"] = 1
        self.assertEqual(read([first_half_anchor, CONCEDED]), [])
        self.assertEqual(read([dict(CONCEDED, sequence=1)]), [])

    def test_stoppage_and_restart_are_distinct(self):
        shot = deepcopy(SHOT)
        shot["play"].update(clock={"displayValue": "45'+4'", "value": 2900}, period={"number": 1})
        award = dict(CONCEDED, time={"displayValue": "45'+4'", "value": 2903})
        self.assertEqual(len(read([shot, award], period=1, clock="45'+4'")), 1)
        self.assertEqual(read([shot, award], period=2), [])
        boundary = line(53, 2700, "45'", "Second Half begins Freiburg 2, RB Leipzig 0.")
        self.assertEqual(read([SHOT, boundary, dict(CONCEDED, sequence=54)]), [])

    def test_reject_discontinuous_or_unordered_reports_and_excessive_clock_gap(self):
        for rows in ([SHOT, dict(CONCEDED, sequence=60)], [SHOT, dict(CONCEDED, sequence=51)],
                     [SHOT, dict(CONCEDED, time={"value": 2929, "displayValue": "49'"})],
                     [SHOT, dict(CONCEDED, time={"value": 2950, "displayValue": "50'"})],
                     [SHOT, line(53, 2932, "49'", "VAR checking a possible penalty."), AWARD]):
            self.assertEqual(read(rows), [])

    def test_unstructured_outcome_blocks_new_and_known_awards(self):
        for text in (SCORED["text"], "Penalty saved! Benjamin Henrichs (RB Leipzig) fails to score.",
                     "VAR Decision: No Penalty RB Leipzig.", "Penalty RB Leipzig cancelled."):
            outcome = dict(SCORED, sequence=55, text=text)
            self.assertEqual(read([SHOT, CONCEDED, AWARD, outcome], known=[EARLIER]), [])
            self.assertEqual(read([SHOT, CONCEDED, AWARD, dict(outcome, time={})], known=[EARLIER]), [])

    def test_unknown_team_or_review_is_not_confirmation(self):
        for text in ("Penalty Some Other Team.", "VAR checking a possible penalty for RB Leipzig."):
            self.assertEqual(read([SHOT, dict(CONCEDED, text=text)]), [])
