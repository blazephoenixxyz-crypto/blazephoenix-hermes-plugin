"""Offline tests of the transport (_http) against real sockets on 127.0.0.1: a local http.server, no network.

Each test names the mutant that turns it red (see tests/mutants.py, which runs them)."""

import http.server
import json
import pathlib
import sys
import threading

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
