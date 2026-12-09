"""Reconnect the existing GOAL match stream with the provider's two server auth modes."""
import json
import logging
import random
import time
from email.utils import parsedate_to_datetime
from urllib.parse import quote

URL = "wss://api.goal-api.com/ws"
DIRECT_PREFERENCE_SECONDS = 300
LOG = logging.getLogger("gols")
# Never log WebSocket frames, handshake URLs or headers containing credentials.
WIRE_LOG = logging.Logger("goal.websocket.transport", level=logging.CRITICAL)
WIRE_LOG.addHandler(logging.NullHandler())
WIRE_LOG.propagate = False


def status(exc):
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) or getattr(exc, "code", None)


def retry_after(exc):
    headers = getattr(getattr(exc, "response", None), "headers", {}) or {}
    raw = getattr(exc, "retry", None) or headers.get("Retry-After", 0)
    try:
        return max(0, int(raw))
    except (ValueError, TypeError):
        try:
            return max(0, parsedate_to_datetime(raw).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return 0


def pause(exc, backoff):
    code = status(exc)
    if code in (401, 403, 429):
        return max(300 if code != 429 else 60, retry_after(exc))
    return max(retry_after(exc), min(30, backoff) * random.uniform(0.85, 1.0))


class Rejected(Exception):
    def __init__(self, code, retry=0):
        self.code, self.retry = code, retry


def rejected(frame):
    data = frame.get("data") or {}
    if not isinstance(data, dict):
        data = {}
    error = frame.get("error")
    err = error if isinstance(error, dict) else {}
    code = str(err.get("code") or data.get("code") or frame.get("code") or "").upper()
    category = str(err.get("category") or data.get("category") or "").lower()
    retry = data.get("retryAfter") or err.get("retryAfter") or frame.get("retryAfter")
    if category == "rate_limit" or code in ("429", "RATE_LIMITED", "RATE_LIMIT_EXCEEDED", "QUOTA_EXCEEDED", "TOO_MANY_REQUESTS"):
        return Rejected(429, retry)
    if category == "authentication" or code in ("401", "AUTH_FAILED", "INVALID_API_KEY", "UNAUTHORIZED"):
        return Rejected(401, retry)
    if category == "authorization" or code in ("403", "FORBIDDEN", "PERMISSION_DENIED", "FEATURE_NOT_AVAILABLE"):
        return Rejected(403, retry)
    return Rejected(503, retry)


def credentials(get_token, api_key, direct_until):
    if time.monotonic() >= direct_until:
        try:
            token = get_token()
            if not isinstance(token, str) or not token:
                raise ValueError("Invalid connection token")
            return URL + "?wsToken=" + quote(token, safe=""), {}, {"type": "auth", "token": token}, 0
        except Exception as exc:
            code = status(exc)
            if retry_after(exc) or not (code == 0 or isinstance(code, int) and 500 <= code < 600
                                         or isinstance(exc, (TimeoutError, ConnectionError))):
                raise
            # Give the token endpoint time to recover if the socket also disconnects.
            direct_until = time.monotonic() + DIRECT_PREFERENCE_SECONDS
            LOG.info("Emissor de token indisponível. Usando autenticação de servidor da GOAL API.")
    return URL, {"Authorization": "Bearer " + api_key}, {"type": "auth", "apiKey": api_key}, direct_until


def authenticate(socket, payload):
    socket.send(json.dumps(payload))
    deadline = time.monotonic() + 15
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("GOAL socket auth")
        frame = json.loads(socket.recv(timeout=remaining))
        if frame.get("type") == "auth_success":
            limit = int(frame["data"]["maxSubscriptions"])
            if limit <= 0:
                raise Rejected(403)
            return limit
        if frame.get("type") in ("error", "auth_error"):
            raise rejected(frame)


def run(stream, api_key):
    # websockets.sync.client.connect (pinned version 16.0) does not follow redirects.
    from websockets.sync.client import connect
    backoff = 5
    direct_until = 0
    while True:
        with stream.lock:
            waiting = not stream.fixtures
        if waiting:
            time.sleep(1)
            continue
        online = None
        url = None
        opened = False
        try:
            url, headers, payload, direct_until = credentials(stream.get_token, api_key, direct_until)
            with connect(url, additional_headers=headers, logger=WIRE_LOG, open_timeout=15,
                         close_timeout=2, ping_interval=25, ping_timeout=20) as socket:
                opened = True
                limit = authenticate(socket, payload)
                online = time.monotonic()
                stream.inbox.put(("stream_status", (1, 0, limit)))
                LOG.info("Conexão ao vivo autenticada. Limite de %d partidas.", limit)
                stream.listen(socket, limit)
        except Exception as exc:
            stream.inbox.put(("stream_status", (0, 0, 0)))
            if online is not None and time.monotonic() - online > 60:
                backoff = 5
            code = status(exc)
            if url == URL or code in (401, 403):
                # If server-key auth failed too, give token auth the next turn.
                direct_until = 0
            elif url and not opened and code in (502, 503, 504) and not retry_after(exc):
                # A token can be minted while its WebSocket handshake is unavailable.
                direct_until = time.monotonic() + DIRECT_PREFERENCE_SECONDS
            wait = pause(exc, backoff)
            LOG.warning("Reconexão da GOAL API em %.0fs (%s, código %s).",
                        wait, type(exc).__name__, status(exc))
            time.sleep(wait)
            backoff = min(30, backoff * 2)
        else:
            stream.inbox.put(("stream_status", (0, 0, 0)))
            backoff = 5
