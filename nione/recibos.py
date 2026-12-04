"""Reconcile uncertain goal sends using fresh public evidence from the destination channel."""
import base64
import json
import logging
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import urlopen

LOG = logging.getLogger("gols.recibos")
READ_ERRORS = (OSError, HTTPException, EOFError, ValueError, TypeError, KeyError)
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
    db.execute("""CREATE TABLE IF NOT EXISTS goal_channel_coverage(
        event INTEGER PRIMARY KEY,game TEXT NOT NULL,h INTEGER NOT NULL,a INTEGER NOT NULL,side TEXT NOT NULL,
        chat TEXT NOT NULL,public_msg INTEGER NOT NULL,posted INTEGER NOT NULL,verified INTEGER NOT NULL,
        UNIQUE(chat,public_msg))""")
    db.execute("""CREATE TABLE IF NOT EXISTS goal_held_checks(
        event INTEGER PRIMARY KEY, added INTEGER NOT NULL, text TEXT NOT NULL)""")
    for checks, tails in RECEIPTS.values():
        db.execute(f"""CREATE TABLE IF NOT EXISTS {checks}(
            event INTEGER PRIMARY KEY, text TEXT, attempted_at INTEGER,
            next_check INTEGER NOT NULL DEFAULT 0, checks INTEGER NOT NULL DEFAULT 0)""")
        # Older releases deferred individual public checks for up to five minutes.
        # Preserve the recorded send and proof, only bound its next read on restart.
        db.execute(f"UPDATE {checks} SET next_check=unixepoch()+30 WHERE next_check>unixepoch()+30")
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
        ON CONFLICT(event) DO UPDATE SET text=excluded.text,
            checks=CASE WHEN attempted_at=excluded.attempted_at THEN checks ELSE 0 END,
            next_check=CASE WHEN attempted_at=excluded.attempted_at THEN next_check ELSE 0 END,
            attempted_at=excluded.attempted_at""",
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
        limits = ("""g.review_at IS NULL AND ((NOT g.cancelled AND g.correction IS NULL)
                  OR EXISTS(SELECT 1 FROM goal_channel_coverage c WHERE c.event=g.id))"""
                  if table == "goals" else "g.kind='penalty'")
        parts.append(f"""SELECT a.kind,a.event,a.preceding_msg AS anchor,a.attempted_at,
            CASE WHEN r.attempted_at=a.attempted_at THEN r.text END AS text,
            coalesce(r.checks,0) AS checks, coalesce(r.next_check,0) AS next_check
            FROM send_attempts a JOIN {view} g ON g.id=a.event AND a.kind='{table}'
            LEFT JOIN {checks} r ON r.event=a.event WHERE g.msg IS NULL AND g.uncertain
            AND a.preceding_msg>0 AND {limits}""")
    return "SELECT * FROM (" + " UNION ALL ".join(parts) + ") WHERE 1"


PENDING = pending_rows()


def exact_posts(page, chat, row, known):
    if not row["text"]:
        return {}
    return {i: posted for i, (text, posted) in page.posts.items()
            if i > row["anchor"] and i not in known and text == row["text"]
            and posted and row["attempted_at"]-2 <= posted <= row["attempted_at"]+GRACE
            and str(chat) == "-100" + str(page.peers.get(i))}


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
        matches = exact_posts(page, chat, row, known)
        return next(iter(matches)) if len(matches) == 1 else None

    # A matching public post is positive evidence even if the latest view or
    # the embed for a later ID is still behind it.
    msg = exact_post(window)
    if msg is not None:
        return ("found", msg, window.posts[msg][1])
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
        return ("found", msg, latest.posts[msg][1])
    if (not latest.posts or max(latest.posts) != last or latest.posts[last] != posts[last]
            or str(chat) != "-100" + str(latest.peers.get(last))):
        return None
    probe, probed = read(f"{username}/{last+1}?embed=1", username)
    msg = exact_post(probe)
    if msg == last+1:
        return ("found", msg, probe.posts[msg][1])
    times = (observed, seen, probed)
    if (last < max(known) or probe.posts
            or {e.strip() for e in probe.errors if e.strip()} != {"Post not found"}
            or min(times) < attempted + GRACE or max(times)-min(times) > MAX_AGE):
        return None
    return ("tail", (last, min(times), max(times)))


def retry_delay(exc, now):
    if not isinstance(exc, HTTPError):
        return 0
    headers = exc.headers or {}
    raw = headers.get("Retry-After")
    try:
        delay = int(raw)
    except (ValueError, TypeError):
        try:
            delay = int(parsedate_to_datetime(raw).timestamp() - now + 1)
        except (ValueError, TypeError, OverflowError):
            delay = 0
    return max(60 if exc.code == 429 and delay <= 0 else 0, delay)


SCORE_LINE = re.compile(r"(.{1,90}?)\s+(\d{1,2})\s*[x×:\-–]\s*(\d{1,2})\s+(.{1,90}?)", re.I)
GOAL_HEADING = re.compile(r"^(?:gol\s+(?:do|da|de)\s+|gol!\s+)([^!\n]{1,90}?)\s*!?$", re.I)
FLAG = re.compile(r"[\U0001f1e6-\U0001f1ff\U0001f3f4\U000e0000-\U000e007f\ufe0f⚽🚨]")
BRAZIL_CLUB_STATES = {"vitoria": "ba", "santos": "sp", "flamengo": "rj", "coritiba": "pr",
                     "gremio": "p", "bragantino": "sp"}


def club_key(name):
    import unicodedata
    name = unicodedata.normalize("NFKD", name.casefold())
    return " ".join("".join(c if c.isalnum() else " " for c in name if not unicodedata.combining(c)).split())


def public_goal(text):
    lines = [FLAG.sub("", line).strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    title = GOAL_HEADING.fullmatch(lines[0])
    scores = [match for line in lines[1:] if (match := SCORE_LINE.fullmatch(line))]
    if not title or len(scores) != 1:
        return None
    score = scores[0]
    return club_key(title[1]), club_key(score[1]), int(score[2]), int(score[3]), club_key(score[4])


def goal_identity(db, row, *, held=False):
    if row["kind"] != "goals" or not row["text"]:
        return None
    expected = public_goal(row["text"])
    if not expected:
        return None
    if not {"game","h","a","side","cancel_at"}.issubset({col[1] for col in db.execute("PRAGMA table_info(goals)")}):
        return None
    g = db.execute("""SELECT g.game,g.h,g.a,g.side,m.home,m.away,s.kickoff,s.fixture,
        coalesce((SELECT max(p.cancel_at) FROM goals p WHERE p.game=g.game AND p.id<g.id
                  AND p.h=g.h AND p.a=g.a AND p.cancelled),0) AS after_cancel
        FROM selected_goals g JOIN games m ON m.id=g.game JOIN selected_games s ON s.game=g.game
        WHERE g.id=? AND g.msg IS NULL AND g.uncertain=?""", (row["event"],int(not held))).fetchone()
    if not g or (g["h"],g["a"]) != expected[2:4] or g["side"] not in ("home","away"):
        return None
    try:
        fixture = json.loads(g["fixture"])
    except (TypeError, ValueError):
        return None
    sides = {}
    for side, authored in (("home",expected[1]),("away",expected[4])):
        team = fixture.get(side+"Team") or {}
        names = {authored, club_key(g[side]), club_key(fixture.get(side+"TeamName") or ""),
                 club_key(team.get("name") or "")} - {""}
        if fixture.get("countryName") == "Brazil":
            for club, region in BRAZIL_CLUB_STATES.items():
                if club in names or club+" "+region in names:
                    names.update({club,club+" "+region})
        sides[side] = names
    if expected[0] not in sides[g["side"]] or sides["home"] & sides["away"]:
        return None
    return dict(game=g["game"],h=g["h"],a=g["a"],side=g["side"],teams=sides,
                since=max(g["kickoff"],g["after_cancel"]+1),
                competition=competition(row["text"]) if held else None)


def coverage_in_pages(pages, chat, row):
    identity = row.get("goal_identity")
    if not identity:
        return None
    names = identity["teams"]
    matches = []
    for page, seen in pages.values():
        for mid, (text, posted) in page.posts.items():
            if not posted or not identity["since"] <= posted <= seen or str(chat) != "-100" + str(page.peers.get(mid)):
                continue
            if identity.get("competition") and competition(text) != identity["competition"]:
                continue
            score = public_goal(text)
            if (score and score[0] in names[identity["side"]] and score[1] in names["home"]
                    and score[2:4] == (identity["h"],identity["a"]) and score[4] in names["away"]):
                matches.append((mid,posted))
    if matches:
        mid, posted = min(matches)
        return "covered", mid, posted
    return None


def competition(text):
    names = [club_key(line.strip()[1:].removesuffix(" 📸 Reprodução").removesuffix(" |"))
             for line in text.splitlines() if line.strip().startswith("🏆")]
    if len(names) != 1:
        return None
    return {"primeira liga": "liga portugal", "la liga": "laliga"}.get(names[0], names[0])


# A hold is positive evidence of a real attempt deferred before network I/O.
# A previous failed POST (including a release by the receipt checker) is ineligible.
HELD = """SELECT q.event,q.text,'goals' AS kind FROM goal_held_checks q
    JOIN selected_goals g ON g.id=q.event
    JOIN selected_games s ON s.game=g.game AND s.added=q.added
    LEFT JOIN goal_delivery_times d ON d.goal_id=g.id
    WHERE g.msg IS NULL AND NOT g.uncertain AND NOT g.cancelled AND NOT g.stats_only
    AND g.review_at IS NULL AND g.correction IS NULL AND d.first_attempt IS NULL
    AND NOT EXISTS (SELECT 1 FROM send_attempts a WHERE a.kind='goals' AND a.event=g.id)
    AND NOT EXISTS (SELECT 1 FROM goal_channel_coverage c WHERE c.event=g.id)"""


def remember_held(db, row, text):
    if row["cancelled"] or row["correction"] is not None:
        return
    with db:
        db.execute("""INSERT INTO goal_held_checks(event,added,text)
            SELECT ?,s.added,? FROM selected_games s
            WHERE s.game=? AND NOT EXISTS (SELECT 1 FROM goal_delivery_times
                WHERE goal_id=? AND first_attempt IS NOT NULL)
            ON CONFLICT(event) DO UPDATE SET added=excluded.added,text=excluded.text
            WHERE added!=excluded.added OR text!=excluded.text""",
            (row["id"],text,row["game"],row["id"]))


def reconcile_held(db, username, chat, read=None):
    if not db.execute("SELECT 1 FROM goal_held_checks LIMIT 1").fetchone():
        return 0
    with db:
        db.execute("DELETE FROM goal_held_checks WHERE event NOT IN (SELECT event FROM (" + HELD + "))")
    rows = db.execute(HELD).fetchall()
    if not rows or not db.execute("SELECT 1 FROM meta WHERE key='goal_retry_health'").fetchone():
        return 0
    bindings = dict(db.execute("SELECT key,value FROM meta WHERE key IN ('public_channel','destination','public_reads_resume')"))
    if bindings.get("destination") != str(chat) or bindings.get("public_channel") != username:
        return 0
    if int(bindings.get("public_reads_resume",0)) > time.time():
        return 0
    # Positive, recent sightings only. A public read never gates resuming the sender.
    path = "s/" + username
    page, seen = (read or fetch)(path, username)
    pages = {path: (page, seen)}
    recorded = 0
    for row in rows:
        identity = goal_identity(db, row, held=True)
        if not identity or not identity.get("competition"):
            continue
        decision = coverage_in_pages(pages, chat, dict(row,goal_identity=identity))
        if not decision:
            continue
        _, mid, posted = decision
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(HELD + " AND q.event=?", (row["event"],)).fetchone()
            if not current or current["text"] != row["text"] or goal_identity(db,current,held=True) != identity:
                continue
            if db.execute("""SELECT 1 FROM goals WHERE msg=? UNION ALL
                SELECT 1 FROM incidents WHERE msg=? LIMIT 1""",(mid,mid)).fetchone():
                continue
            written = db.execute("""INSERT OR IGNORE INTO goal_channel_coverage
                (event,game,h,a,side,chat,public_msg,posted,verified) VALUES(?,?,?,?,?,?,?,?,?)""",
                (row["event"],identity["game"],identity["h"],identity["a"],identity["side"],
                 str(chat),mid,posted,int(seen))).rowcount
            if written:
                db.execute("DELETE FROM goal_held_checks WHERE event=?", (row["event"],))
                recorded += 1
                LOG.info("Gol retido %s já coberto no canal pela publicação %s.",row["event"],mid)
    return recorded


def watch_held(path, chat, username):
    with sqlite3.connect(path, timeout=10) as db:
        db.row_factory = sqlite3.Row
        while True:
            pause = 5
            try:
                reconcile_held(db,username,chat)
            except READ_ERRORS + (sqlite3.Error,) as exc:
                delay = retry_delay(exc,time.time())
                if delay:
                    pause = max(pause,delay)
                    with db:
                        db.execute("""INSERT INTO meta(key,value) VALUES('public_reads_resume',?)
                            ON CONFLICT(key) DO UPDATE SET value=excluded.value
                            WHERE CAST(value AS INTEGER)<CAST(excluded.value AS INTEGER)""",
                            (str(int(time.time()+delay)),))
                LOG.debug("Leitura de gols retidos adiada (%s)",type(exc).__name__)
            time.sleep(pause)


def coverage_until_latest(username, chat, row, pages, lookup):
    # A post by another publisher may be well after the failed attempt, or before
    # the most recent retry. Search the selected match's complete public interval.
    latest = f"s/{username}"
    if latest not in pages:
        return None
    page, seen = pages[latest]
    if not page.posts:
        return None
    end = max(page.posts)
    if any(mid>end for other,_ in pages.values() for mid in other.posts):
        return None
    cursor, newer = end, seen
    for _ in range(12):
        while cursor in page.posts:
            text, stamp = page.posts[cursor]
            if (not stamp or stamp>newer or str(chat)!="-100"+str(page.peers.get(cursor))):
                return None
            if stamp < row["goal_identity"]["since"] or cursor == 1:
                return "clear",
            newer = stamp
            cursor -= 1
        # An omitted widget in a listing can still have an independently
        # readable post. Never skip a missing public ID on a failed HTTP read.
        if any(mid < cursor for mid in page.posts):
            path = f"{username}/{cursor}?embed=1"
            embed, observed = lookup(path, username)
            if abs(seen-observed)>MAX_AGE or cursor not in embed.posts:
                return None
            pages[path] = embed, observed
            covered = coverage_in_pages({path:pages[path]},chat,row)
            if covered:
                return covered
            text, stamp = embed.posts[cursor]
            if not stamp or stamp>newer or str(chat)!="-100"+str(embed.peers.get(cursor)):
                return None
            if stamp < row["goal_identity"]["since"] or cursor == 1:
                return "clear",
            newer = stamp
            cursor -= 1
            continue
        path = f"s/{username}?before={cursor+1}"
        page, observed = lookup(path, username)
        if abs(seen-observed)>MAX_AGE or cursor not in page.posts:
            return None
        pages[path] = (page,observed)
        covered = coverage_in_pages({path:pages[path]},chat,row)
        if covered:
            return covered
    return None


def shared_goal_interval(username, chat, row, known, pages, lookup):
    """Reconcile goals when independent publishers also use this Telegram channel."""
    anchor, attempted = row["anchor"], row["attempted_at"]
    before, after = attempted - 2, attempted + GRACE
    expected_peer = str(chat)

    def verified(page, mid, seen):
        text, posted = page.posts.get(mid, ("", None))
        if (isinstance(text, str) and text.strip() and isinstance(posted, int) and 0 < posted <= seen
                and expected_peer == "-100" + str(page.peers.get(mid))
                and (mid not in known or text == (known[mid] or "").strip())):
            return text, posted
        return None

    views = {path: (page, seen) for path, (page, seen) in pages.items() if seen >= after}
    if not any(verified(page, anchor, seen) for page, seen in views.values()):
        return None

    def new_matching_caption():
        return any(mid > anchor and text == row["text"] and expected_peer == "-100" + str(page.peers.get(mid))
                   for page, _ in pages.values() for mid, (text, _) in page.posts.items())

    latest = f"s/{username}"
    # Distinct URLs are separate network reads. A centered listing can still be
    # behind the latest view; require the same immutable IDs, timestamps and texts.
    def witnesses(ids):
        containing = sum(all(mid in page.posts for mid in ids) for page, _ in views.values())
        centered = (f"s/{username}?before={ids[-1]+1}" if len(ids) > 2 else f"s/{username}/{ids[-1]}")
        if containing == 1 and centered not in pages:
            # The anchor listing is limited to one page. Re-read the actual
            # boundary, not the much older anchor, on busy shared channels.
            try:
                page, seen = lookup(centered, username)
            except READ_ERRORS as exc:
                if retry_delay(exc, time.time()):
                    raise
            else:
                pages[centered] = page, seen
                if seen >= after:
                    views[centered] = page, seen
        confirmed = []
        for page, seen in views.values():
            posts = tuple(verified(page, mid, seen) for mid in ids)
            if all(posts):
                confirmed.append((posts, seen))
        if len(confirmed) < 2:
            return None
        trusted, _ = confirmed[0]
        for page, _ in pages.values():
            if any(mid in page.posts and (page.posts[mid] != slot or
                   expected_peer != "-100" + str(page.peers.get(mid))) for mid, slot in zip(ids, trusted)):
                return None
        stamps = [seen for _, seen in confirmed]
        if max(stamps) - min(stamps) > MAX_AGE:
            return None
        return trusted, min(stamps), max(stamps)

    # Telegram's contiguous public post IDs leave no possible publication within
    # the original send window when their dates strictly enclose it.
    candidates = set()
    for page, seen in views.values():
        for mid in page.posts:
            if mid < anchor:
                continue
            left, right = verified(page, mid, seen), verified(page, mid + 1, seen)
            if left and right and left[1] < before and right[1] > after:
                candidates.add(mid)
    if len(candidates) == 1:
        left = candidates.pop()
        proof = witnesses((left, left + 1))
        if proof and not new_matching_caption() and not any(
                posted and before <= posted <= after
                for page, _ in pages.values() for _, posted in page.posts.values()):
            return ("absent", None)
        return None
    # The interval can include receipts belonging to other real events.
    # Require two agreeing views and a recorded receipt for every interior ID.
    for page, seen in tuple(views.values()):
        for left in sorted(page.posts):
            if left < anchor:
                continue
            slot = verified(page, left, seen)
            if not slot or slot[1] >= before:
                continue
            right = left + 1
            while right in known:
                slot = verified(page, right, seen)
                if not slot or not before <= slot[1] <= after:
                    break
                right += 1
            if right > left + 1 and right > max(page.posts) and right - left < 20:
                path = f"s/{username}?after={left-1}"
                if path not in views:
                    try:
                        forward, observed = lookup(path, username)
                    except READ_ERRORS as exc:
                        if retry_delay(exc, time.time()):
                            raise
                    else:
                        if observed >= after:
                            views[path] = pages[path] = (forward, observed)
                            page, seen = forward, observed
                            while right in known:
                                slot = verified(page, right, seen)
                                if not slot or not before <= slot[1] <= after:
                                    break
                                right += 1
            end = verified(page, right, seen)
            if right > left + 1 and end and end[1] > after:
                ids = tuple(range(left, right + 1))
                proof = witnesses(ids)
                if proof and not new_matching_caption():
                    return ("absent", None)
    if candidates or latest not in views:
        return None

    page, seen = views[latest]
    last = max(page.posts, default=0)
    if last <= anchor or last < max(known) or any(mid > last for p, _ in pages.values() for mid in p.posts):
        return None
    proof = witnesses((last,))
    if not proof or new_matching_caption() or any(mid > last for p, _ in pages.values() for mid in p.posts):
        return None
    (slot,), earliest, newest = proof
    if slot[1] >= before:
        # A post during the uncertainty window must never be mistaken for
        # evidence of absence, even if its text no longer matches the caption.
        return None
    probe, probed = lookup(f"{username}/{last + 1}?embed=1", username)
    if (probe.posts or {e.strip() for e in probe.errors if e.strip()} != {"Post not found"}
            or probed < after or max(newest, probed) - min(earliest, probed) > MAX_AGE):
        return None
    return "tail", (last, min(earliest, probed), max(newest, probed))


def public_evidence(username, chat, row, known, read=fetch):
    if not known.get(row["anchor"]):
        return None
    anchor = row["anchor"]
    window = f"s/{username}?after={anchor-1}"
    latest = f"s/{username}"
    centered = f"s/{username}/{anchor}"
    embed = f"{username}/{anchor+1}?embed=1"
    pages, errors = {}, {}
    # An unavailable history view must not hide an exact post available in a
    # different public view of the same numeric Telegram channel.
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = {path: pool.submit(read, path, username)
                   for path in (window, latest, centered, embed)}
        for path, future in pending.items():
            try:
                pages[path] = future.result()
            except READ_ERRORS as exc:
                errors[path] = exc
    pauses = [exc for exc in errors.values() if retry_delay(exc, time.time())]
    if pauses:
        raise max(pauses, key=lambda exc: retry_delay(exc, time.time()))
    row = dict(row)
    matches = {}
    for page, _ in pages.values():
        matches.update(exact_posts(page, chat, row, known))
    if matches:
        if len(matches) == 1:
            msg, posted = next(iter(matches.items()))
            return "found", msg, posted
        return None

    def lookup(path, channel):
        if path in pages:
            return pages[path]
        if path in errors:
            raise errors[path]
        return read(path, channel)

    covered = coverage_in_pages(pages, chat, row)
    if covered:
        return covered

    def checked(decision):
        if not row.get("goal_identity") or not decision or decision[0] not in {"absent","tail"}:
            return decision
        covered = coverage_in_pages(pages,chat,row)
        if covered:
            return covered
        verification = coverage_until_latest(username,chat,row,pages,lookup)
        return decision if verification == ("clear",) else verification

    if row.get("kind") == "goals" and row["text"]:
        # An identical caption outside the usual acknowledgement window may be
        # an exceptionally delayed send. Never turn that ambiguity into a retry.
        if any(mid > anchor and text == row["text"] and str(chat) == "-100" + str(page.peers.get(mid))
               for page, _ in pages.values() for mid, (text, _) in page.posts.items()):
            return None
        shared = shared_goal_interval(username, chat, row, known, pages, lookup)
        if shared:
            return checked(shared)

    # The anchored history and independently requested latest view can certify
    # the channel tail. A centered history is also anchored; never substitute
    # a single page for both views. The probe for the next ID stays mandatory.
    primary = next((path for path in (window, centered, latest) if path in pages
                    and anchor in pages[path][0].posts and pages[path][0].posts[anchor][0] == known[anchor].strip()
                    and str(chat) == "-100" + str(pages[path][0].peers.get(anchor))), window)

    def view(path, channel):
        if path == window:
            return lookup(primary, channel)
        if path == latest and primary == latest:
            raise errors.get(window) or ValueError("Histórico independente indisponível")
        return lookup(path, channel)
    decision = evidence(username, chat, row, known, view)
    if decision and decision[0] == "tail":
        last = decision[1][0]
        if any(mid > last for page, _ in pages.values() for mid in page.posts):
            return None
    return checked(decision)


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


def companion_receipts(chat, anchor):
    """Read acknowledged posts from the independent event bot on the same channel."""
    from contextlib import closing
    try:
        with closing(sqlite3.connect("file:/recibos-lances/lances.sqlite3?mode=ro",
                                     uri=True, timeout=1)) as other:
            dest = other.execute("SELECT value FROM meta WHERE key='destination'").fetchone()
            if not dest or str(json.loads(dest[0])[1]) != str(chat):
                return {}
            return dict(other.execute("""SELECT message_id,attempted_text FROM events
                WHERE message_id>=? AND state='sent' AND attempted_text IS NOT NULL""", (anchor,)))
    except (sqlite3.Error, ValueError, TypeError, IndexError):
        return {}


def reconcile_one(db, username, chat, read=None, now=None, *, include_incidents=True, retry_health=None):
    clock_fixed = now is not None
    now = int(time.time()) if now is None else now
    destination = db.execute("SELECT value FROM meta WHERE key='destination'").fetchone()
    if not destination or str(chat) != destination[0]:
        return False
    cooldown = db.execute("SELECT value FROM meta WHERE key='public_reads_resume'").fetchone()
    if cooldown and int(cooldown[0]) > now:
        return False
    eligible = PENDING if include_incidents else PENDING + " AND kind='goals'"
    row = db.execute(eligible + """ AND attempted_at<=? AND next_check<=?
        ORDER BY next_check,attempted_at LIMIT 1""", (now-GRACE, now)).fetchone()
    if not row:
        return False
    row = dict(row, goal_identity=goal_identity(db,row))
    table = row["kind"]
    checks, tails = RECEIPTS[table]
    with db:
        delay = 30 if row["checks"] else 15
        db.execute(f"""INSERT INTO {checks}(event,next_check,checks) VALUES(?,?,1)
            ON CONFLICT(event) DO UPDATE SET next_check=excluded.next_check, checks=checks+1""",
            (row["event"], now+delay))
    known = dict(db.execute("""SELECT msg,sent FROM goals WHERE msg>=?
        UNION ALL SELECT msg,sent FROM incidents WHERE msg>=?""", (row["anchor"], row["anchor"])))
    if table == "goals":
        for mid, caption in companion_receipts(chat, row["anchor"]).items():
            known.setdefault(mid, caption)
    try:
        decision = (public_evidence(username, chat, row, known) if read is None
                    else evidence(username, chat, row, known, read))
    except READ_ERRORS as exc:
        pause = retry_delay(exc, now)
        with db:
            if pause:
                db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('public_reads_resume',?)",
                           (str(now + pause),))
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
        kind, msg = decision[:2]
        if kind == "covered":
            identity = row["goal_identity"]
            if not identity or goal_identity(db, current) != identity:
                return False
            # Keep public evidence separate. This sender neither owns the
            # other publisher's message nor has a Telegram acknowledgement.
            wrote = db.execute("""INSERT OR IGNORE INTO goal_channel_coverage
                (event,game,h,a,side,chat,public_msg,posted,verified) VALUES(?,?,?,?,?,?,?,?,?)""",
                (row["event"],identity["game"],identity["h"],identity["a"],identity["side"],
                 str(chat),msg,decision[2],now)).rowcount
            if not wrote:
                return False
            db.execute("UPDATE goals SET uncertain=0 WHERE id=? AND msg IS NULL", (row["event"],))
            db.execute("DELETE FROM send_attempts WHERE kind='goals' AND event=?", (row["event"],))
            db.execute("DELETE FROM goal_receipt_tails WHERE event=?", (row["event"],))
            LOG.info("Gol %s já coberto no canal pela publicação %s.",row["event"],msg)
            return True
        if kind == "tail":
            # A newer receipt can arrive between the public read and this transaction.
            last = msg[0]
            if db.execute("""SELECT 1 FROM goals WHERE msg>? UNION ALL
                    SELECT 1 FROM incidents WHERE msg>? LIMIT 1""", (last, last)).fetchone():
                db.execute(f"DELETE FROM {tails} WHERE event=?", (row["event"],))
                return False
            if not repeated_tail(db, row, msg):
                db.execute(f"""UPDATE {checks} SET next_check=min(next_check,
                    (SELECT first_seen+? FROM {tails} WHERE event=?)) WHERE event=?""",
                    (TAIL_INTERVAL, row["event"], row["event"]))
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
        if kind == "absent" and table == "goals" and retry_health is not None:
            if not retry_health.permit(db, row, now):
                return False
        db.execute(f"UPDATE {table} SET uncertain=0,msg=?,sent=? WHERE id=?",
                   (msg, row["text"] if msg else None, row["event"]))
        if msg is not None and table == "goals" and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='goal_delivery_times'").fetchone():
            db.execute("UPDATE goal_delivery_times SET telegram_date=? WHERE goal_id=?",
                       (decision[2], row["event"]))
        db.execute("DELETE FROM send_attempts WHERE kind=? AND event=?", (table, row["event"]))
    LOG.info("Conferência pública de %s %s: %s, mensagem %s", table, row["event"], kind, msg)
    return True


def start(path, chat_id, username, notify=None, *, include_incidents=True, retry_health=None):
    if not isinstance(username, str) or not CHANNEL.fullmatch(username):
        return None

    def health_worker():
        # Public channel reads can stall independently of Telegram's Bot API.
        with sqlite3.connect(path, timeout=10) as db:
            db.row_factory = sqlite3.Row
            while True:
                try:
                    if retry_health.check(db) and notify:
                        notify()
                except (OSError, HTTPException, EOFError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                    LOG.warning("Sondagem da Bot API adiada (%s, HTTP %s)", type(exc).__name__, getattr(exc, "code", None))
                time.sleep(1)

    def worker():
        with sqlite3.connect(path, timeout=10) as db:
            db.row_factory = sqlite3.Row
            with db:
                setup(db)
            if retry_health is not None:
                threading.Thread(target=health_worker,name="saude-bot-telegram",daemon=True).start()
            while True:
                try:
                    if reconcile_one(db, username, chat_id, include_incidents=include_incidents,
                                     retry_health=retry_health) and notify:
                        notify()
                except (OSError, HTTPException, EOFError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                    LOG.warning("Conferência do canal adiada (%s, HTTP %s)", type(exc).__name__, getattr(exc, "code", None))
                time.sleep(3)

    threading.Thread(target=watch_held,args=(path,chat_id,username),
                     name="cobertura-gols-retidos",daemon=True).start()
    thread = threading.Thread(target=worker, name="recibos-canal", daemon=True)
    thread.start()
    return thread
