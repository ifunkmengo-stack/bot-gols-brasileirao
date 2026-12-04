"""Budget aggregate GOAL REST checks while the live socket is unavailable."""
import json
import math
from datetime import datetime, timezone


def pending(db, now, final_checks):
    # Upcoming selected games still enter the WebSocket watch list in bot.monitor.
    # After a match, keep the original final-score reconciliation schedule.
    return db.execute("""SELECT s.*,v.stamp AS verified FROM selected_games s
        JOIN games m ON m.id=s.game LEFT JOIN verified_results v ON v.game=s.game
        WHERE s.expires>? AND s.kickoff<=? AND (v.game IS NULL OR m.final_step<?)
        ORDER BY s.kickoff,s.game""", (now, now, final_checks)).fetchall()


class OutagePoll:
    def __init__(self):
        self.last_bulk = 0

    def delay_after_error(self, db, now, error, poll_interval):
        retry = max(0, int(getattr(error, "retry", 0) or 0))
        limited = getattr(error, "code", None) == 429
        if retry or limited:
            wait = retry or 300
            with db:
                db.execute("""INSERT INTO meta(key,value) VALUES('goal_poll_retry_after',?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value
                    WHERE CAST(value AS INTEGER)<CAST(excluded.value AS INTEGER)""",
                    (str(math.ceil(now + wait)),))
            if limited:
                return max(5, wait)
        return max(poll_interval, retry)

    def reserve(self, db, api, now, live):
        if not live or now - self.last_bulk < 20:
            return False
        status = dict(db.execute("""SELECT key,value FROM meta
            WHERE key IN ('ws_online','ws_subscriptions','goal_poll_retry_after')"""))
        if now < int(status.get("goal_poll_retry_after", 0)):
            return False
        # The stream exposes a count, not the subscribed IDs. Fewer subscriptions
        # than selected live fixtures proves that some fixtures lack push coverage.
        if status.get("ws_online") == "1" and int(status.get("ws_subscriptions", 0)) >= live:
            return False
        # Spend at most 8% of the currently reported balance (24 calls maximum
        # per quota period). With no current headers, allow just one per UTC day.
        day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        known = api.remaining is not None and api.reset is not None and api.reset > now
        window = str(api.reset) if known else day
        budget = min(24, max(0, api.remaining - 12) // 12) if known else 1
        if not budget:
            return False
        key = "goal_extra_poll" if known else "goal_extra_unmetered"
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        previous, used = json.loads(row[0]) if row else (None, 0)
        if previous != window:
            used = 0
        if used >= budget:
            return False
        with db:
            db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps([window, used + 1])))
        self.last_bulk = now
        return True


def team_id(f, side):
    return f.get(side + "TeamId") or (f.get(side + "Team") or {}).get("id")


def publish_live(inbox, fixtures, selection, enrich, api, cache, extra=False):
    from bot import country_flag
    selected = {r["game"]: r for r in selection}
    snapshots = {r["game"]: json.loads(r["fixture"]) for r in selection}
    ready = []
    for f in fixtures:
        item = dict(f)
        saved = snapshots.get(f["id"], {})
        for side in ("home", "away"):
            key = side + "Team"
            team = f.get(key) or {}
            registered = saved.get(key) or {}
            if (not country_flag(team.get("country")) and country_flag(registered.get("country"))
                    and team_id(f, side) and team_id(f, side) == team_id(saved, side)):
                item[key] = dict(team, country=registered["country"])
        ready.append(item)
    inbox.put(("live", ready))
    if extra or not ready:
        return
    # The existing roster lookup mutates the fixture's team fields. Isolate them
    # from the snapshot already handed to the scoring thread.
    copies = [dict(f, homeTeam=dict(f.get("homeTeam") or {}),
                   awayTeam=dict(f.get("awayTeam") or {})) for f in ready]
    enrich(copies, api, cache, snapshots)
    changes = []
    for before, after in zip(ready, copies):
        if after["id"] not in selected:
            continue
        for side in ("home", "away"):
            key = side + "Team"
            country = after[key].get("country")
            if country_flag(country) and country_flag(country) != country_flag((before.get(key) or {}).get("country")):
                changes.append((after["id"], selected[after["id"]]["added"], side, team_id(after, side), country))
    if changes:
        inbox.put(("countries", changes))


def update_countries(db, changes, now):
    import bot
    for game, added, side, ident, country in changes:
        if side not in ("home", "away") or not ident or not bot.country_flag(country):
            continue
        row = db.execute("""SELECT s.fixture,m.league FROM selected_games s JOIN games m ON m.id=s.game
            WHERE s.game=? AND s.added=? AND s.expires>?""", (game, added, now)).fetchone()
        if row is None or row["league"] not in bot.LEAGUES:
            continue
        fixture = json.loads(row["fixture"])
        if team_id(fixture, side) != ident:
            continue
        key = side + "Team"
        fixture[key] = dict(fixture.get(key) or {}, country=country)
        _, flag = bot.team(fixture, side, bot.LEAGUES[row["league"]])
        column = "hflag" if side == "home" else "aflag"
        db.execute(f"UPDATE games SET {column}=? WHERE id=?", (flag, game))


def apply(source):
    """Integrate with the image's existing REST handlers without duplicating its feed worker."""
    series = [
        ('def poll_feed(path, api, inbox):\n',
         'def poll_feed(path, api, inbox):\n    import cobertura_ao_vivo\n    import premier\n'
         '    outage = cobertura_ao_vivo.OutagePoll()\n'),
        ('selection = selecao.window(db, now)',
         'selection = cobertura_ao_vivo.pending(db, now, len(FINAL_CHECKS))'),
        ('            due = changed or now >= next_poll\n',
         '''            due = changed or now >= next_poll
            live_count = sum(1 for r in selection if r["verified"] is None and now-r["kickoff"] < 4*3600)
            extra = not due and outage.reserve(db, api, now, live_count)
'''),
        ('                if due:\n', '                if due or extra:\n'),
        ('                        rows = api.get("fixtures/live")\n                        if not isinstance(rows,list):',
         '''                        if live_count:
                            outage.last_bulk = now
                            rows = api.get("fixtures/live")
                        else:
                            rows = None
                        if live_count and not isinstance(rows,list):'''),
        ('if isinstance(exc, ApiError) and exc.code in (401,403,429):',
         'if isinstance(exc, ApiError) and (exc.code in (401,403,429) or exc.retry):'),
        ('                    fixtures = [f for f in rows or () if f.get("id") in allowed]',
         '''                    if rows:
                        new_games = premier.from_live(db, rows, now)
                        if new_games:
                            allowed.update(new_games)
                            selection = cobertura_ao_vivo.pending(db, now, len(FINAL_CHECKS))
                            last_selection = allowed
                    fixtures = [f for f in rows or () if f.get("id") in allowed]'''),
        ('''                    snapshots = {r["game"]:json.loads(r["fixture"]) for r in selection}
                    add_club_countries(fixtures,api,club_cache,snapshots)
                    if rows is not None:
                        inbox.put(("live",fixtures))''',
         '''                    if rows is not None:
                        cobertura_ao_vivo.publish_live(inbox, fixtures, selection,
                            add_club_countries, api, club_cache, extra)'''),
        ('                    refresh_scores(db,api,inbox,active,now,next_detail)',
         '''                    if extra:
                        continue
                    refresh_scores(db,api,inbox,active,now,next_detail)'''),
        ('delay = max(5, exc.retry or 300) if isinstance(exc,ApiError) and exc.code==429 else POLL',
         'delay = outage.delay_after_error(db, time.time(), exc, POLL)'),
    ]
    begin, sep, tail = source.partition("def poll_feed(")
    worker, sep2, end = tail.partition("\ndef monitor(")
    if not sep or not sep2:
        raise ValueError("Worker REST incompatível")
    worker = sep + worker
    for old, new in series:
        if worker.count(old) != 1:
            raise ValueError("Trecho de polling incompatível: " + old.splitlines()[0])
        worker = worker.replace(old, new, 1)
    old = '                elif kind=="names":'
    delivery = 'if kind in ("live","detail","push","names","decisions","external"'
    if end.count(old) != 1 or end.count(delivery) != 1:
        raise ValueError("Processador de países incompatível")
    end = end.replace(old, '                elif kind=="countries":\n'
                           '                    import cobertura_ao_vivo\n'
                           '                    cobertura_ao_vivo.update_countries(db,payload,now)\n' + old)
    return begin + worker + sep2 + end.replace(delivery, delivery + ',"countries"')
