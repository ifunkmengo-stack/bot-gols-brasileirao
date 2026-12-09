"""Persist site observations until the main monitor commits them."""
import json
import sqlite3
import time


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS site_inbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT, game TEXT NOT NULL,
        added INTEGER NOT NULL, observed_at INTEGER NOT NULL, payload TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS site_penalty_observations(
        game TEXT NOT NULL, added INTEGER NOT NULL, source TEXT NOT NULL,
        side TEXT NOT NULL, match_clock TEXT NOT NULL, reported_at TEXT,
        first_seen INTEGER NOT NULL, home_score INTEGER NOT NULL, away_score INTEGER NOT NULL,
        playing INTEGER NOT NULL, resolved_on_arrival INTEGER NOT NULL,
        PRIMARY KEY(game, added, source, side, match_clock))""")


def configure_mode(db, enabled, now):
    """On resumption, accept only new site events and leave old receipts intact."""
    previous = db.execute("SELECT value FROM meta WHERE key='site_mode'").fetchone()
    if enabled and previous and previous[0] == "paused":
        db.execute("INSERT OR REPLACE INTO meta VALUES('sites_resumed_at',?)", (str(now),))
        db.execute("""INSERT OR REPLACE INTO meta
            SELECT 'site_incident_floor',cast(coalesce(max(id),0) AS TEXT) FROM incidents""")
    db.execute("INSERT OR REPLACE INTO meta VALUES('site_mode',?)",
               ("active" if enabled else "paused",))


def record_first_penalties(db, game, added, source, data, checked):
    awards = [e for e in data["events"] if e["type"] == "PENALTY_AWARDED"]
    if not awards:
        return
    last_outcome = {}
    for event in data["events"]:
        if event["type"] in ("PENALTY_MISSED", "NO_PENALTY", "SCORE_CONFIRMED"):
            side = event["side"]
            clock = tuple(map(int, event["time"].split(":")))
            last_outcome[side] = max(clock, last_outcome.get(side, (-1, -1)))
    for event in awards:
        side = event["side"]
        clock = tuple(map(int, event["time"].split(":")))
        db.execute("""INSERT INTO site_penalty_observations VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(game,added,source,side,match_clock) DO UPDATE SET
            reported_at=excluded.reported_at,first_seen=excluded.first_seen,
            home_score=excluded.home_score,away_score=excluded.away_score,
            playing=excluded.playing,resolved_on_arrival=excluded.resolved_on_arrival
            WHERE excluded.first_seen<first_seen""", (game, added, source, side,
            event["time"], event.get("createdAt"), checked, *data["score"], data["playing"],
            last_outcome.get(side, (-1, -1)) >= clock))


class SiteInbox:
    def __init__(self, path, game, added):
        self.path, self.game, self.added = path, game, added

    def put(self, frame):
        kind, payload = frame
        if kind != "external":
            raise ValueError("Evento inesperado do coletor")
        with sqlite3.connect(self.path, timeout=15) as db:
            db.execute("""INSERT INTO site_inbox(game,added,observed_at,payload)
                SELECT game,added,?,? FROM selected_games
                WHERE game=? AND added=? AND expires>?""",
                (int(time.time()), json.dumps(payload, ensure_ascii=False),
                 self.game, self.added, int(time.time())))


def forward(path, inbox):
    with sqlite3.connect(path, timeout=15) as db:
        setup(db)
        db.commit()
        cursor = 0
        while True:
            rows = db.execute("SELECT id FROM site_inbox WHERE id>? ORDER BY id LIMIT 32",
                              (cursor,)).fetchall()
            for (item,) in rows:
                inbox.put(("site_row", item))
                cursor = item
            if not rows:
                time.sleep(0.2)


def take(db, item):
    # Called in the same transaction as the existing external-event handler.
    row = db.execute("""SELECT q.payload FROM site_inbox q JOIN selected_games s
        ON s.game=q.game AND s.added=q.added WHERE q.id=? AND s.expires>?""",
        (item, int(time.time()))).fetchone()
    db.execute("DELETE FROM site_inbox WHERE id=?", (item,))
    if row is None:
        return None, None
    return "external", json.loads(row[0])
