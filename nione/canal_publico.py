"""Use the public username verified by Telegram for the sender's numeric channel."""
import logging
import sqlite3
import threading
import time

import recibos

LOG = logging.getLogger("gols")
_active_receipts = None


def send_cooldown(db):
    entry = db.execute("SELECT value FROM meta WHERE key='goal_retry_health'").fetchone()
    return tuple(map(int, entry[0].split(","))) if entry else None


# During an outage a never-attempted goal can probe sendMessage itself. Its
# first delivery still goes through the sender's normal durable reservation.
FIRST_SEND_INTERVAL = 15
HEALTH_INTERVAL = 5


def extend_deadline(db, name, stamp):
    changed = db.execute("UPDATE meta SET value=CAST(max(CAST(value AS INTEGER),?) AS TEXT) WHERE key=?",
                         (stamp, name)).rowcount
    if not changed:
        db.execute("INSERT INTO meta(key,value) VALUES(?,?)", (name, str(stamp)))


def hold_new_goal(db, event=None):
    cooldown = send_cooldown(db)
    if not cooldown:
        return False
    active = _active_receipts
    now = active[1].clock() if active else time.time()
    explicit = db.execute("SELECT value FROM meta WHERE key='goal_write_retry_after'").fetchone()
    if explicit and now < int(explicit[0]):
        return True
    if not active or not active[0].is_alive():
        return False
    active[1].waiting.set()
    if event is None:
        return True
    with db:
        grant = db.execute("SELECT value FROM meta WHERE key='goal_proven_retry'").fetchone()
        if grant:
            target, expires = map(int, grant[0].split(","))
            if target == event and now <= expires:
                db.execute("DELETE FROM meta WHERE key='goal_proven_retry'")
                return False
        # The former two-field cooldown may have come from a 429. Honour its
        # original deadline once when upgrading an interrupted sender.
        db.execute("""INSERT INTO meta(key,value) SELECT 'goal_first_send_after',?
            WHERE NOT EXISTS (SELECT 1 FROM meta WHERE key='goal_first_send_after')""", (str(cooldown[0]),))
        advanced = db.execute("""UPDATE meta SET value=? WHERE key='goal_first_send_after'
            AND CAST(value AS INTEGER)<=? AND NOT EXISTS (
                SELECT 1 FROM meta WHERE key='goal_write_retry_after' AND CAST(value AS INTEGER)>?)
            AND EXISTS (SELECT 1 FROM goals WHERE id=? AND msg IS NULL AND NOT uncertain)
            AND NOT EXISTS (SELECT 1 FROM goal_delivery_times WHERE goal_id=? AND first_attempt IS NOT NULL)
            AND NOT EXISTS (SELECT 1 FROM goal_receipt_checks WHERE event=?)
            AND NOT EXISTS (SELECT 1 FROM send_attempts WHERE kind='goals' AND event=?)""",
            (str(int(now) + FIRST_SEND_INTERVAL + 1), now, now, event, event, event, event)).rowcount
    return not advanced


def acknowledge_send(db, now, *, posted=True):
    # A successful real post proves the write endpoint recovered. A Retry-After
    # explicitly issued during the request has precedence over this receipt.
    explicit = db.execute("SELECT value FROM meta WHERE key='goal_write_retry_after'").fetchone()
    if not explicit or now >= int(explicit[0]):
        removed = db.execute("""DELETE FROM meta WHERE key IN
            ('goal_retry_health','goal_first_send_after','goal_write_retry_after')""").rowcount
        if posted and _active_receipts:
            _active_receipts[1].confirmed_at = now
            if removed:
                _active_receipts[1].waiting.clear()
                db.execute("""UPDATE goal_receipt_checks SET next_check=min(next_check,?)
                    WHERE event IN (SELECT event FROM send_attempts WHERE kind='goals')""", (int(now),))


def pause_sends(db, exc, now, *, probe=False):
    code = getattr(exc, "code", None)
    requested = max(int(getattr(exc, "retry", 0) or 0), 60 if code == 429 else 0)
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        cooldown = send_cooldown(db)
        resume = cooldown[0] if cooldown else 0
        # No Bot API call occurs unless a goal is held or a missing delivery
        # has already been proved. Keep the check responsive for live matches.
        delay = HEALTH_INTERVAL
        wait = max(delay, requested)
        resume = max(resume, int(now) + wait + 1)
        if requested:
            extend_deadline(db, 'goal_write_retry_after', int(now) + requested + 1)
        if not probe:
            extend_deadline(db, 'goal_first_send_after', int(now) + max(requested, FIRST_SEND_INTERVAL) + 1)
        elif not cooldown:
            extend_deadline(db, 'goal_first_send_after', int(now) + max(requested, FIRST_SEND_INTERVAL) + 1)
        db.execute("DELETE FROM meta WHERE key='goal_retry_health'")
        db.execute("INSERT INTO meta(key,value) VALUES('goal_retry_health',?)",
                   (f"{resume},{delay}",))
    LOG.warning("Bot API indisponível para envio de gols (HTTP %s), nova consulta em %ss", code, wait)


class RetryHealth:
    """Verifique a Bot API apenas para entregas incertas ou retidas por falha real."""

    def __init__(self, telegram, clock=time.time):
        self.telegram = telegram
        self.clock = clock
        self.confirmed_at = None
        self.pending = None
        self.pending_lock = threading.Lock()
        self.waiting = threading.Event()

    def permit(self, db, row, proof_started):
        now = self.clock()
        cooldown = send_cooldown(db)
        if (not cooldown and self.confirmed_at is not None and row["attempted_at"] < self.confirmed_at
                and self.confirmed_at <= proof_started <= now <= self.confirmed_at + 45):
            return True
        # Called inside the receipt worker's write transaction only after a fresh
        # channel inspection has established absence. One controlled real write
        # can establish recovery even when getMe itself is returning 503.
        if (cooldown and _active_receipts and _active_receipts[1] is self
                and proof_started >= row["attempted_at"] + recibos.GRACE
                and 0 <= now - proof_started <= 10):
            deadlines = dict(db.execute("""SELECT key,CAST(value AS INTEGER) FROM meta
                WHERE key IN ('goal_write_retry_after','goal_first_send_after')"""))
            if (now >= deadlines.get('goal_write_retry_after', 0)
                    and now >= deadlines.get('goal_first_send_after', cooldown[0])):
                extend_deadline(db, 'goal_first_send_after', int(now) + FIRST_SEND_INTERVAL + 1)
                db.execute("INSERT OR REPLACE INTO meta VALUES('goal_proven_retry',?)",
                           (f"{row['event']},{int(now) + 10}",))
                return True
        with self.pending_lock:
            self.pending = row["event"], row["attempted_at"]
        return False

    def finish_pending(self, pending):
        with self.pending_lock:
            if self.pending == pending:
                self.pending = None

    def check(self, db):
        with self.pending_lock:
            pending = self.pending
        if not pending and not self.waiting.is_set():
            return False
        cooldown = send_cooldown(db)
        if cooldown and self.clock() < cooldown[0]:
            return False
        if pending and not db.execute("""SELECT 1 FROM send_attempts AS a JOIN goals AS g ON g.id=a.event
            WHERE a.kind='goals' AND a.event=? AND a.attempted_at=? AND g.uncertain=1""", pending).fetchone():
            self.finish_pending(pending)
            pending = None
        if not pending and not (cooldown and self.waiting.is_set()):
            return False
        # The receipt worker holds no transaction while waiting for Telegram.
        previous_health = self.confirmed_at
        try:
            me = self.telegram.call("getMe")
            if (not isinstance(me, dict) or me.get("is_bot") is not True
                    or type(me.get("id")) is not int or me["id"] <= 0):
                raise ValueError("getMe inválido")
        except Exception as exc:
            with db:
                db.execute("BEGIN IMMEDIATE")
                explicit = getattr(exc, "code", None) == 429 or getattr(exc, "retry", 0)
                if not explicit and (send_cooldown(db) != cooldown or self.confirmed_at != previous_health):
                    return False  # A newer response won the race with this probe.
                self.confirmed_at = None
                pause_sends(db, exc, self.clock(), probe=True)
            return False
        with db:
            db.execute("BEGIN IMMEDIATE")
            # A concurrent real send or a new provider limit supersedes this read.
            if send_cooldown(db) != cooldown:
                return False
            acknowledge_send(db, self.clock(), posted=False)
            self.confirmed_at = self.clock()
            self.waiting.clear()
            # Force fresh channel evidence (including third-party coverage) after getMe.
            if pending:
                self.finish_pending(pending)
                event, attempted = pending
                db.execute("""UPDATE goal_receipt_checks SET next_check=0 WHERE event=?
                    AND EXISTS (SELECT 1 FROM send_attempts WHERE kind='goals' AND event=? AND attempted_at=?)""",
                    (event, event, attempted))
        return True


def start(path, telegram, chat, inbox, *, include_incidents=True):
    def bind():
        global _active_receipts
        import bot
        with sqlite3.connect(path, timeout=15) as db:
            valid = db.execute("SELECT value FROM meta WHERE key='destination'").fetchone()
            if not valid or valid[0] != str(chat):
                return
            cached = db.execute("SELECT value FROM meta WHERE key='public_channel'").fetchone()
        info = getattr(telegram, "channel_info", None)
        delay = 15
        while info is None:
            try:
                info = telegram.call("getChat", chat_id=chat)
            except bot.ApiError as exc:
                if exc.code in (400, 401, 403, 404):
                    return
                if cached:
                    info = {"id": chat, "type": "channel", "username": cached[0]}
                else:
                    time.sleep(max(delay, exc.retry))
                    delay = min(120, delay * 2)
        if str(info.get("id")) != str(chat) or info.get("type") != "channel":
            return
        username = info.get("username") or ""
        with sqlite3.connect(path, timeout=15) as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES('public_channel',?)", (username,))
        if username:
            health = RetryHealth(telegram)
            worker = recibos.start(path, chat, username, notify=lambda: inbox.put(("receipt_ready", None)),
                                   include_incidents=include_incidents, retry_health=health)
            if worker is not None:
                _active_receipts = worker, health
            LOG.info("Conferência de entregas habilitada para @%s.", username)
    threading.Thread(target=bind, daemon=True, name="vinculo-canal").start()
