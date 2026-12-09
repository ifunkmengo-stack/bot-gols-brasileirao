"""Read selected official league scoreboards during a live-feed outage."""
import json
import math
from datetime import datetime, timezone
from urllib.parse import urlencode


class LeagueBoards:
    def __init__(self):
        self.last_group = None
        self.finished = set()
        self.missing = set()
        self.next_probe = 0

    def probe_due(self, api, now):
        return (self.missing and now >= self.next_probe and api.reset and api.reset > now
                and api.remaining is not None and api.remaining > 8)


    def fetch(self, api, inbox, selection, missing, now):
        from bot import ApiError, LOG

        self.finished.intersection_update(row["game"] for row in selection)
        self.missing = missing - self.finished
        self.next_probe = now + 120
        groups = {}
        end = now
        for row in selection:
            if row["game"] not in self.missing or row["verified"] is not None or not 0 <= now - row["kickoff"] < 4 * 3600:
                continue
            end = max(end, row["kickoff"] + 130 * 60)
            saved = json.loads(row["fixture"])
            group = (datetime.fromtimestamp(row["kickoff"], timezone.utc).date().isoformat(), saved["leagueId"])
            groups.setdefault(group, {})[row["game"]] = saved
        if not groups or (api.reset and api.reset > now and api.remaining is not None and api.remaining <= 2):
            return
        # Reserve the planned bulk calls plus eight reconciliation requests.
        # Spread the spare daily quota across the remaining match window.
        if api.reset and api.reset > now and api.remaining is not None:
            horizon = max(60, min(end, api.reset) - now)
            spare = api.remaining - 8 - math.ceil(api.scheduled_feed_calls())
            self.next_probe = now + (max(10, math.ceil(horizon / spare)) if spare > 0 else horizon)
        # One request covers every selected match in this league. Rotate the
        # groups on successive polls when several leagues lose the bulk feed.
        ordered = sorted(groups)
        group = next((g for g in ordered if self.last_group and g > self.last_group), ordered[0])
        self.last_group = group
        day, league = group
        try:
            fixtures = api.get("fixtures/date/" + day + "?" + urlencode({"leagueId": league, "limit": 100}))
        except ApiError as exc:
            if exc.code in (401, 403, 429) or exc.retry:
                raise
            LOG.warning("Placar por liga indisponível (HTTP %s).", exc.code)
            return
        for f in fixtures if isinstance(fixtures, list) else ():
            if not isinstance(f, dict):
                continue
            saved = groups[group].get(f.get("id"))
            if saved and f.get("leagueId") == league and f.get("matchStatus") in ("LIVE", "HALF_TIME", "FINISHED"):
                if all(saved.get(k) and saved[k] == f.get(k) for k in ("homeTeamId", "awayTeamId")):
                    inbox.put(("league_score", f))
                    if f["matchStatus"] == "FINISHED":
                        self.finished.add(f["id"])
                        self.missing.discard(f["id"])


def advance(db, fixture, now, started):
    from bot import ingest, timestamp
    if not max(timestamp(fixture.get("updatedAt")), timestamp(fixture.get("clockUpdatedAt"))):
        return False
    old = db.execute("SELECT h,a FROM games WHERE id=?", (fixture["id"],)).fetchone()
    values = [fixture.get(k) for k in ("homeTeamScore", "awayTeamScore")]
    if not old or not all(str(v).isdigit() for v in values):
        return False
    h, a = map(int, values)
    # In a score-only snapshot, a change by both teams has no reliable order.
    # The regular event/detail reader handles that and official reversals.
    if not ((h > old[0] and a == old[1]) or (a > old[1] and h == old[0])):
        return False
    return ingest(db, fixture, now, started, feed="league_score")


def fill_missing(db, fixture):
    """A delayed/partial goal event can complete an existing confirmed score."""
    from bot import SCORE, anulacao, field, player_id
    for event in fixture.get("events") or ():
        if str(event.get("type")).upper() != "GOAL" or anulacao.decision(event):
            continue
        period = str(event.get("scoreInfoTime", "")).lower()
        if "penalt" in period or "shootout" in period:
            continue
        score = SCORE.fullmatch(str(event.get("score") or ""))
        if not score:
            continue
        for side in ("home", "away"):
            scorer, assist = (field(event, side + role) for role in ("Scorer", "Assist"))
            if not (scorer or assist):
                continue
            db.execute("""UPDATE goals SET scorer=coalesce(scorer,?), assist=coalesce(assist,?),
                scorer_id=coalesce(scorer_id,?), assist_id=coalesce(assist_id,?)
                WHERE game=? AND h=? AND a=? AND side=? AND NOT cancelled AND review_at IS NULL
                AND correction IS NULL AND (scorer IS NULL OR ? IS NULL OR scorer=?)
                AND (assist IS NULL OR ? IS NULL OR assist=?)
                AND NOT EXISTS (SELECT 1 FROM goals old WHERE old.game=goals.game
                    AND old.h=goals.h AND old.a=goals.a AND old.cancelled)""",
                (scorer, assist, (player_id(event.get(side+"ScorerId")) or None) if scorer else None,
                 (player_id(event.get(side+"AssistId")) or None) if assist else None,
                 fixture["id"], *score.groups(), side, scorer, scorer, assist, assist))
