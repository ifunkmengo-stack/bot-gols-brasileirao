"""Read explicit awards from the public ESPN commentary page during feed outages."""
import json
import re
import time
from datetime import datetime, timezone
from html import unescape

PERIODS = {1: ("first", 0), 2: ("second", 45)}
STATE = re.compile(r"""window\[['"]__espnfitt__['"]\]\s*=\s*""")


def minute(label):
    match = re.fullmatch(r"(\d{1,3})'?(?:\s*\+\s*(\d+)'?)?", str(label or "").strip())
    return int(match[1]) + int(match[2] or 0) if match else None


def parse(page, ref, now=None):
    import fontes
    match = STATE.search(page)
    if not match:
        raise ValueError("Página sem narração ESPN")
    content = json.JSONDecoder().raw_decode(page, match.end())[0]
    package = content["page"]["content"]["gamepackage"]
    strip = package["gmStrp"]
    teams = {"home" if team["isHome"] else "away": team for team in strip["tms"]}
    aliases = {s: ref[s] for s in ("home", "away")}
    if (str(strip["gid"]) != ref["id"] or abs(fontes.stamp(strip["dt"]) - ref["kick"]) > 900
            or any(fontes.club_side(teams[s]["displayName"], aliases) != s for s in aliases)):
        raise ValueError("Identidade da partida diverge")
    score = tuple(int(teams[s]["score"]) for s in ("home", "away"))
    status = strip["status"]
    clock = minute(status.get("det"))
    period = status.get("prd")
    result = dict(score=score, minute=str(clock), playing=False, final=False, events=[])
    if (status.get("state") != "in" or period not in PERIODS or clock is None
            or status.get("desc") not in ("First Half", "Second Half")):
        return result
    period_name, offset = PERIODS[period]
    anchor = (package.get("wllClck") or {}).get(period_name)
    if not anchor or clock <= offset:
        return result
    now = time.time() if now is None else now
    start = fontes.stamp(anchor)
    # ESPN labels the first minute as 1'. Anchor to the beginning of the minute,
    # never to download time, so a cached page cannot restart an award's lifetime.
    def earliest(m):
        return start + 60 * (m - offset - 1)
    if not -5 <= now - earliest(clock) <= 75:
        return result
    result["playing"] = True
    blocked = set()
    plays = package["mtchCmmntry"]["plays"]
    for play in plays:  # ESPN commentary is ordered newest first.
        when = minute(play.get("timeLabel"))
        if when is None or when <= offset or when > clock or clock - when > 2:
            continue
        kind = str((play.get("type") or {}).get("txt", "")).lower()
        side = play.get("homeAway")
        at = earliest(when)
        created = datetime.fromtimestamp(at, timezone.utc).isoformat()
        text = unescape(play.get("text") or "")
        kick_result = re.match(r"^Penalty (?:missed|saved)!", text, re.I)
        if play.get("scoringPlay") or kick_result or kind in ("penalty - scored", "penalty - saved", "penalty - missed"):
            outcome = "SCORE_CONFIRMED" if play.get("scoringPlay") or kind == "penalty - scored" else "PENALTY_MISSED"
            if side in aliases:
                result["events"].append(fontes.event(outcome, side, (when-1)*60, created))
            blocked.update(aliases)  # An older award on this page may already be resolved.
            continue
        for line in re.split(r"<br\s*/?>", text, flags=re.I):
            decision = fontes.espn_penalty(line.strip(), aliases)
            if not decision:
                continue
            action, beneficiary = decision
            if action == "NO_PENALTY":
                blocked.add(beneficiary)
            elif (beneficiary in blocked or clock-when > 1 or not -5 <= now-at <= 90
                  or (str(play.get("hmScr")), str(play.get("awScr"))) != tuple(map(str, score))
                  or (play.get("period") or {}).get("number") != period):
                continue
            result["events"].append(fontes.event(action, beneficiary, (when-1)*60, created))
    result["events"] = fontes.portais.unique_awards(result["events"])
    return result
