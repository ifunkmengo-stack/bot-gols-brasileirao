"""Clock and feed handling for the ESPN site and its independent play-by-play."""
import json
import re
from urllib.error import HTTPError, URLError

import espn_page
from urllib.parse import urlsplit


def use_added_time(play):
    clock = play.get("clock") or {}
    value = clock.get("value")
    display = str(clock.get("displayValue") or "").replace("’", "'")
    extra = re.fullmatch(r"(45|90|105|120)'?\s*\+\s*(\d{1,2})'?", display)
    if extra and isinstance(value, (float, int)) and value == int(extra[1]) * 60:
        clock["value"] = (int(extra[1]) + int(extra[2])) * 60


def read_summary(reader):
    def adjusted(page, ref):
        if page.lstrip().startswith("<"):
            return espn_page.parse(page, ref)
        data = json.loads(page)
        for event in data.get("commentary") or ():
            play = event.get("play") or {}
            if (play.get("type") or {}).get("text") == "Penalty - Scored":
                play["scoringPlay"] = True
            use_added_time(play)
        for play in data.get("keyEvents") or ():
            use_added_time(play)
        return reader(json.dumps(data), ref)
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
        try:
            return fetch("https://www.espn.com/soccer/commentary/_/gameId/" + fixture[1], timeout=timeout)
        except HTTPError as exc:
            if exc.code not in (404, 410, 500, 502, 503, 504) or (exc.headers or {}).get("Retry-After"):
                raise
        except (TimeoutError, URLError):
            pass
        # An unavailable mirror does not invalidate the match's verified ESPN ID.
        raise HTTPError(url, 503, "Narração temporariamente indisponível", {}, None)
    return read
