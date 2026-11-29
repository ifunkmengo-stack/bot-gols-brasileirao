"""Record when a selected goal first reaches the bot and when a real send begins."""
import time


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS goal_delivery_times(
        goal_id INTEGER PRIMARY KEY, first_observed INTEGER, feed TEXT, snapshot_stamp INTEGER,
        first_attempt INTEGER, acknowledged INTEGER, telegram_date INTEGER)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS goal_receipt_time AFTER UPDATE OF msg ON goals
        WHEN OLD.msg IS NULL AND NEW.msg IS NOT NULL BEGIN
            INSERT INTO goal_delivery_times(goal_id,acknowledged) VALUES(NEW.id,unixepoch())
            ON CONFLICT(goal_id) DO UPDATE SET acknowledged=coalesce(acknowledged,excluded.acknowledged);
        END""")


def observed(db, game, floor, now, feed, stamp):
    db.execute("""INSERT OR IGNORE INTO goal_delivery_times(goal_id,first_observed,feed,snapshot_stamp)
        SELECT id,?,?,? FROM goals WHERE id>? AND game=? AND NOT stats_only""",
        (now, feed, stamp or None, floor, game))


def sending(db, kind, key):
    if kind == "goals":
        db.execute("""INSERT INTO goal_delivery_times(goal_id,first_attempt) VALUES(?,?)
            ON CONFLICT(goal_id) DO UPDATE SET first_attempt=coalesce(first_attempt,excluded.first_attempt)""",
            (key, int(time.time())))
