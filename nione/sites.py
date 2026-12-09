"""Independent site collectors. Each live match gets its own polling loop per source."""
import fcntl
import logging
import os
import sqlite3
import threading
import time

import bot
import bundesliga_lances
import espn_page
import fontes
from site_queue import SiteInbox, setup
from penalty_text import adapt
from espn_live import fetch_summary, read_plays, read_summary

LOG = logging.getLogger("sites")
context = threading.local()
all_selected = fontes.selected


class SelectionEnded(BaseException):
    """Stop this match's reader when its selection expires or changes."""


def active_selection(db, now):
    try:
        mode = db.execute("SELECT value FROM meta WHERE key='site_mode'").fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: meta":
            raise
        return ()
    if not mode or mode[0] != "active":
        return ()
    return all_selected(db, now)


def only_this_match(db, now):
    batch = [r for r in active_selection(db, now) if (r[0], r[1]) == context.match]
    if not batch:
        raise SelectionEnded
    return batch


def collect(path, source, match):
    context.match = match
    try:
        fontes.worker(path, source, bot.LEAGUES, bot.CLUB_NAMES,
                      SiteInbox(path, *match))
    except SelectionEnded:
        return
    except Exception:
        LOG.exception("Coletor interrompido: %s %s", source, match[0])


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    path = os.environ["GOALBOT_DB"]
    with open(path + ".sites.lock", "a") as lock, sqlite3.connect(path, timeout=15) as db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        setup(db)
        db.commit()
        fontes.selected = only_this_match
        fontes.espn_penalty = adapt(fontes.espn_penalty)
        fontes.fetch = fetch_summary(fontes.fetch)
        fontes.MATCH_READERS["espn"] = read_summary(fontes.MATCH_READERS["espn"])
        fontes.MATCH_READERS["espn_pagina"] = espn_page.parse
        fontes.espn_play_page = read_plays(fontes.espn_play_page)
        bundesliga_lances.install(fontes)
        jobs = {}
        while True:
            live = {(r[0], r[1]) for r in active_selection(db, int(time.time()))}
            jobs = {key: thread for key, thread in jobs.items() if thread.is_alive()}
            for match in live:
                for source in (*fontes.MATCH_READERS, "espn_lances"):
                    key = source, match
                    if key in jobs:
                        continue
                    thread = threading.Thread(target=collect, args=(path, source, match),
                                              daemon=True, name=f"{source}:{match[0]}")
                    jobs[key] = thread
                    thread.start()
            time.sleep(2)


if __name__ == "__main__":
    main()
