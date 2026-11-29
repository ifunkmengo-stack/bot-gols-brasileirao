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
from urllib.request import urlopen

LOG = logging.getLogger("gols.recibos")
GRACE = 45
MAX_AGE = 45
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


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS goal_receipt_checks(
        event INTEGER PRIMARY KEY, text TEXT, attempted_at INTEGER,
        next_check INTEGER NOT NULL DEFAULT 0, checks INTEGER NOT NULL DEFAULT 0)""")


def remember(db, table, goal_id, text):
    if table == "goals":
        db.execute("""INSERT INTO goal_receipt_checks(event, text, attempted_at)
            SELECT event,?,attempted_at FROM send_attempts WHERE kind='goals' AND event=?
            ON CONFLICT(event) DO UPDATE SET text=excluded.text, attempted_at=excluded.attempted_at""",
                   (text, goal_id))


PENDING = """SELECT a.event,a.preceding_msg AS anchor,a.attempted_at,
    CASE WHEN r.attempted_at=a.attempted_at THEN r.text END AS text,
    coalesce(r.checks,0) AS checks FROM send_attempts a
    JOIN selected_goals g ON g.id=a.event AND a.kind='goals'
    LEFT JOIN goal_receipt_checks r ON r.event=a.event
    WHERE g.msg IS NULL AND g.uncertain AND NOT g.cancelled AND g.review_at IS NULL
    AND g.correction IS NULL AND a.preceding_msg>0"""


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
    # A later post proves a bounded interval. If there is none, verify the tail
    # through the channel's latest view and Telegram's own missing-post widget.
    last = anchor
    while last + 1 in posts:
        last += 1
        if posts[last][1] and posts[last][1] >= attempted + GRACE:
            break
    if not posts[last][1] or posts[last][1] < attempted + GRACE:
        if last != max(posts):
            return None
        latest, seen = read(f"s/{username}", username)
        if (not latest.posts or max(latest.posts) != last or latest.posts[last] != posts[last]
                or str(chat) != "-100" + str(latest.peers.get(last))):
            return None
        missing, probed = read(f"{username}/{last+1}?embed=1", username)
        if (missing.posts or {e.strip() for e in missing.errors if e.strip()} != {"Post not found"}
                or min(observed, seen, probed) < attempted + GRACE
                or max(observed, seen, probed) - min(observed, seen, probed) > MAX_AGE):
            return None
    if any(not posts[i][1] or posts[i][1] < posts[i-1][1] for i in range(anchor+1, last+1)):
        return None
    unknown = [i for i in range(anchor+1, last+1) if i not in known]
    if not unknown:
        return ("absent", None)
    # Exact reserved text and the original send time also cover posts the
    # channel received before the sender lost its HTTP reply.
    if len(unknown) == 1 and row["text"]:
        msg = unknown[0]
        text, date = posts[msg]
        if text == row["text"] and attempted-2 <= date <= attempted+GRACE:
            return ("found", msg)
    return None


def reconcile_one(db, username, chat, read=fetch, now=None):
    now = int(time.time()) if now is None else now
    destination = db.execute("SELECT value FROM meta WHERE key='destination'").fetchone()
    if not destination or str(chat) != destination[0]:
        return False
    row = db.execute(PENDING + """ AND a.attempted_at<=? AND coalesce(r.next_check,0)<=?
        ORDER BY coalesce(r.next_check,0),a.attempted_at LIMIT 1""", (now-GRACE, now)).fetchone()
    if not row:
        return False
    # The timer survives process restarts and repeated ambiguous resends of the same goal.
    with db:
        delay = min(300, 15 * 2 ** min(row["checks"], 5))
        db.execute("""INSERT INTO goal_receipt_checks(event,next_check,checks) VALUES(?,?,1)
            ON CONFLICT(event) DO UPDATE SET next_check=excluded.next_check, checks=checks+1""",
                   (row["event"], now+delay))
    known = dict(db.execute("""SELECT msg,sent FROM goals WHERE msg>=?
        UNION ALL SELECT msg,sent FROM incidents WHERE msg>=?""", (row["anchor"], row["anchor"])))
    decision = evidence(username, chat, row, known, read)
    if decision is None:
        return False
    kind, msg = decision
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(PENDING + " AND a.event=? AND a.preceding_msg=? AND a.attempted_at=?",
                             (row["event"], row["anchor"], row["attempted_at"])).fetchone()
        if not current or current["text"] != row["text"]:
            return False
        if msg is not None:
            taken = db.execute("""SELECT msg FROM goals WHERE msg=? UNION ALL
                                  SELECT msg FROM incidents WHERE msg=?""", (msg, msg)).fetchone()
            matches = db.execute(PENDING + " AND r.text=? AND abs(a.attempted_at-?)<=?",
                                 (row["text"], row["attempted_at"], GRACE)).fetchall()
            if taken or len(matches) != 1:
                return False
        db.execute("UPDATE goals SET uncertain=0,msg=?,sent=? WHERE id=?",
                   (msg, row["text"] if msg else None, row["event"]))
        db.execute("DELETE FROM send_attempts WHERE kind='goals' AND event=?", (row["event"],))
    LOG.info("Conferência pública do gol %s: %s, mensagem %s", row["event"], kind, msg)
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
                except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                    LOG.warning("Conferência do canal adiada (%s)", type(exc).__name__)
                time.sleep(3)

    thread = threading.Thread(target=worker, name="recibos-canal", daemon=True)
    thread.start()
    return thread
