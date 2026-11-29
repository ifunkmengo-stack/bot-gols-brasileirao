"""Clock and feed handling for the ESPN site and its independent play-by-play."""
import json
import re
from urllib.error import HTTPError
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
        data = json.loads(page)
        for event in data.get("commentary") or ():
            use_added_time(event.get("play") or {})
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
        try:
            return fetch(url, timeout=timeout)
        except HTTPError as exc:
            parts = urlsplit(url)
            if (exc.code not in (502, 503, 504) or (exc.headers or {}).get("Retry-After")
                    or parts.hostname != "site.api.espn.com" or not parts.path.endswith("/summary")
                    or not re.fullmatch(r"event=\d+", parts.query)):
                raise
        return fetch(url + "&lang=en&region=us", timeout=timeout)
    return read
