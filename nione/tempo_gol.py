"""Record when a selected goal first reaches the bot and when a real send begins."""
import math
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


def aguardar_telegram(db, now, seconds):
    with db:
        db.execute("""INSERT INTO meta(key,value) VALUES('goal_write_retry_after',?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            WHERE CAST(excluded.value AS INTEGER)>CAST(value AS INTEGER)""",
            (str(math.ceil(now + seconds)),))


def telegram_em_pausa(db, now):
    return db.execute("""SELECT 1 FROM meta WHERE key='goal_write_retry_after'
        AND CAST(value AS INTEGER)>?""", (now,)).fetchone() is not None


def retomar_envios(db, now):
    # A reserva precede o POST. Também cobre uma queda do processo antes do recibo.
    tentativas = db.execute("""SELECT g.id, a.attempted_at FROM selected_goals g
        JOIN send_attempts a ON a.event=g.id AND a.kind='goals'
        WHERE g.uncertain AND g.msg IS NULL AND NOT g.cancelled
        AND g.review_at IS NULL AND g.correction IS NULL""").fetchall()
    with db:
        db.executemany("UPDATE goals SET uncertain=0 WHERE id=? AND msg IS NULL",
                       [(event,) for event, attempted in tentativas if now >= attempted + 5])
    return bool(tentativas)
