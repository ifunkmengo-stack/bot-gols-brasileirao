"""Persist site observations until the main monitor commits them."""
import json
import sqlite3
import time


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS site_inbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT, game TEXT NOT NULL,
        added INTEGER NOT NULL, observed_at INTEGER NOT NULL, payload TEXT NOT NULL)""")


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
