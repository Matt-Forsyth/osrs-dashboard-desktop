"""Opt-in session heartbeat; call tick from one dashboard background worker."""
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from secrets import token_hex
import ssl
from time import monotonic

HOST = 'api.forsythdevelopment.com'
PATH = '/v1/osrs-dashboard/presence'
INTERVAL_SECONDS = 45
SOCKET_TIMEOUT_SECONDS = 3


def api_deployed():
    """Only a payload staged with the fixed release flag enables presence."""
    marker = Path(__file__).with_name('presence-api-deployed')
    try:
        with marker.open('rb') as handle:
            return handle.read(3) == b'1\n'
    except OSError:
        return False


def _post(body):
    # Use platform trust with hostname verification; don't honor SSLKEYLOGFILE.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_default_certs()
    connection = HTTPSConnection(HOST, 443, timeout=SOCKET_TIMEOUT_SECONDS, context=context)
    try:
        connection.request('POST', PATH, body=body, headers={
            'Content-Type': 'application/json', 'Connection': 'close',
        })
        # Don't consume or inspect the response body and never follow a redirect.
        connection.getresponse().close()
    finally:
        connection.close()


class PresenceClient:
    """One instance per running dashboard backend; never persists a session ID."""

    def __init__(self, consent, *, clock=monotonic, send=_post):
        self._consent = consent
        self._clock = clock
        self._send = send
        self._body = None
        self._next = None

    def tick(self):
        """Attempt one due heartbeat only when current consent is explicitly true."""
        try:
            if self._consent() is not True:
                return
        except (OSError, ValueError):
            return  # Unreadable/invalid settings fail closed.
        now = self._clock()
        if self._next is not None and now < self._next:
            return
        self._next = now + INTERVAL_SECONDS
        try:
            if self._body is None:
                self._body = f'{{"session_id":"{token_hex(16)}"}}'.encode('ascii')
            self._send(self._body)
        except (OSError, HTTPException):
            pass  # Best effort; no retries, logging, or user-facing failure.