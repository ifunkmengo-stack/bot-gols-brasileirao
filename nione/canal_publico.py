"""Use the public username verified by Telegram for the sender's numeric channel."""
import logging
import sqlite3
import threading
import time

import recibos

LOG = logging.getLogger("gols")


class RetryHealth:
    """Acompanhe a Bot API exclusivamente para reenvios ambíguos já conferidos."""

    def __init__(self, telegram, clock=time.time):
        self.telegram = telegram
        self.clock = clock
        self.confirmed_at = None
        self.pending = None

    def permit(self, db, row, proof_started):
        now = self.clock()
        if (self.confirmed_at is not None and row["attempted_at"] < self.confirmed_at
                and self.confirmed_at <= proof_started <= now <= self.confirmed_at + 45):
            return True
        cooldown = db.execute("SELECT value FROM meta WHERE key='goal_retry_health'").fetchone()
        resume, previous = map(int, cooldown[0].split(",")) if cooldown else (0, 0)
        if now >= resume:
            self.pending = row["event"], row["attempted_at"], previous
        return False

    def check(self, db):
        if self.pending is None:
            return
        event, attempted, previous = self.pending
        self.pending = None
        exists = db.execute("""SELECT 1 FROM send_attempts AS a JOIN goals AS g ON g.id=a.event
            WHERE a.kind='goals' AND a.event=? AND a.attempted_at=? AND g.uncertain=1""",
            (event, attempted)).fetchone()
        if not exists:
            return
        # The receipt worker holds no transaction while waiting for Telegram.
        try:
            me = self.telegram.call("getMe")
            if not isinstance(me, dict) or me.get("is_bot") is not True or type(me.get("id")) is not int or me["id"] <= 0:
                raise ValueError("getMe inválido")
        except Exception as exc:
            self.confirmed_at = None
            code = getattr(exc, "code", None)
            delay = min(120, max(15, previous * 2))
            wait = max(delay, int(getattr(exc, "retry", 0) or 0), 60 if code == 429 else 0)
            resume = int(self.clock()) + wait + 1
            with db:
                db.execute("DELETE FROM meta WHERE key='goal_retry_health'")
                db.execute("INSERT INTO meta(key,value) VALUES('goal_retry_health',?)",
                           (f"{resume},{delay}",))
            LOG.warning("Bot API indisponível para reenvio de gol (HTTP %s), nova consulta em %ss", code, wait)
            return
        self.confirmed_at = self.clock()
        with db:
            db.execute("DELETE FROM meta WHERE key='goal_retry_health'")
            # Force fresh channel evidence (including third-party coverage) after getMe.
            db.execute("""UPDATE goal_receipt_checks SET next_check=0 WHERE event=?
                AND EXISTS (SELECT 1 FROM send_attempts WHERE kind='goals' AND event=? AND attempted_at=?)""",
                (event, event, attempted))


def start(path, telegram, chat, inbox, *, include_incidents=True):
    def bind():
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
            recibos.start(path, chat, username, notify=lambda: inbox.put(("receipt_ready", None)),
                          include_incidents=include_incidents, retry_health=RetryHealth(telegram))
            LOG.info("Conferência de entregas habilitada para @%s.", username)
    threading.Thread(target=bind, daemon=True, name="vinculo-canal").start()
