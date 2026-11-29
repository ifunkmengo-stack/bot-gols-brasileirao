"""Clock and feed handling for the ESPN site and its independent play-by-play."""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from espn_commentary import add_commentary_events


def use_added_time(play):
    clock = play.get("clock") or {}
    value = clock.get("value")
    display = str(clock.get("displayValue") or "").replace("’", "'")
    extra = re.fullmatch(r"(45|90|105|120)'?\s*\+\s*(\d{1,2})'?", display)
    if extra and isinstance(value, (float, int)) and value == int(extra[1]) * 60:
        clock["value"] = (int(extra[1]) + int(extra[2])) * 60


def commentary_url(fixture_id):
    if not isinstance(fixture_id, str) or not re.fullmatch(r"[0-9]+", fixture_id):
        raise ValueError("Partida ESPN inválida para a narração")
    return "https://www.espn.com/soccer/commentary/_/gameId/" + fixture_id


def read_summary(reader):
    def adjusted(page, ref):
        import fontes
        data = json.loads(page)
        for event in data.get("commentary") or ():
            play = event.get("play") or {}
            if (play.get("type") or {}).get("text") == "Penalty - Scored":
                play["scoringPlay"] = True
            use_added_time(play)
        for play in data.get("keyEvents") or ():
            use_added_time(play)
        detail = reader(json.dumps(data), ref)
        detail["penalty_clock_basis"] = "display"
        return add_commentary_events(data, ref, detail, fontes.espn_penalty)
    return adjusted


def read_plays(reader):
    def adjusted(url, number):
        plays, last = reader(url, number)
        for play in plays:
            use_added_time(play)
        return plays, last
    return adjusted


def fetch_summary(fetch):
    def read(url, *, timeout=6):
        parts = urlsplit(url)
        fixture = re.fullmatch(r"event=(\d+)", parts.query)
        if parts.hostname != "site.api.espn.com" or not parts.path.endswith("/summary") or not fixture:
            return fetch(url, timeout=timeout)
        for link in (url, url + "&lang=en&region=us"):
            try:
                return fetch(link, timeout=timeout)
            except HTTPError as exc:
                if exc.code not in (502, 503, 504) or (exc.headers or {}).get("Retry-After"):
                    raise
            except (TimeoutError, URLError):
                pass
        # Keep the verified fixture on a transient JSON outage; HTML runs separately.
        raise HTTPError(url, 503, "Resumo temporariamente indisponível", {}, None)
    return read
