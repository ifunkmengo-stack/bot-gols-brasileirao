"""Reconcile uncertain goal sends using fresh public evidence from the destination channel."""
import base64
import json
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.request import urlopen

LOG = logging.getLogger("gols.recibos")
GRACE = 45
MAX_AGE = 45
TAIL_INTERVAL = 90
CHANNEL = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}\Z")


class ChannelPage(HTMLParser):
    """Extract only a widget's own message text, published timestamp and channel ID."""
    def __init__(self, username):
        super().__init__()
        self.username = username.casefold()
        self.posts = {}
        self.peers = {}
        self.post_id = None
        self.depth = self.text_depth = self.error_depth = 0
        self.errors = []
        self.text = []
        self.posted = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "div":
            self.depth += 1
            if "tgme_widget_message" in classes and "data-post" in a:
                channel, _, mid = a["data-post"].rpartition("/")
                if channel.casefold() == self.username and mid.isdecimal():
                    self.post_id, self.wrapper = int(mid), self.depth
                    try:
                        view = a.get("data-view") or ""
                        proof = json.loads(base64.urlsafe_b64decode(view + "=" * (-len(view) % 4)))
                        if int(proof["p"]) == self.post_id:
                            self.peers[self.post_id] = abs(int(proof["c"]))
                    except (TypeError, ValueError, KeyError):
                        pass
                    self.text, self.posted = [], None
            if self.post_id and "tgme_widget_message_text" in classes:
                self.text_depth = self.depth
            if "tgme_widget_message_error" in classes:
                self.error_depth = self.depth
        if self.text_depth and tag == "br":
            self.text.append("\n")
        if self.post_id and tag == "time" and a.get("datetime"):
            self.posted = int(datetime.fromisoformat(a["datetime"].replace("Z", "+00:00")).timestamp())

    def handle_data(self, value):
        if self.text_depth:
            self.text.append(value)
        if self.error_depth:
            self.errors.append(value)

    def handle_endtag(self, tag):
        if tag == "div":
            if self.depth == self.text_depth:
                self.text_depth = 0
            if self.depth == self.error_depth:
                self.error_depth = 0
            if self.post_id and self.depth == self.wrapper:
                self.posts[self.post_id] = ("".join(self.text).strip(), self.posted)
                self.post_id = None
            self.depth -= 1


def fetch(path, username):
    url = "https://t.me/" + path
    with urlopen(url, timeout=8) as response:
        doc = response.read(2_000_001)
        if response.geturl() != url or len(doc) > 2_000_000:
            raise ValueError("Página pública incompleta")
        stamp = parsedate_to_datetime(response.headers["Date"]).timestamp()
        if not -5 <= time.time() - stamp <= MAX_AGE or int(response.headers.get("Age", 0)) > MAX_AGE:
            raise ValueError("Página pública desatualizada")
    page = ChannelPage(username)
    page.feed(doc.decode("utf-8"))
    page.close()
    return page, stamp


RECEIPTS = {
    "goals": ("goal_receipt_checks", "goal_receipt_tails"),
    "incidents": ("penalty_receipt_checks", "penalty_receipt_tails"),
}
LIVE_AGE = 12


def setup(db):
    for checks, tails in RECEIPTS.values():
        db.execute(f"""CREATE TABLE IF NOT EXISTS {checks}(
            event INTEGER PRIMARY KEY, text TEXT, attempted_at INTEGER,
            next_check INTEGER NOT NULL DEFAULT 0, checks INTEGER NOT NULL DEFAULT 0)""")
        db.execute(f"""CREATE TABLE IF NOT EXISTS {tails}(
            event INTEGER PRIMARY KEY, attempted_at INTEGER NOT NULL, anchor INTEGER NOT NULL,
            last_msg INTEGER NOT NULL, first_seen INTEGER NOT NULL, second_seen INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS penalty_receipt_state(
        event INTEGER PRIMARY KEY, game TEXT NOT NULL, added INTEGER NOT NULL,
        h INTEGER NOT NULL, a INTEGER NOT NULL, deadline INTEGER NOT NULL, started INTEGER NOT NULL,
        blocked INTEGER NOT NULL DEFAULT 0, live_checked INTEGER NOT NULL DEFAULT 0,
        retry INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS penalty_receipt_match ON penalty_receipt_state(game,added)")


def remember(db, table, event, text):
    if table == "incidents":
        penalty = db.execute("SELECT kind FROM incidents WHERE id=?", (event,)).fetchone()
        if not penalty or penalty[0] != "penalty":
            return
        db.execute("""INSERT OR IGNORE INTO penalty_receipt_state(event,game,added,h,a,deadline,started)
            SELECT i.id,i.game,i.added,g.h,g.a,i.publish_until,t.attempted_at
            FROM incidents i JOIN games g ON g.id=i.game JOIN send_attempts t
            ON t.kind='incidents' AND t.event=i.id WHERE i.id=?""", (event,))
    checks, tails = RECEIPTS[table]
    db.execute(f"DELETE FROM {tails} WHERE event=? AND second_seen IS NULL", (event,))
    db.execute(f"""INSERT INTO {checks}(event,text,attempted_at)
        SELECT event,?,attempted_at FROM send_attempts WHERE kind=? AND event=?
        ON CONFLICT(event) DO UPDATE SET text=excluded.text, attempted_at=excluded.attempted_at""",
        (text, table, event))


def observe_site(db, game, added, source, data, checked):
    rows = db.execute("""SELECT p.*,i.side FROM penalty_receipt_state p JOIN incidents i ON i.id=p.event
        WHERE p.game=? AND p.added=? AND p.deadline>? AND p.started<=? AND NOT p.blocked
        AND i.msg IS NULL AND (i.uncertain OR p.retry)""", (game, added, checked, checked)).fetchall()
    for row in rows:
        score = (row["h"], row["a"])
        if not data.get("playing") or data.get("final") or tuple(data.get("score") or ()) != score:
            db.execute("UPDATE penalty_receipt_state SET blocked=1 WHERE event=?", (row["event"],))
            continue
        provider = "espn" if source in ("espn_lances", "espn_pagina") else source
        for event in data.get("events") or ():
            if event.get("side") != row["side"] or event.get("type") != "PENALTY_AWARDED":
                continue
            clock = re.fullmatch(r"(\d{1,3}):(\d{2})", str(event.get("time", "")))
            if not clock:
                continue
            db.execute("""UPDATE penalty_receipt_state SET live_checked=max(live_checked,?)
                WHERE event=? AND EXISTS (SELECT 1 FROM penalty_reports WHERE incident=?
                AND source=? AND minute=? AND (second=? OR second=-1))""",
                (checked, row["event"], row["event"], provider, int(clock[1]), int(clock[2])))


def penalty_open(db, incident, now):
    import lances
    if not db.execute("""SELECT 1 FROM penalty_receipt_state p JOIN selected_games s
        ON p.game=s.game AND p.added=s.added JOIN games g ON g.id=s.game
        WHERE p.event=? AND s.expires>? AND p.deadline>? AND NOT p.blocked
        AND p.live_checked BETWEEN ? AND ? AND p.h=g.h AND p.a=g.a
        AND NOT EXISTS (SELECT 1 FROM verified_results v WHERE v.game=p.game)
        AND NOT EXISTS (SELECT 1 FROM external_scores x WHERE x.game=p.game AND x.added=p.added
            AND x.checked>=? AND (x.h!=p.h OR x.a!=p.a))""",
        (incident["id"], now, now, now-LIVE_AGE, now, now-LIVE_AGE)).fetchone():
        return False
    return incident["publish_until"] > now and not lances.penalty_resolved(db, incident)


def penalty_retry_allowed(db, row, now=None):
    state = db.execute("SELECT retry FROM penalty_receipt_state WHERE event=?", (row["id"],)).fetchone()
    return not state or not state[0] or penalty_open(db, row, time.time() if now is None else now)


def pending_rows():
    parts = []
    for table, (checks, _) in RECEIPTS.items():
        view = "selected_goals" if table == "goals" else "incidents"
        limits = "NOT g.cancelled AND g.review_at IS NULL AND g.correction IS NULL" if table == "goals" else "g.kind='penalty'"
        parts.append(f"""SELECT a.kind,a.event,a.preceding_msg AS anchor,a.attempted_at,
            CASE WHEN r.attempted_at=a.attempted_at THEN r.text END AS text,
            coalesce(r.checks,0) AS checks, coalesce(r.next_check,0) AS next_check
            FROM send_attempts a JOIN {view} g ON g.id=a.event AND a.kind='{table}'
            LEFT JOIN {checks} r ON r.event=a.event WHERE g.msg IS NULL AND g.uncertain
            AND a.preceding_msg>0 AND {limits}""")
    return "SELECT * FROM (" + " UNION ALL ".join(parts) + ") WHERE 1"


PENDING = pending_rows()


def evidence(username, chat, row, known, read=fetch):
    anchor, attempted = row["anchor"], row["attempted_at"]
    if not known.get(anchor):
        return None
    window, observed = read(f"s/{username}?after={anchor-1}", username)
    posts = window.posts
    if (anchor not in posts or str(chat) != "-100" + str(window.peers.get(anchor))
            or posts[anchor][0] != known[anchor].strip()
            or not posts[anchor][1] or observed < attempted + GRACE):
        return None
    def exact_post(page):
        if not row["text"]:
            return None
        matches = [i for i, (text, posted) in page.posts.items()
                   if i > anchor and i not in known and text == row["text"]
                   and posted and attempted-2 <= posted <= attempted+GRACE
                   and str(chat) == "-100" + str(page.peers.get(i))]
        return matches[0] if len(matches) == 1 else None

    # A matching public post is positive evidence even if the latest view or
    # the embed for a later ID is still behind it.
    msg = exact_post(window)
    if msg is not None:
        return ("found", msg)
    last = anchor
    while last + 1 in posts:
        last += 1
        if not posts[last][1] or posts[last][1] < posts[last-1][1]:
            return None
        if last not in known or not known[last] or posts[last][0] != known[last].strip():
            return None
        if posts[last][1] >= attempted + GRACE:
            return ("absent", None)
    if last != max(posts):
        return None
    latest, seen = read(f"s/{username}", username)
    msg = exact_post(latest)
    if msg is not None:
        return ("found", msg)
    if (not latest.posts or max(latest.posts) != last or latest.posts[last] != posts[last]
            or str(chat) != "-100" + str(latest.peers.get(last))):
        return None
    probe, probed = read(f"{username}/{last+1}?embed=1", username)
    msg = exact_post(probe)
    if msg == last+1:
        return ("found", msg)
    times = (observed, seen, probed)
    if (last < max(known) or probe.posts
            or {e.strip() for e in probe.errors if e.strip()} != {"Post not found"}
            or min(times) < attempted + GRACE or max(times)-min(times) > MAX_AGE):
        return None
    return ("tail", (last, min(times), max(times)))


def repeated_tail(db, row, sample):
    tails = RECEIPTS[row["kind"]][1]
    last, earliest, latest = sample
    event, anchor, attempted = row["event"], row["anchor"], row["attempted_at"]
    # Only the same uninterrupted, unchanged channel tail can confirm absence.
    # Use the end of observation one and the beginning of observation two.
    previous = db.execute(f"""SELECT first_seen FROM {tails}
        WHERE event=? AND attempted_at=? AND anchor=? AND last_msg=?""",
        (event, attempted, anchor, last)).fetchone()
    if previous is None:
        db.execute(f"""INSERT OR REPLACE INTO {tails}
            (event,attempted_at,anchor,last_msg,first_seen) VALUES(?,?,?,?,?)""",
            (event, attempted, anchor, last, latest))
        return False
    if earliest - previous[0] < TAIL_INTERVAL:
        return False
    db.execute(f"UPDATE {tails} SET second_seen=? WHERE event=?", (earliest, event))
    return True


def reconcile_one(db, username, chat, read=fetch, now=None):
    clock_fixed = now is not None
    now = int(time.time()) if now is None else now
    destination = db.execute("SELECT value FROM meta WHERE key='destination'").fetchone()
    if not destination or str(chat) != destination[0]:
        return False
    row = db.execute(PENDING + """ AND attempted_at<=? AND next_check<=?
        ORDER BY next_check,attempted_at LIMIT 1""", (now-GRACE, now)).fetchone()
    if not row:
        return False
    table = row["kind"]
    checks, tails = RECEIPTS[table]
    with db:
        delay = min(300, 15 * 2 ** min(row["checks"], 5))
        db.execute(f"""INSERT INTO {checks}(event,next_check,checks) VALUES(?,?,1)
            ON CONFLICT(event) DO UPDATE SET next_check=excluded.next_check, checks=checks+1""",
            (row["event"], now+delay))
    known = dict(db.execute("""SELECT msg,sent FROM goals WHERE msg>=?
        UNION ALL SELECT msg,sent FROM incidents WHERE msg>=?""", (row["anchor"], row["anchor"])))
    try:
        decision = evidence(username, chat, row, known, read)
    except (OSError, HTTPException, EOFError, ValueError, TypeError, KeyError):
        with db:
            db.execute(f"""DELETE FROM {tails} WHERE event=? AND attempted_at=?
                AND anchor=?""", (row["event"], row["attempted_at"], row["anchor"]))
        raise
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(PENDING + " AND kind=? AND event=? AND anchor=? AND attempted_at=?",
                             (table, row["event"], row["anchor"], row["attempted_at"])).fetchone()
        if not current or current["text"] != row["text"]:
            return False
        if decision is None:
            db.execute(f"DELETE FROM {tails} WHERE event=?", (row["event"],))
            return False
        kind, msg = decision
        if kind == "tail":
            # A newer receipt can arrive between the public read and this transaction.
            last = msg[0]
            if db.execute("""SELECT 1 FROM goals WHERE msg>? UNION ALL
                    SELECT 1 FROM incidents WHERE msg>? LIMIT 1""", (last, last)).fetchone():
                db.execute(f"DELETE FROM {tails} WHERE event=?", (row["event"],))
                return False
            if not repeated_tail(db, row, msg):
                return False
            kind, msg = "absent", None
        else:
            db.execute(f"DELETE FROM {tails} WHERE event=?", (row["event"],))
        if msg is not None:
            taken = db.execute("""SELECT msg FROM goals WHERE msg=? UNION ALL
                                  SELECT msg FROM incidents WHERE msg=?""", (msg, msg)).fetchone()
            matches = db.execute(PENDING + " AND text=? AND abs(attempted_at-?)<=?",
                                 (row["text"], row["attempted_at"], GRACE)).fetchall()
            if taken or len(matches) != 1:
                return False
        elif table == "incidents":
            incident = db.execute("SELECT * FROM incidents WHERE id=?", (row["event"],)).fetchone()
            if not penalty_open(db, incident, now if clock_fixed else time.time()):
                # Absence has been proved. Retire the unposted award when its live
                # state cannot be verified; no later observation can reopen it.
                db.execute("UPDATE incidents SET publish_until=0 WHERE id=?", (row["event"],))
            else:
                db.execute("UPDATE penalty_receipt_state SET retry=1 WHERE event=?", (row["event"],))
        db.execute(f"UPDATE {table} SET uncertain=0,msg=?,sent=? WHERE id=?",
                   (msg, row["text"] if msg else None, row["event"]))
        db.execute("DELETE FROM send_attempts WHERE kind=? AND event=?", (table, row["event"]))
    LOG.info("Conferência pública de %s %s: %s, mensagem %s", table, row["event"], kind, msg)
    return True


def start(path, chat_id, username, notify=None):
    if not isinstance(username, str) or not CHANNEL.fullmatch(username):
        return None

    def worker():
        with sqlite3.connect(path, timeout=10) as db:
            db.row_factory = sqlite3.Row
            with db:
                setup(db)
            while True:
                try:
                    if reconcile_one(db, username, chat_id) and notify:
                        notify()
                except (OSError, HTTPException, EOFError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                    LOG.warning("Conferência do canal adiada (%s)", type(exc).__name__)
                time.sleep(3)

    thread = threading.Thread(target=worker, name="recibos-canal", daemon=True)
    thread.start()
    return thread
