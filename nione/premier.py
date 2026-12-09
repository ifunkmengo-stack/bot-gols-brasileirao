"""Add English Premier League fixtures alongside the user's other selections."""
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode

import bot
import selecao

LEAGUE = "cmr77dvkr005nrx06lp7rvp49"
LOG = logging.getLogger("premier")


def add_one(db, f, day, now):
    game = f["id"]
    if f.get("leagueId") != LEAGUE or not f.get("apiId") or not f.get("kickoffUtc"):
        return False
    if selecao.start(f).date() != day or f.get("matchStatus") not in {"LIVE", "SCHEDULED"}:
        return False
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(),
                           tzinfo=selecao.BRASILIA) + timedelta(hours=6)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM selected_games WHERE game=?", (game,)).fetchone():
            return False
        bot.seed_selected_game(db, f, now)
        cutoff = db.execute("SELECT COALESCE(MAX(id),0) FROM goals").fetchone()[0]
        excluded = {"events", "cards", "lineups", "substitutions", "statistics", "videos"}
        snapshot = {key: value for key, value in f.items() if key not in excluded}
        db.execute("""INSERT INTO selected_games(game,day,kickoff,expires,added,after_goal,fixture)
            VALUES(?,?,?,?,?,?,?)""", (game, day.isoformat(), int(selecao.start(f).timestamp()),
            int(end.timestamp()), now, cutoff, json.dumps(snapshot)))
    return True


def for_day(api, utc_day):
    page = 1
    seen = set()
    while True:
        params = dict(leagueId=LEAGUE, limit=100)
        if page > 1:
            params["page"] = page
        query = urlencode(params)
        rows = api.get(f"fixtures/date/{utc_day}?{query}")
        if not isinstance(rows, list):
            raise ValueError("Formato da agenda da GOAL API")
        current = {r["id"] for r in rows}
        if rows and not current.difference(seen):
            raise ValueError("A GOAL API repetiu a página de jogos")
        seen.update(current)
        yield from rows
        if len(rows) < 100:
            return
        page += 1


def sync(db, api, now):
    day = datetime.fromtimestamp(now, selecao.BRASILIA).date()
    existing = {r[0] for r in db.execute("SELECT game FROM selected_games WHERE day=?",
                                         (day.isoformat(),))}
    added = []
    for utc_day in (day, day + timedelta(days=1)):
        for f in for_day(api, utc_day):
            if (f.get("leagueId") != LEAGUE or f["id"] in existing or
                    not f.get("kickoffUtc") or selecao.start(f).date() != day or
                    f.get("matchStatus") not in {"LIVE", "SCHEDULED"}):
                continue
            if int(selecao.start(f).timestamp()) <= now:
                detail = api.get("fixtures/" + f["id"])
                if detail.get("id") != f["id"] or detail.get("matchStatus") != "LIVE":
                    continue
                f = detail
            if add_one(db, f, day, now):
                added.append(f["id"])
                existing.add(f["id"])
                LOG.info("Premier League: %s x %s", f.get("homeTeamName"), f.get("awayTeamName"))
    return added


def from_live(db, fixtures, now):
    day = datetime.fromtimestamp(now, selecao.BRASILIA).date()
    known = {r[0] for r in db.execute("SELECT game FROM selected_games WHERE day=?", (day.isoformat(),))}
    added = set()
    for f in fixtures:
        if (f.get("leagueId") == LEAGUE and f.get("id") and f["id"] not in known
                and f.get("matchStatus") == "LIVE" and f.get("kickoffUtc")
                and all(str(f.get(k)).isdigit() for k in ("homeTeamScore", "awayTeamScore"))
                and selecao.start(f).timestamp() <= now and add_one(db, f, day, now)):
            added.add(f["id"])
            known.add(f["id"])
    return added


def next_sync(now, failures, exc=None):
    if exc is not None:
        delay = min(7200, 60 * 2 ** min(7, failures))
        code = getattr(exc, "code", None)
        if code in (401, 403, 429):
            delay = max(delay, 900)
        return now + max(delay, int(getattr(exc, "retry", 0) or 0))
    local = datetime.fromtimestamp(now, selecao.BRASILIA)
    midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), selecao.BRASILIA)
    return min(now + 7200, int(midnight.timestamp()))


def run(path, api):
    with sqlite3.connect(path, timeout=15) as db:
        db.row_factory = sqlite3.Row
        failures = 0
        while True:
            now = int(time.time())
            saved = db.execute("SELECT value FROM meta WHERE key='premier_next_sync'").fetchone()
            if saved and int(saved[0]) > now:
                time.sleep(int(saved[0]) - now)
                continue
            try:
                sync(db, api, now)
            except Exception as exc:
                due = next_sync(now, failures, exc)
                failures += 1
                LOG.warning("Consulta da agenda falhou (%s). Nova tentativa em %ss.",
                            type(exc).__name__, due - now)
            else:
                failures = 0
                due = next_sync(now, 0)
            with db:
                db.execute("INSERT OR REPLACE INTO meta VALUES('premier_next_sync',?)", (str(due),))


def start(path, key):
    threading.Thread(target=run, args=(path, bot.GoalAPI(key)), daemon=True,
                     name="agenda-premier-league").start()
