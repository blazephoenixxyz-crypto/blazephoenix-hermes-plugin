"""Offline tests of the transport (_http) against real sockets on 127.0.0.1: a local http.server, no network.

Each test names the mutant that turns it red (see tests/mutants.py, which runs them)."""

import http.server
import json
import pathlib
import sys
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bp  # noqa: E402

BODY = {"jsonrpc": "2.0", "id": 1, "result": "0x2105"}


class _Server:
    """A ThreadingHTTPServer on an ephemeral port; `route(handler)` answers every GET and POST."""

    def __init__(self, route):
        self.hits = []
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("content-length") or 0)
                srv.hits.append((self.command, self.path, self.rfile.read(n)))
                try:
                    route(self)
                except (BrokenPipeError, ConnectionResetError):
                    pass   # the client gave up first: that is what some tests expect

            do_GET = do_POST = _any

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _json(h, obj=BODY):
    raw = json.dumps(obj).encode()
    h.send_response(200)
    h.send_header("content-type", "application/json")
    h.send_header("content-length", str(len(raw)))
    h.end_headers()
    h.wfile.write(raw)


@pytest.fixture
def serve(monkeypatch):
    monkeypatch.setenv("no_proxy", "*")
    made = []

    def make(route):
        made.append(_Server(route))
        return made[-1]
    yield make
    for s in made:
        s.close()


# ---- redirects: a 3xx is never followed --------------------------------------------------------

def test_http_reads_a_plain_200(serve):
    s = serve(_json)
    assert bp._http(s.url + "/x") == BODY
    assert bp._http(s.url + "/x", {"a": 1}) == BODY and s.hits[-1][0] == "POST"


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("target", ["other-origin", "same-origin"])
def test_http_refuses_a_redirect(serve, code, method, target):  # mutants: M164, M165, red on f562351
    """Hosted API (GET prepare/find, POST decode) and your RPC (POST): a 3xx fails as itself, in every
    form urllib would follow (GET 301-308, POST 301-303 turned into a GET), and the target sees no request.
    POST 307/308 already failed on f562351; they stay as guards."""
    other = serve(_json)
    path = other.url + "/moved" if target == "other-origin" else "/moved"

    def redirect(h):
        if h.path == "/moved":
            return _json(h)
        h.send_response(code)
        h.send_header("location", path)
        h.send_header("content-length", "0")
        h.end_headers()
    s = serve(redirect)
    with pytest.raises(bp.BPError) as e:
        bp._http(s.url + "/start", {"a": 1} if method == "POST" else None, secret=s.url if method == "POST" else None)
    assert e.value.code == "network" and f"({code})" in str(e.value)
    assert other.hits == [] and [p for _, p, _ in s.hits] == ["/start"]
    assert s.url not in str(e.value) and "moved" not in str(e.value)   # never echo a URL or the Location


# ---- one deadline for the whole request, not only for each socket wait ---------------------------

def _drip(raw, every):
    def route(h):
        for i in range(len(raw)):
            h.wfile.write(raw[i:i + 1])
            h.wfile.flush()
            time.sleep(every)
    return route


_PAD = json.dumps(BODY).encode().ljust(48)


@pytest.mark.parametrize("every", [0.02, 0.05])
@pytest.mark.parametrize("part", ["body", "headers"])
def test_http_gives_up_on_a_dripping_answer(serve, monkeypatch, part, every):  # mutants: M166, M167, red on f562351
    """Every byte comes well inside TIMEOUT, so a per-recv timeout never fires; the whole answer takes
    at least 48 x `every` > TIMEOUT. It fails as a timeout within about TIMEOUT, and says nothing of the URL."""
    monkeypatch.setattr(bp, "TIMEOUT", 0.4)
    head = b"HTTP/1.0 200 OK\r\ncontent-type: application/json\r\ncontent-length: %d\r\n\r\n" % len(_PAD)
    if part == "body":
        def route(h):
            h.wfile.write(head)
            _drip(_PAD, every)(h)
    else:
        route = _drip(head + _PAD, every)   # the status line and headers drip too
    s = serve(route)
    t0 = time.monotonic()
    with pytest.raises(bp.BPError) as e:
        bp._http(s.url + "/rpc", {"a": 1}, secret=s.url)
    assert time.monotonic() - t0 < 0.4 + 0.5
    assert e.value.code == "network" and "(TimeoutError)" in str(e.value)
    assert "your RPC" in str(e.value) and s.url not in str(e.value) and "127.0.0.1" not in str(e.value)


@pytest.mark.parametrize("delay", [0.0, 0.15])
def test_http_takes_an_answer_inside_the_deadline(serve, monkeypatch, delay):
    """Range below the deadline: an answer after `delay` < TIMEOUT is read whole."""
    monkeypatch.setattr(bp, "TIMEOUT", 0.4)

    def route(h):
        time.sleep(delay)
        _json(h)
    assert bp._http(serve(route).url + "/x") == BODY


def test_http_closes_an_abandoned_answer_after_the_deadline(serve, monkeypatch):  # mutant: M171, red on 02b4053
    """After the caller's deadline nobody waits for the worker: it stops reading and closes the socket, so a body
    that keeps dripping does not hold a socket and a thread open until it ends (here ~10 s)."""
    monkeypatch.setattr(bp, "TIMEOUT", 0.4)
    long_body = json.dumps(BODY).encode().ljust(500)
    closed = threading.Event()

    def route(h):
        h.wfile.write(b"HTTP/1.0 200 OK\r\ncontent-type: application/json\r\ncontent-length: %d\r\n\r\n" % len(long_body))
        h.wfile.flush()
        try:
            for i in range(len(long_body)):
                h.wfile.write(long_body[i:i + 1])
                h.wfile.flush()
                time.sleep(0.02)
        except (BrokenPipeError, ConnectionResetError):
            closed.set()
            raise

    s = serve(route)
    with pytest.raises(bp.BPError) as e:
        bp._http(s.url + "/rpc", {"a": 1}, secret=s.url)
    assert e.value.code == "network" and "(TimeoutError)" in str(e.value)
    assert closed.wait(2.0), "the worker still holds the socket 2 s after the deadline"


def test_http_reads_a_body_in_parts_inside_the_deadline(serve, monkeypatch):  # control for M171
    """A body that comes in several parts inside TIMEOUT is still read whole."""
    monkeypatch.setattr(bp, "TIMEOUT", 0.8)
    raw = json.dumps(BODY).encode()
    head = b"HTTP/1.0 200 OK\r\ncontent-type: application/json\r\ncontent-length: %d\r\n\r\n" % len(raw)

    def route(h):
        h.wfile.write(head)
        for part in (raw[:10], raw[10:20], raw[20:]):
            h.wfile.write(part)
            h.wfile.flush()
            time.sleep(0.05)

    s = serve(route)
    assert bp._http(s.url + "/rpc", {"a": 1}) == BODY
