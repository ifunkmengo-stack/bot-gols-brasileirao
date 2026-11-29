"""Use the public username verified by Telegram for the sender's numeric channel."""
import logging
import sqlite3
import threading
import time

import recibos

LOG = logging.getLogger("gols")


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
                          include_incidents=include_incidents)
            LOG.info("Conferência de entregas habilitada para @%s.", username)
    threading.Thread(target=bind, daemon=True, name="vinculo-canal").start()
