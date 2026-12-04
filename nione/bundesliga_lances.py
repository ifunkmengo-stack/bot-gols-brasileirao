"""Public Bundesliga calendar and live commentary for an already selected German fixture."""
import json
import re
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = "https://www.bundesliga.com/en/bundesliga/matchday/"
COMPETITION = "DFL-COM-000001"
SIDES = ("home", "away")
LIVE = {"FIRST_HALF", "SECOND_HALF"}
STATE = re.compile(r'<script\b[^>]*\bid=["\']ng-state["\'][^>]*>(.*?)</script>', re.I | re.S)
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
IDENT = re.compile(r"DFL-MAT-[A-Z0-9]+\Z")


def epoch(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("Horário sem fuso no site da Bundesliga")
    return dt.timestamp()


def state(page):
    tag = STATE.search(page)
    if not tag:
        raise ValueError("Página sem dados do calendário da Bundesliga")
    return json.loads(tag[1])


def board_url(fixture):
    season = re.fullmatch(r"(\d{4})/(\d{4})", str(fixture.get("leagueYear", "")))
    round_number = str(fixture.get("matchRound", ""))
    if (fixture.get("countryName") != "Germany" or fixture.get("leagueName") != "Bundesliga"
            or not season or int(season[2]) != int(season[1])+1
            or not round_number.isdigit() or not 1 <= int(round_number) <= 34):
        return None
    return f"{ROOT}{season[1]}-{season[2]}/{int(round_number)}"


def teams(game):
    return {side: [game["teams"][side].get("nameFull"), game["teams"][side].get("nameShort")]
            for side in SIDES}


def board(page, url):
    round_number = int(url.rsplit("/", 1)[1])
    refs = {}
    for key, pool in state(page).items():
        if not key.startswith(f"_getDataFromFirebase-/all/{COMPETITION}/") or "/matchesmatchday" not in key:
            continue
        for game in pool:
            slug = game.get("slugs", {}).get("slugLong", "")
            mid = game.get("matchId", "")
            if (game.get("dflDatalibraryCompetitionId") == COMPETITION and game.get("matchday") == round_number
                    and SLUG.fullmatch(slug) and IDENT.fullmatch(mid)):
                refs[mid] = dict(id=mid, kick=epoch(game["plannedKickOff"]), slug=slug,
                                 url=f"{url}/{slug}/liveticker/", scoreboard=None, **teams(game))
    return list(refs.values())


def parse_score(values):
    score = tuple(values[s] for s in SIDES)
    if any(type(v) is not int or v < 0 for v in score):
        raise ValueError("Placar da Bundesliga inválido")
    return score


def minute(clock):
    m, extra = clock["minute"], clock.get("injuryTime", 0)
    if type(m) is not int or type(extra) is not int or not 0 <= m <= 120 or not 0 <= extra <= 30:
        raise ValueError("Relógio da Bundesliga inválido")
    return m + extra


def awarded_side(detail, names):
    sentences = (detail.get("headline") or "", detail.get("text") or "")
    context = " ".join(sentences)
    if re.search(r"\?|\b(?:possible|potential|checking|appeal|appeals|cancelled|rescinded|missed|saved|under review)\b",
                 context, re.I):
        return None
    for sentence in sentences:
        for team_side in SIDES:
            for alias in filter(None, names[team_side]):
                club = re.escape(alias)
                pattern = (rf"(?:penalty (?:awarded to|for) {club}|(?:the referee|the official) "
                           rf"(?:goes to the monitor and decides to award|awards|decides to award) "
                           rf"{club} a penalty|{club} (?:are|have been) awarded a penalty)[.!]?")
                if re.fullmatch(pattern, sentence.strip(), re.I):
                    return team_side
    return None


def match(page, ref, now=None):
    now = time.time() if now is None else now
    games = [g for key, items in state(page).items()
             if key.startswith(f"_getDataFromFirebase-/en/{COMPETITION}/") and "slugs/slugLong" in key
             for g in items if g.get("matchId") == ref["id"] and g.get("slugs", {}).get("slugLong") == ref["slug"]]
    if len(games) != 1:
        raise ValueError("Partida da Bundesliga divergente")
    game = games[0]
    names = teams(game)
    if (game["dflDatalibraryCompetitionId"] != COMPETITION or epoch(game["plannedKickOff"]) != ref["kick"]
            or any(not set(filter(None, names[s])).intersection(ref[s]) for s in SIDES)):
        raise ValueError("Data ou clubes da Bundesliga divergentes")
    score = parse_score({s: game["score"][s]["live"] for s in SIDES})
    period = game["matchStatus"]
    live = period in LIVE
    result = dict(score=score, playing=live, final=period=="FINAL_WHISTLE", minute=None, events=[])
    if not live:
        return result
    clock = minute(game["minuteOfPlay"])
    result["minute"] = str(clock)
    last_score = None
    candidate = None
    last_award = None
    entries = sorted((e for e in game.get("liveBlogEntries", {}).values()
                      if e.get("matchSection") == period and e.get("playtime") and e.get("entryDate")
                      and not e.get("hidden")), key=lambda e: (e["order"], e["entryDate"]))
    for e in entries:
        at = epoch(e["entryDate"])
        when = minute(e["playtime"])
        # The ticker shows the ordinal minute (52nd minute begins at 51:00).
        # Other readers and the shared incident matcher expect elapsed time.
        elapsed_clock = f"{max(0, when-1)}:00"
        kind = e["entryType"]
        detail = e.get("detail") or {}
        side = e.get("side")
        raw_time = e["entryDate"]
        if detail.get("score") is not None:
            last_score = parse_score(detail["score"])
        # A newer play can be the kick even before the summary score changes.
        # Wait for a fresh explicit award if play has already moved on.
        candidate = None
        action = re.sub(r"[^a-z]", "", kind.lower())
        decision = str(detail.get("decision", "")).lower()
        labelled_side = detail.get("awardedTo")
        if labelled_side not in SIDES:
            labelled_side = None
        recent_side = last_award[0] if last_award and 0 <= when-last_award[1] <= 3 else None
        if kind == "goal" and side in SIDES:
            result["events"].append(dict(type="SCORE_CONFIRMED", side=side,
                                         time=elapsed_clock, createdAt=raw_time))
            last_award = None
        elif (action in ("penaltymissed", "missedpenalty", "penaltysaved", "savedpenalty")
              or (kind == "videoAssistant" and decision == "no penalty")):
            # A save may be attached to the goalkeeper. Use the attacking side
            # from the award or the explicit beneficiary when available.
            beneficiary = labelled_side or recent_side
            if not beneficiary and side in SIDES and action in ("penaltymissed", "missedpenalty"):
                beneficiary = side
            if beneficiary:
                result["events"].append(dict(type="NO_PENALTY" if kind == "videoAssistant" else "PENALTY_MISSED",
                                             side=beneficiary, time=elapsed_clock, createdAt=raw_time))
            last_award = None
        else:
            explicit = awarded_side(detail, names) if kind == "freetext" else None
            if kind == "videoAssistant" and decision == "penalty":
                explicit = labelled_side or awarded_side(detail, names)
            if explicit:
                last_award = explicit, when
                if last_score == score and 0 <= clock-when <= 1 and -2 <= now-at <= 12:
                    candidate = dict(type="PENALTY_AWARDED", side=explicit, time=elapsed_clock, createdAt=raw_time)
    if candidate and last_score == score:
        result["events"].append(candidate)
    return result


def fetch(url, timeout):
    with urlopen(url, timeout=timeout) as response:
        if response.geturl().rstrip("/") != url.rstrip("/"):
            raise ValueError("Redirecionamento inesperado na Bundesliga")
        if url.endswith("/liveticker/"):
            published = parsedate_to_datetime(response.headers.get("Date", "")).timestamp()
            if not -3 <= time.time()-published <= 15 or int(response.headers.get("Age", 0)) > 12:
                raise HTTPError(url, 503, "Narração temporariamente desatualizada", {}, None)
        data = response.read(5_000_001)
        if len(data) > 5_000_000:
            raise ValueError("Página demasiado grande")
        return data.decode("utf-8")


def install(fontes):
    old_url, old_refs, old_fetch = fontes.board_url, fontes.board_refs, fontes.fetch

    def board_for(source, fixture, leagues):
        return board_url(fixture) if source == "bundesliga" else old_url(source, fixture, leagues)

    def refs_for(source, url, read):
        return board(read(url), url) if source == "bundesliga" else old_refs(source, url, read)

    def fetch_for(url, *, timeout=6):
        if url.startswith(ROOT) and urlsplit(url).hostname == "www.bundesliga.com":
            return fetch(url, timeout)
        return old_fetch(url, timeout=timeout)

    fontes.board_url, fontes.board_refs, fontes.fetch = board_for, refs_for, fetch_for
    fontes.MATCH_READERS["bundesliga"] = match
