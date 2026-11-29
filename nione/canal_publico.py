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


def hold_new_goal(db):
    # Only an active receipt worker in this process can release the circuit.
    active = _active_receipts
    if not active or not active[0].is_alive() or not send_cooldown(db):
        return False
    active[1].waiting.set()
    return True


def pause_sends(db, exc, now):
    code = getattr(exc, "code", None)
    with db:
        cooldown = send_cooldown(db)
        resume, previous = cooldown or (0, 0)
        delay = min(30, max(5, previous * 2))
        wait = max(delay, int(getattr(exc, "retry", 0) or 0), 60 if code == 429 else 0)
        resume = max(resume, int(now) + wait + 1)
        db.execute("DELETE FROM meta WHERE key='goal_retry_health'")
        db.execute("INSERT INTO meta(key,value) VALUES('goal_retry_health',?)", (f"{resume},{delay}",))
    LOG.warning("Bot API indisponível para envio de gols (HTTP %s), nova consulta em %ss", code, wait)


class RetryHealth:
    """Verifique a Bot API apenas para entregas incertas ou retidas por falha real."""

    def __init__(self, telegram, clock=time.time):
        self.telegram = telegram
        self.clock = clock
        self.confirmed_at = None
        self.pending = None
        self.waiting = threading.Event()

    def permit(self, db, row, proof_started):
        now = self.clock()
        cooldown = send_cooldown(db)
        if (not cooldown and self.confirmed_at is not None and row["attempted_at"] < self.confirmed_at
                and self.confirmed_at <= proof_started <= now <= self.confirmed_at + 45):
            return True
        if not cooldown or now >= cooldown[0]:
            self.pending = row["event"], row["attempted_at"]
        return False

    def check(self, db):
        pending, self.pending = self.pending, None
        cooldown = send_cooldown(db)
        if cooldown and self.clock() < cooldown[0]:
            return False
        if pending and not db.execute("""SELECT 1 FROM send_attempts AS a JOIN goals AS g ON g.id=a.event
            WHERE a.kind='goals' AND a.event=? AND a.attempted_at=? AND g.uncertain=1""", pending).fetchone():
            pending = None
        if not pending and not (cooldown and self.waiting.is_set()):
            return False
        # The receipt worker holds no transaction while waiting for Telegram.
        try:
            me = self.telegram.call("getMe")
            if (not isinstance(me, dict) or me.get("is_bot") is not True
                    or type(me.get("id")) is not int or me["id"] <= 0):
                raise ValueError("getMe inválido")
        except Exception as exc:
            self.confirmed_at = None
            pause_sends(db, exc, self.clock())
            return False
        self.confirmed_at = self.clock()
        self.waiting.clear()
        with db:
            db.execute("DELETE FROM meta WHERE key='goal_retry_health'")
            # Force fresh channel evidence (including third-party coverage) after getMe.
            if pending:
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
