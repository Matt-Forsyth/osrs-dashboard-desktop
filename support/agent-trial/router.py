"""Loopback-only OSRS chat relay. The private ingress must authenticate callers."""

import argparse
import contextlib
import http.client
import http.server
import json
import os
import re
import socket
import stat
import sys
import threading
import time
from pathlib import Path


HOST = "127.0.0.1"
PORT = 8793
CHAT_PATH = "/v1/chat/completions"
MODEL_ALIAS = "osrs-internal"
SYSTEM_PROMPT = (
    "You are an Old School RuneScape (OSRS) coach. Answer only OSRS coaching "
    "questions in plain text. Briefly decline unrelated requests. Do not claim "
    "to use tools, access accounts, or take actions for the player."
)
MAX_BODY = 32 * 1024
MAX_MESSAGES = 24
MAX_MESSAGE_BYTES = 8 * 1024
MAX_TEXT_BYTES = 24 * 1024
CLIENT_TIMEOUT = 5
MAX_IN_FLIGHT = 4
BURST = 4
RATE_PER_MINUTE = 12
UPSTREAM_HOST = "integrate.api.nvidia.com"
UPSTREAM_TIMEOUT = 30
UPSTREAM_MAX_TOKENS = 1024
UPSTREAM_MAX_BODY = 64 * 1024
MAX_KEY_BYTES = 4096
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?")
BEARER_TOKEN = re.compile(rb"[A-Za-z0-9._~+/-]+=*")
JSON_TYPE = re.compile(r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?', re.I)


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def reject_constant(_):
    raise ValueError("invalid JSON constant")


def decode_json(body):
    return json.loads(body.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant)


def validated_messages(body):
    data = decode_json(body)
    if not isinstance(data, dict) or data.keys() - {"model", "messages", "stream", "max_tokens"}:
        raise ValueError("invalid request")
    if data.get("model") != MODEL_ALIAS or data.get("stream", False) is not False:
        raise ValueError("invalid chat options")
    # The client's compatibility field is checked, never forwarded.
    if "max_tokens" in data and (type(data["max_tokens"]) is not int or data["max_tokens"] <= 0):
        raise ValueError("invalid max_tokens")
    messages = data.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise ValueError("invalid message count")
    clean = [{"role": "system", "content": SYSTEM_PROMPT}]
    total = 0
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.keys() != {"role", "content"}:
            raise ValueError("invalid message fields")
        role, text = message["role"], message["content"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("invalid message text")
        size = len(text.encode("utf-8"))
        total += size
        if size > MAX_MESSAGE_BYTES or total > MAX_TEXT_BYTES:
            raise ValueError("message text too large")
        if index == 0 and role == "system":
            continue
        if role not in ("user", "assistant"):
            raise ValueError("invalid message role")
        clean.append({"role": role, "content": text})
    if clean[-1]["role"] != "user":
        raise ValueError("chat must end with user text")
    return clean


def shutdown_socket(sock):
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass


def load_key(credential_file):
    if credential_file is None:
        directory = os.environ.get("CREDENTIALS_DIRECTORY")
        if not directory:
            raise ValueError("credential file is required")
        credential_file = Path(directory) / "nvidia-api-key"
    # Reject special files without blocking on, e.g., a FIFO.
    with os.fdopen(os.open(credential_file, os.O_RDONLY | os.O_NONBLOCK), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("credential must be a regular file")
        raw = handle.read(MAX_KEY_BYTES + 1)
    token = raw.rstrip(b"\r\n")
    if len(raw) > MAX_KEY_BYTES or not BEARER_TOKEN.fullmatch(token):
        raise ValueError("invalid credential")
    return token.decode("ascii")


class UpstreamError(Exception):
    pass


class UpstreamTimeout(UpstreamError):
    pass


class NvidiaUpstream:
    def __init__(self, model, key):
        if not 1 <= len(model) <= 128 or not MODEL_ID.fullmatch(model):
            raise ValueError("invalid configured model")
        self.model = model
        self.key = key

    def __call__(self, messages):
        payload = json.dumps({
            "model": self.model, "messages": messages,
            "max_tokens": UPSTREAM_MAX_TOKENS, "stream": False,
        }).encode("utf-8")
        headers = {"Authorization": "Bearer " + self.key, "Content-Type": "application/json",
                   "Accept": "application/json"}
        deadline = time.monotonic() + UPSTREAM_TIMEOUT
        expired = threading.Event()
        try:
            # Direct, verified TLS; http.client has no proxy or redirect handling.
            with contextlib.closing(http.client.HTTPSConnection(UPSTREAM_HOST, 443, timeout=UPSTREAM_TIMEOUT)) as conn:
                conn.connect()
                remaining = deadline - time.monotonic()
                if remaining <= 0 or conn.sock is None:
                    raise UpstreamTimeout()
                upstream_socket = conn.sock

                def abort():
                    expired.set()
                    shutdown_socket(upstream_socket)

                timer = threading.Timer(remaining, abort)
                timer.start()
                try:
                    conn.request("POST", CHAT_PATH, body=payload, headers=headers)
                    with conn.getresponse() as response:
                        if response.status != 200 or response.getheader("Content-Encoding") is not None:
                            raise UpstreamError()
                        if not JSON_TYPE.fullmatch(response.getheader("Content-Type") or ""):
                            raise UpstreamError()
                        body = response.read(UPSTREAM_MAX_BODY + 1)
                finally:
                    timer.cancel()
            if expired.is_set() or time.monotonic() >= deadline:
                raise UpstreamTimeout()
            if len(body) > UPSTREAM_MAX_BODY:
                raise UpstreamError()
            content = decode_json(body)["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise UpstreamError()
            content.encode("utf-8")  # Refuse unpaired JSON surrogates.
            return content
        except TimeoutError:
            raise UpstreamTimeout() from None
        except (OSError, http.client.HTTPException, ValueError, TypeError, LookupError, RecursionError):
            if expired.is_set() or time.monotonic() >= deadline:
                raise UpstreamTimeout() from None
            raise UpstreamError() from None


class RequestBudget:
    def __init__(self):
        self.lock = threading.Lock()
        self.tokens = BURST
        self.updated = time.monotonic()

    def consume(self):
        with self.lock:
            now = time.monotonic()
            self.tokens = min(BURST, self.tokens + (now - self.updated) * RATE_PER_MINUTE / 60)
            self.updated = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True


class TrialHandler(http.server.BaseHTTPRequestHandler):
    # One request per connection. Never answer Expect with 100 Continue.
    protocol_version = "HTTP/1.0"

    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        # The base parser's message/explanation may contain untrusted input.
        if code == 501:
            self.reply(405, {"error": {"message": "Method not allowed"}})
        else:
            self.reply(code, {"error": {"message": "Invalid HTTP request"}})

    def handle(self):
        self.connection.settimeout(CLIENT_TIMEOUT)
        self.input_deadline = threading.Timer(CLIENT_TIMEOUT, shutdown_socket, args=(self.connection,))
        self.input_deadline.start()
        try:
            super().handle()
        except OSError:
            pass  # Client disconnected or exceeded its I/O timeout.
        finally:
            self.input_deadline.cancel()

    def reply(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        if status == 405:
            self.send_header("Allow", "POST")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def fail(self, status, message):
        self.reply(status, {"error": {"message": message}})

    def do_POST(self):
        if self.requestline.split()[1] != CHAT_PATH:
            return self.fail(404, "Not found")
        assert isinstance(self.server, TrialServer)
        logins = self.headers.get_all("Tailscale-User-Login", [])
        if self.server.allowed_logins is not None and (len(logins) != 1 or logins[0] not in self.server.allowed_logins):
            return self.fail(403, "This endpoint is limited to internal testers")
        if self.request_version not in ("HTTP/1.0", "HTTP/1.1"):
            return self.fail(400, "Invalid HTTP version")
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Expect"):
            return self.fail(400, "Unsupported request framing")
        types = self.headers.get_all("Content-Type", [])
        if self.headers.get_all("Content-Encoding") or len(types) != 1 or not JSON_TYPE.fullmatch(types[0]):
            return self.fail(415, "Expected uncompressed UTF-8 application/json")
        lengths = self.headers.get_all("Content-Length", [])
        if not lengths:
            return self.fail(411, "Content-Length required")
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
            return self.fail(400, "Invalid Content-Length")
        length = int(lengths[0])
        if length > MAX_BODY:
            return self.fail(413, "Request too large")
        body = self.rfile.read(length)
        self.input_deadline.cancel()
        try:
            if len(body) != length:
                raise ValueError("incomplete body")
            messages = validated_messages(body)
        except (ValueError, RecursionError):
            return self.fail(400, "Invalid chat request")
        if not self.server.budget.consume():
            return self.fail(429, "Internal trial rate limit reached")
        try:
            content = self.server.upstream(messages)
        except UpstreamTimeout:
            return self.fail(504, "Upstream timed out")
        except UpstreamError:
            return self.fail(502, "Upstream unavailable")
        self.reply(200, {"choices": [{"message": {"content": content}}]})


class TrialServer(http.server.ThreadingHTTPServer):
    request_queue_size = 8
    daemon_threads = True

    def __init__(self, upstream, port=PORT, *, allowed_logins=None):
        self.upstream = upstream
        self.allowed_logins = None if allowed_logins is None else frozenset(allowed_logins)
        self.budget = RequestBudget()
        self.slots = threading.BoundedSemaphore(MAX_IN_FLIGHT)
        super().__init__((HOST, port), TrialHandler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            # Do not read, queue, or spawn another thread when at capacity.
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Even unexpected exceptions may embed prompts, header values, or secrets.
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credential-file", type=Path, help="override systemd's nvidia-api-key credential path")
    args = parser.parse_args()
    try:
        upstream = NvidiaUpstream(os.environ.get("NVIDIA_MODEL", ""), load_key(args.credential_file))
        allowed = {entry.strip() for entry in os.environ.get("OSRS_TRIAL_TAILSCALE_LOGINS", "").split(",") if entry.strip()}
        if not allowed or any(not re.fullmatch(r"[!-~]{1,254}", entry) for entry in allowed):
            raise ValueError("a Tailscale login allowlist is required")
        server = TrialServer(upstream, allowed_logins=allowed)
    except (OSError, ValueError):
        print("Router startup failed: check the model, credential, allowlist, and listener.", file=sys.stderr)
        return 1
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
