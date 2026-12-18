"""Framework-neutral, in-memory origin logic for dashboard presence."""
from collections import OrderedDict
from hashlib import sha256
from hmac import compare_digest
import re
from threading import Lock
from time import monotonic

BODY_CAP = 64
TTL_SECONDS = 135
MAX_SESSIONS = 4096
_SECRET = re.compile(r'[A-Za-z0-9_-]{32,256}')
# Accept only this JSON shape, optional JSON whitespace, and literal hex. No
# generic decoder, escaped keys, duplicate fields, permissive syntax, or other data.
_WS = rb'[ \t\r\n]*'
_BODY = re.compile(_WS + rb'\{' + _WS + rb'"session_id"' + _WS + b':' + _WS
                   + rb'"([0-9a-f]{32})"' + _WS + rb'\}' + _WS)


def _digest(secret):
    if type(secret) is str and _SECRET.fullmatch(secret):
        return sha256(secret.encode('ascii')).digest()
    return None


def _matches(expected, supplied_secret):
    digest = _digest(supplied_secret)
    return digest is not None and compare_digest(expected, digest)


class PresenceReceiver:
    def __init__(self, write_secret, count_secret, *, clock=monotonic, capacity=MAX_SESSIONS):
        self._write_secret = _digest(write_secret)
        self._count_secret = _digest(count_secret)
        if (self._write_secret is None or self._count_secret is None
                or compare_digest(self._write_secret, self._count_secret)):
            raise ValueError('Presence requires distinct, valid credentials.')
        if type(capacity) is not int or not 1 <= capacity <= MAX_SESSIONS:
            raise ValueError('Invalid presence capacity.')
        self._capacity = capacity
        self._clock = clock
        self._sessions = OrderedDict()
        self._lock = Lock()

    def authorize_write(self, supplied_secret):
        """Let the origin reject unauthenticated writes before reading a body."""
        return _matches(self._write_secret, supplied_secret)

    def heartbeat(self, body, supplied_secret):
        """Return an HTTP status; never return a session ID or count."""
        if not self.authorize_write(supplied_secret):
            return 403
        if type(body) is not bytes:
            return 400
        if len(body) > BODY_CAP:
            return 413
        match = _BODY.fullmatch(body)
        if match is None:
            return 400
        session_id = match[1]
        with self._lock:
            now = self._clock()
            self._prune(now)
            if session_id not in self._sessions and len(self._sessions) >= self._capacity:
                return 503
            self._sessions[session_id] = now + TTL_SECONDS
            self._sessions.move_to_end(session_id)
        return 204

    def count(self, supplied_secret):
        """Return (HTTP status, count or None)."""
        if not _matches(self._count_secret, supplied_secret):
            return 403, None
        with self._lock:
            self._prune(self._clock())
            return 200, len(self._sessions)

    def prune(self):
        """Call periodically from the origin loop to delete expired idle entries."""
        with self._lock:
            self._prune(self._clock())

    def _prune(self, now):
        # Fixed TTL + monotonic clock keeps expirations ordered by last heartbeat.
        while self._sessions and next(iter(self._sessions.values())) <= now:
            self._sessions.popitem(last=False)
