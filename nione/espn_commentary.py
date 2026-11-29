"""Read short, untimestamped ESPN penalty reports next to a timestamped play."""
import re
import time
from datetime import datetime

# The ESPN text feed gives whole elapsed seconds and the minute shown on screen.
PERIODS = {1: (0, 45), 2: (45, 90), 3: (90, 105), 4: (105, 120)}
LABEL = re.compile(r"(\d+)'?(?:\s*\+\s*(\d+)'?)?")
BOUNDARY = re.compile(r"\b(?:half|period|match|game|extra time) (?:begins|ends)\b|\bhalf[ -]?time\b", re.I)
REVIEW = re.compile(r"\b(?:checking|check|possible|potential|review|appeal|claims?)\b", re.I)
OUTCOME = re.compile(
    r"^goal!|\b(?:no penalty|not a penalty|not awarded|"
    r"penalty(?: kick)?[^.!?]{0,60}\b(?:scored|saved|missed|converted|cancelled|canceled|"
    r"rescinded|overturned|reversed|denied)|(?:converts|scores|saves|misses) (?:the |a )?penalty)\b",
    re.I)


def label_minute(label, period):
    match = LABEL.fullmatch(str(label or "").replace("’", "'").strip())
    if not match:
        return None
    first, last = PERIODS[period]
    base = int(match[1])
    if match[2] is not None:
        return base + int(match[2]) if base == last else None
    return base if first < base <= last else None


def seconds(clock, period):
    value = clock.get("value")
    minute = label_minute(clock.get("displayValue"), period)
    if (type(value) not in (float, int) or minute is None or
            not (minute-1)*60 <= value <= minute*60 or int(value) != value):
        return None
    return int(value)


def anchor_for(play, period, now):
    if (play.get("period") or {}).get("number") != period or play.get("shootout"):
        return None
    at = play.get("wallclock")
    sec = seconds(play.get("clock") or {}, period)
    if sec is None or not isinstance(at, str):
        return None
    try:
        dt = datetime.fromisoformat(at.replace("Z", "+00:00"))
        if dt.tzinfo is None or not 0 <= now-dt.timestamp() <= 75:
            return None
    except (ValueError, OverflowError):
        return None
    return sec, at


def add_commentary_events(data, ref, detail, penalty_reader, *, now=None):
    """Augment an already identity-checked ESPN summary. No inferred publish time."""
    if not detail["playing"]:
        return detail
    status = data["header"]["competitions"][0]["status"]
    period = status.get("period")
    if period not in PERIODS:
        return detail
    live_minute = label_minute(status.get("displayClock"), period)
    now = time.time() if now is None else now
    aliases = {side: ref[side] for side in ("home", "away")}
    events = list(detail["events"])
    seen = {(e["type"], e["side"], e["time"]) for e in events}
    anchor = previous_sequence = last_untimed_clock = None
    ordered = True
    latest_unstructured_outcome = -1
    unplaced_outcome = False
    inferred = []
    for row in data.get("commentary") or ():
        sequence = row.get("sequence")
        if type(sequence) is not int or (previous_sequence is not None and sequence <= previous_sequence):
            ordered = False
        if previous_sequence is None or sequence != previous_sequence + 1:
            anchor = None
        previous_sequence = sequence if type(sequence) is int else None
        text = row.get("text") or ""
        if BOUNDARY.search(text):
            anchor = None
            continue
        play = row.get("play")
        if play:
            last_untimed_clock = None
            anchor = anchor_for(play, period, now)
            continue
        clock = row.get("time") or {}
        sec = seconds(clock, period)
        if OUTCOME.search(text):
            # A scored, saved, missed or cancelled kick may have no structured play.
            # It settles earlier awards even if its exact publication time is unknown.
            if sec is not None:
                latest_unstructured_outcome = max(latest_unstructured_outcome, sec)
            elif label_minute(clock.get("displayValue"), period) is not None or not clock.get("displayValue"):
                unplaced_outcome = True
            anchor = None
            continue
        decision = penalty_reader(text, aliases) if anchor and not REVIEW.search(text) else None
        if (not decision or decision[0] != "PENALTY_AWARDED" or sec is None or
                live_minute is None or not 0 <= live_minute-label_minute(clock.get("displayValue"), period) <= 1 or
                not 0 <= sec-anchor[0] <= 15 or
                last_untimed_clock not in (None, sec)):
            anchor = None
            continue
        last_untimed_clock = sec
        minute, second = divmod(sec, 60)
        timing = f"{minute}:{second:02d}"
        key = decision[0], decision[1], timing
        if key not in seen:
            inferred.append(dict(type=decision[0], side=decision[1], time=timing, createdAt=anchor[1]))
            seen.add(key)
    if ordered:
        events.extend(inferred)
    if latest_unstructured_outcome >= 0 or unplaced_outcome:
        remaining = []
        for event in events:
            if event["type"] == "PENALTY_AWARDED":
                minute, second = map(int, event["time"].split(":"))
                if not ordered or unplaced_outcome or minute*60+second <= latest_unstructured_outcome:
                    continue
            remaining.append(event)
        events = remaining
    detail["events"] = events
    return detail
