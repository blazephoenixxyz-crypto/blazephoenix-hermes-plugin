"""BlazePhoenix quotes for Hermes: the eth_call runs on YOUR node, everything is verified locally.

Flow of one quote:
  1. prepare  (blazephoenix.xyz, pure, no RPC): the request object (deadline, slippage) and the
     eth_call it expects. The plugin re-encodes that eth_call itself and refuses any difference.
  2. eth_call on the RPC from BLAZEPHOENIX_RPC_<CHAIN> to the Quoter pinned in this file.
  3. decode   (blazephoenix.xyz, pure, no RPC): the quote, the Phoenix Check and unsigned calldata.
  4. The plugin decodes the raw eth_call result itself, refuses a decode that disagrees with it,
     and verifies the calldata field by field against the request and the route its own node
     returned, before anything is shown as ready to sign.

Nothing here signs, sends a transaction or touches a private key. Standard library only.
"""

from __future__ import annotations

import base64
import json
from fractions import Fraction
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

API = "https://blazephoenix.xyz"
UA = "blazephoenix-hermes/1.1.0"
TIMEOUT = 20

# Protocol 1.0.0 deployments (@blazephoenix/sdk src/deployments.ts and src/constants.ts).
# A new deployment reaches users only through a reviewed release of this plugin.
CHAINS = {
    8453: dict(key="BASE", name="Base", router="0x2a779f9Be49aac57495A8B6467Cc325a8a47Eb9f",
               quoter="0x4cEF0615614B212895F45Aa1D4833B16666E18d3",
               tokens=dict(WETH="0x4200000000000000000000000000000000000006",
                           USDC="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913")),
    1: dict(key="ETHEREUM", name="Ethereum", router="0xE1aE5f49013920CF71De8CED4043e14C4d63416b",
            quoter="0x4a20AA0912388ff7A9221Ab6BFC224cc20Baa0c3",
            tokens=dict(WETH="0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
                        USDC="0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48")),
    10: dict(key="OPTIMISM", name="Optimism", router="0x7262e7483ab6f0db7b8f90eC3a9de3B02Ab36F6A",
             quoter="0xfB18EF6f62A0278A273Af4b7A46b454F9E482dc2",
             tokens=dict(WETH="0x4200000000000000000000000000000000000006",
                         USDC="0x0b2C639c533813f4Aa9D7837CAf62653d097Ff85")),
    42161: dict(key="ARBITRUM", name="Arbitrum", router="0x7262e7483ab6f0db7b8f90eC3a9de3B02Ab36F6A",
                quoter="0xfB18EF6f62A0278A273Af4b7A46b454F9E482dc2",
                tokens=dict(WETH="0x82aF49447D8a07e3bd95BD0d56f35241523fBab1",
                            USDC="0xaf88d065e77c8cC2239327C5EDb3A432268e5831")),
    4663: dict(key="ROBINHOOD", name="Robinhood Chain", router="0x7262e7483ab6f0db7b8f90eC3a9de3B02Ab36F6A",
               quoter="0xE1aE5f49013920CF71De8CED4043e14C4d63416b",
               tokens=dict(WETH="0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73",
                           USDG="0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168")),
}
ALIASES = {"base": 8453, "eth": 1, "ethereum": 1, "mainnet": 1, "op": 10, "optimism": 10,
           "arb": 42161, "arbitrum": 42161, "robinhood": 4663, "rh": 4663}

SEL_PREVIEW = "a4c29e06"   # previewPlanWithMinOut(address,address,uint256,uint256)
SEL_SWAP = "36457c51"      # swapExactIn(Route,uint256,uint256,address,uint256)
HARD_IMPACT_BPS, CAUTION_IMPACT_BPS = 2000, 200   # @blazephoenix/sdk src/checks.ts
SEL_EXACT = "98f3b91a"     # previewPlanExact(address,address,uint256)
FEE_BPS = 28               # V1 protocol fee; previewPlanExact returns the gross exactOut
MAX_DEADLINE_SEC = 3600
# Base Builder Code (ERC-8021): code "bc_rr7fua1b", its length, schema 0, then the 16-byte marker.
BUILDER_SUFFIX = {8453: bytes.fromhex("62635f72723766756131620b0080218021802180218021802180218021")}

# ABI types: a scalar is a string, a tuple a list, a dynamic array a 1-tuple (element,).
LEG = ["address", "address", "uint8", "uint24", "int24", "bool", "bool", "uint256", "uint256", "bytes32"]
HOP = ["address", "address", "uint256", "uint256", (LEG,)]
ROUTE = [(HOP,), "uint256", "uint256", "uint256", "uint256", "uint256", "uint256", "bool", "bool"]
PREVIEW = [ROUTE] + ["uint256"] * 10 + ["uint8", "address", "bool"]
PREVIEW_OUT = [PREVIEW, ROUTE, "bool"]
EXACT_OUT = [ROUTE, "uint256"]
SWAP_IN = [ROUTE, "uint256", "uint256", "address", "uint256"]
PV_FIELDS = ["route", "grossOut", "protocolFee", "safetyBuffer", "netOut", "ironFloor", "userMinOut",
             "effectiveMinOut", "estGas", "hops", "legs", "topology", "bridgeUsed", "canExecute"]


class BPError(Exception):
    def __init__(self, code: str, message: str, details=None):
        super().__init__(message)
        self.code, self.details = code, details


# ---- minimal strict ABI codec ------------------------------------------------------------------

def _dyn(t) -> bool:
    return t == "bytes" or isinstance(t, tuple) or (isinstance(t, list) and any(_dyn(x) for x in t))


def _head(t) -> int:
    return 32 if _dyn(t) or isinstance(t, str) else sum(_head(x) for x in t)


def _word(d: bytes, o: int) -> int:
    if o < 0 or o + 32 > len(d):
        raise BPError("abi", "ABI data too short")
    return int.from_bytes(d[o:o + 32], "big")


def _scalar(t: str, w: int):
    if t == "address":
        if w >> 160:
            raise BPError("abi", "dirty address word")
        return "0x%040x" % w
    if t == "bool":
        if w > 1:
            raise BPError("abi", "dirty bool word")
        return bool(w)
    if t == "bytes32":
        return "0x%064x" % w
    bits = int(t.lstrip("uint") or 256)
    if t.startswith("uint"):
        if w >> bits:
            raise BPError("abi", f"{t} out of range")
        return w
    v = w - (1 << 256) if w >> 255 else w
    if not -(1 << (bits - 1)) <= v < (1 << (bits - 1)):
        raise BPError("abi", f"{t} out of range")
    return v


def _dec(t, d: bytes, o: int):
    if t == "bytes":
        n = _word(d, o)
        if n > len(d) - o - 32:
            raise BPError("abi", "bytes length out of range")
        return "0x" + d[o + 32:o + 32 + n].hex()
    if isinstance(t, str):
        return _scalar(t, _word(d, o))
    if isinstance(t, tuple):
        n = _word(d, o)
        if n > len(d) // 32:
            raise BPError("abi", "array length out of range")
        return [_dec(t[0], d, o + 32 + i * _head(t[0])) if not _dyn(t[0])
                else _dec(t[0], d, o + 32 + _word(d, o + 32 + 32 * i)) for i in range(n)]
    out, p = [], o
    for x in t:
        out.append(_dec(x, d, o + _word(d, p)) if _dyn(x) else _dec(x, d, p))
        p += _head(x)
    return out


def _enc(t, v) -> bytes:
    if t == "bytes":
        b = _hex(v)
        return len(b).to_bytes(32, "big") + b + bytes(-len(b) % 32)
    if isinstance(t, str):
        if t == "address":
            v = int(v, 16)
        elif t == "bytes32":
            v = int(v, 16)
        return (int(v) % (1 << 256)).to_bytes(32, "big")
    if isinstance(t, tuple):
        return len(v).to_bytes(32, "big") + _enc([t[0]] * len(v), v)
    heads, tails, size = [], [], sum(_head(x) for x in t)
    for x, y in zip(t, v):
        if _dyn(x):
            heads.append((size + sum(map(len, tails))).to_bytes(32, "big"))
            tails.append(_enc(x, y))
        else:
            heads.append(_enc(x, y))
    return b"".join(heads + tails)


def abi_decode(types: list, data: bytes, strict: bool = True):
    """Decode a tuple; with strict=True the bytes must be exactly the canonical encoding."""
    v = _dec(types, data, 0)
    if strict and _enc(types, v) != data:
        raise BPError("abi", "non-canonical ABI encoding")
    return v


def _hex(s: str) -> bytes:
    if not isinstance(s, str) or not s.startswith("0x"):
        raise BPError("bad_request", "expected 0x-prefixed hex")
    return bytes.fromhex(s[2:])


# ---- inputs ------------------------------------------------------------------------------------

def resolve_chain(chain) -> int:
    s = str(chain if chain is not None else "base").strip().lower()
    cid = int(s) if s.isdigit() else ALIASES.get(s)
    if cid not in CHAINS:
        raise BPError("bad_request", f"unsupported chain {chain!r}: use base, eth, optimism, arbitrum or robinhood")
    return cid


def _addr(a: str, what: str) -> str:
    if not (isinstance(a, str) and re.fullmatch(r"0x[0-9a-fA-F]{40}", a)):
        raise BPError("bad_request", f"{what}: expected a 0x address (40 hex characters)")
    return a.lower()


def resolve_token(cid: int, t: str) -> str:
    s = str(t).strip()
    if s.upper() == "ETH":
        raise BPError("wrap_required", "the 1.x Router trades ERC-20 tokens: wrap ETH to WETH and quote WETH")
    if s.upper() == "BZPX":
        raise BPError("bad_request", "BZPX: coming soon — the token address is not published yet; pass a token address")
    sym = CHAINS[cid]["tokens"].get(s.upper())
    return (sym or _addr(s, "token")).lower()


def _uint(v, what: str) -> int:
    try:
        n = int(str(v), 10)
    except ValueError:
        raise BPError("bad_request", f"{what}: expected an integer in base units") from None
    if not 0 < n < 1 << 256:
        raise BPError("bad_request", f"{what}: must be positive")
    return n


# ---- network -----------------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is never followed, to another origin or the same one: it surfaces as an HTTPError, so the request fails."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None   # no new request: the 3xx is raised as it came


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http(url: str, body=None, secret: str | None = None):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 headers={"content-type": "application/json", "user-agent": UA})
    box = {}
    deadline = time.monotonic() + TIMEOUT

    def run():   # TIMEOUT bounds each socket wait; the join below bounds the whole request (a body that drips)
        try:
            with _OPENER.open(req, timeout=TIMEOUT) as r:
                buf = bytearray()
                while len(buf) < 4_000_000:
                    if time.monotonic() > deadline:   # nobody waits any more: stop, and `with` closes the socket
                        raise TimeoutError("no complete answer within TIMEOUT")
                    part = r.read1(min(65_536, 4_000_000 - len(buf)))
                    if not part:
                        break
                    buf += part
                box["value"] = json.loads(bytes(buf))
        except Exception as e:  # handed back to the caller's thread below
            box["error"] = e

    t = threading.Thread(target=run, name="bp-http", daemon=True)
    t.start()
    t.join(TIMEOUT)
    try:
        if t.is_alive():
            raise TimeoutError("no complete answer within TIMEOUT")
        if "error" in box:
            raise box["error"]
        return box["value"]
    except Exception as e:  # never echo a URL: an RPC URL may carry a key
        msg = str(getattr(e, "code", "") or type(e).__name__)
        raise BPError("network", f"request to {'your RPC' if secret else urllib.parse.urlsplit(url).netloc} failed ({msg})") from None


def _rpc_env(cid: int) -> str:
    return f"BLAZEPHOENIX_RPC_{CHAINS[cid]['key']}"


def rpc_url(cid: int) -> str:
    from agent.secret_scope import get_secret
    name = _rpc_env(cid)
    url = (get_secret(name) or "").strip()
    if not _rpc_url_allowed(url):
        raise BPError("rpc_required", f"set {name} to your own node URL for {CHAINS[cid]['name']} (any provider): "
                      "https://, or http:// only for a node on this machine (localhost)")
    return url


_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def _rpc_url_allowed(url: str) -> bool:
    """https anywhere; plain http only to a node on this machine (as @blazephoenix/sdk isAllowedRpcUrl).
    Over http to anywhere else the key in the URL and every eth_call result travel in the clear."""
    try:
        u = urllib.parse.urlsplit(url)
        host = u.hostname
    except ValueError:
        return False
    scheme = u.scheme.lower()
    if scheme == "https":
        return bool(host)
    return scheme == "http" and host in _LOCAL_HOSTS


def _secrets() -> list:
    """Every RPC URL configured, one per chain that has one (the same names rpc_url reads)."""
    from agent.secret_scope import get_secret
    return [u for u in ((get_secret(_rpc_env(cid)) or "").strip() for cid in CHAINS) if u]


_URL = re.compile(r"://[^\s'\"<>]+")

# ---- redaction: one rule shared with the MCP server, pinned by tests/fixtures/scrub-vectors.json ----

_SHORT = 4              # a piece shorter than this (skeleton length) is never searched inside other text
_MARK = "[redacted]"
_IGNORABLE = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180D), (0x180F, 0x180F),
              (0x2065, 0x2065), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0xE0000, 0xE0FFF))


def _gap(c: str) -> bool:
    """White space, control, format, surrogate or default-ignorable: skipped when text is compared."""
    return c.isspace() or unicodedata.category(c) in ("Cc", "Cf", "Cs") or any(a <= ord(c) <= b for a, b in _IGNORABLE)


_HEX, _DEC = frozenset("0123456789abcdefABCDEF"), frozenset("0123456789")
_ALNUM = frozenset("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_PART = _HEX | frozenset("#uxX;")   # every character an escape has after its first


def _run(s: str, p: int, most: int, digits) -> int:
    """The end of the run of up to most characters of digits in s from p."""
    j = p
    while j < len(s) and j - p < most and s[j] in digits:
        j += 1
    return j


def _esc1(s: str, i: int) -> tuple:
    """(c, j) when s[i:j] is %HH, \\uHHHH, &#D; or &#xH; (up to 7 decimal or 6 hex digits) for c, an ASCII
    letter or digit; (None, i) otherwise. Only letters and digits: a symbol keeps its written forms (_FORMS)."""
    if s.startswith("%", i):
        p, base = i + 1, 16
        j = stop = _run(s, p, 2, _HEX)
        ok = j - p == 2
    elif s.startswith("\\u", i):
        p, base = i + 2, 16
        j = stop = _run(s, p, 4, _HEX)
        ok = j - p == 4
    elif s.startswith("&#", i):
        hexa = s[i + 2:i + 3] in ("x", "X")
        p, base = (i + 3, 16) if hexa else (i + 2, 10)
        j = _run(s, p, 6 if hexa else 7, _HEX if hexa else _DEC)
        ok, stop = j > p and s.startswith(";", j), j + 1
    else:
        return None, i
    if ok:
        v = int(s[p:j], base)
        if v < 128 and chr(v) in _ALNUM:
            return chr(v), stop
    return None, i


def _esc(s: str, i: int) -> tuple:
    """_esc1 read through the _gap characters after the escape's first character, as the skeleton skips them
    anywhere: (c, j) with s[i:j] the whole escape, the characters inside it included; (None, i) otherwise.
    Linear: the read stops at the first character that is neither _PART nor _gap, so at the next escape."""
    t, at, k = s[i], [i], i + 1
    while k < len(s) and len(t) < 10:
        if s[k] in _PART:
            t += s[k]
            at.append(k)
        elif not _gap(s[k]):
            break
        k += 1
    c, j = _esc1(t, 0)
    return (None, i) if c is None else (c, at[j - 1] + 1)


def _skel(s: str, esc: bool = True) -> tuple:
    """(skeleton, where, end): s without _gap characters, an escaped ASCII letter or digit (_esc) read as
    itself unless esc is False, lower-cased where the lower case is one character; skeleton[i] stands for
    s[where[i]:end[i]]. esc False is the literal skeleton: gap and case only."""
    out, where, end = [], [], []
    i, n = 0, len(s)
    while i < n:
        c, j = s[i], i + 1
        if esc and c in "%\\&":
            e, k = _esc(s, i)
            if e is not None:
                c, j = e, k
        if not _gap(c):
            low = c.lower()
            out.append(low if len(low) == 1 else c)
            where.append(i)
            end.append(j)
        i = j
    return "".join(out), where, end


def _json(s: str) -> list:
    """s JSON-escaped without its quotes, as json.dumps writes it with non-ASCII as written and as \\uXXXX, each
    with '/' as written and escaped (PHP json_encode); and s with only its '/' escaped (the MCP server's F3)."""
    forms = []
    for ascii_only in (False, True):
        j = json.dumps(s, ensure_ascii=ascii_only)[1:-1]
        forms += [j, j.replace("/", "\\/")]
    return forms + [s.replace("/", "\\/")]


def _html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


_FORMS = (   # every written form of a piece the node may quote; a new form is a new entry
    lambda a: [a],                                                                         # F0 as configured
    lambda a: [urllib.parse.unquote(a)],                                                   # F1 percent-decoded
    lambda a: [urllib.parse.quote(urllib.parse.unquote(a), safe="!'()*~-._")],             # F2 percent-encoded
    lambda a: [j for x in (a, urllib.parse.unquote(a)) for j in _json(x)],                # F3 JSON-escaped (\uXXXX or not), '/' plain or escaped; '/' escaped alone
    lambda a: [_html(x) for x in (a, urllib.parse.unquote(a))],                            # F4 HTML-escaped
)


def _split(url: str) -> dict:
    """The parts of a URL as urllib.parse.urlsplit cuts them, without its clean-ups (the MCP server cuts the same)."""
    rest, i = url, url.find(":")
    if i > 0 and url[0].isascii() and url[0].isalpha() and all(c.isascii() and (c.isalnum() or c in "+-.") for c in url[:i]):
        rest = url[i + 1:]
    netloc = ""
    if rest[:2] == "//":
        j = min([k for k in (rest.find(d, 2) for d in "/?#") if k >= 0] or [len(rest)])
        netloc, rest = rest[2:j], rest[j:]
    path, _, frag = rest.partition("#")
    path, _, query = path.partition("?")
    userinfo, at, hostport = netloc.rpartition("@")
    user, _, pw = userinfo.partition(":")
    host = hostport[1:].partition("]")[0] if hostport.startswith("[") else hostport.partition(":")[0]
    return {"netloc": netloc, "path": path, "query": query, "frag": frag, "user": user, "pw": pw, "at": bool(at),
            "host": host.lower(), "bare": re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", url)}


def _longs(pieces, esc: bool = True) -> set:
    return {k for a in pieces if a for form in _FORMS for f in form(a) for k in [_skel(f, esc)[0]] if len(k) >= _SHORT}


def _put(st: list, hits: list, spans: list) -> None:
    """st = [text, lo, hi], text[k] standing for source[lo[k]:hi[k]] (None: the source itself), with every
    hit (a, b) replaced by _MARK; the source span of each hit goes to spans."""
    text, lo, hi = st
    if lo is None:
        lo, hi = list(range(len(text))), list(range(1, len(text) + 1))
    out, nlo, nhi, last = [], [], [], 0
    for a, b in hits:
        src = (lo[a], hi[b - 1])
        spans.append(src)
        out += [text[last:a], _MARK]
        nlo += lo[last:a] + [src[0]] * len(_MARK)
        nhi += hi[last:a] + [src[1]] * len(_MARK)
        last = b
    st[:] = ["".join(out) + text[last:], nlo + lo[last:], nhi + hi[last:]]


def _cut(st: list, longs: list, esc: bool, spans: list) -> None:
    """Every match of a skeleton in longs replaced in st (_put), from its first to its last character."""
    sk, where, end = _skel(st[0], esc)
    for f in longs:
        hits, i = [], sk.find(f)
        while i >= 0:
            hits.append((where[i], end[i + len(f) - 1]))
            i = sk.find(f, i + len(f))
        if hits:
            _put(st, hits, spans)
            sk, where, end = _skel(st[0], esc)


def _alone(st: list, k: str, esc: bool, spans: list) -> None:
    """Every match of the skeleton k replaced in st (_put) where it stands alone: no [A-Za-z0-9] in the text
    just before its first or just after its last character."""
    text = st[0]
    sk, where, end = _skel(text, esc)
    hits, i = [], sk.find(k)
    while i >= 0:
        a, b = where[i], end[i + len(k) - 1]
        if not any(0 <= j < len(text) and text[j].isascii() and text[j].isalnum() for j in (a - 1, b)):
            hits.append((a, b))
            i = sk.find(k, i + len(k))
        else:
            i = sk.find(k, i + 1)
    if hits:
        _put(st, hits, spans)


def _order(keys) -> list:
    return sorted(keys, key=lambda k: (-len(k), k))


def _hide(text: str, keys: dict, spans=None) -> str:
    """text with what both paths take out replaced by _MARK. keys[esc] = (longs, shorts): the literal path (esc
    False, the skeleton without escapes read) and the escape path (esc True) each run _cut on longs and _alone
    on each short, on the whole text, and give the source spans they cut; spans that overlap are joined (one
    _MARK), spans that only touch are not. So reading escapes never loses a literal match. spans: source
    spans found before, taken out as well (_join)."""
    spans = list(spans or [])
    for esc, (longs, shorts) in keys.items():
        st = [text, None, None]
        _cut(st, longs, esc, spans)
        for k in shorts:
            _alone(st, k, esc, spans)
    return _join(text, spans)


def _join(text: str, spans: list) -> str:
    """text with every span replaced by _MARK; spans that overlap are joined (one _MARK), spans that only
    touch are not."""
    out, last, a, b = [], 0, 0, -1
    for x, y in sorted(spans):
        if x < b:
            b = max(b, y)
            continue
        if b >= 0:
            out += [text[last:a], _MARK]
            last = b
        a, b = x, y
    if b >= 0:
        out += [text[last:a], _MARK]
        last = b
    return "".join(out) + text[last:]


# ---- Basic credentials: every byte sequence a client may encode, and the header whatever it holds ----

def _latin1(s: str) -> bytes | None:
    """The bytes of s written one per character (latin-1, what HTTP clients send), or None when a
    character is above U+00FF and has no such form."""
    try:
        return s.encode("latin-1")
    except UnicodeEncodeError:
        return None


def _utf8(s: str) -> bytes | None:
    try:
        return s.encode()
    except UnicodeEncodeError:   # a lone surrogate has no UTF-8 form
        return None


def _cred_bytes(parts: list) -> list:
    """Every byte sequence a client may send for the parts joined by ':': percent-decoded, as written and
    percent-encoded, each in UTF-8 and in latin-1 (the MCP server's credBytes)."""
    out = []
    try:
        enc = [[urllib.parse.quote(urllib.parse.unquote(p), safe="!'()*~-._")] for p in parts]
    except UnicodeEncodeError:
        enc = [[]]
    forms = [[urllib.parse.unquote(p) for p in parts], list(parts)] + ([[q[0] for q in enc]] if all(len(q) == 1 for q in enc) else [])
    for f in forms:
        s = ":".join(f)
        for b in (_utf8(s), _latin1(s)):
            if b is not None and b not in out:
                out.append(b)
    return out


def _unbase64(t: str) -> bytes | None:
    """The bytes of a base64 or base64url token (padded or not), or None when it has no such reading."""
    s = t.rstrip("=").replace("-", "+").replace("_", "/")
    if not re.fullmatch(r"[A-Za-z0-9+/]+", s) or len(s) % 4 == 1:
        return None
    return base64.b64decode(s + "=" * (-len(s) % 4))


# The value of an Authorization header (any header name ending in it): a list of one or more auth-params
# (Digest and the like) and what follows it up to the next gap, or one token. An auth-param: a name, '='
# (spaces before it, or after it when a quote follows: a padded base64 token then a word is no
# parameter), then a quoted value (quoted pairs read), the same quoted value as JSON
# writes it (\"...\"), or a token. Explicit ASCII classes only, so the MCP server's regex is this one;
# no two ways to match the same text, so no backtracking blow-up.
_C = r"""(?:[^ \t\r\n"'<>\\]|\\[^ \t\r\n"'<>\\])+"""
_P = r"""[A-Za-z0-9!#$%&*+.^_`|~-]+(?:[ \t]+=[ \t]*|=(?:[ \t]+(?=\\?"))?)(?:"(?:[^"\\\r\n]|\\[^\r\n])*"|\\"(?:[^"\\\r\n]|\\[^"\r\n])*\\"|[^ \t\r\n",]*)"""
_AUTH = re.compile(r"""(^|[^A-Za-z0-9_-])([A-Za-z0-9_-]*authorization\\?["']?[ \t]*[:=][ \t]*\\?["']?)"""
                   r"""([A-Za-z][A-Za-z0-9!#$%&*+.^_`|~-]*[ \t]+(?=[^ \t\r\n=]))?""" + rf"({_P}(?:[ \t]*,[ \t]*{_P})*(?:{_C})?|{_C})", re.A | re.I)
# a base64 or base64url token after the word basic (punctuation after it is not part of it) that reads as bytes holding ':'
_BASIC = re.compile(r"(^|[^A-Za-z0-9_-])(basic[ \t]+)([A-Za-z0-9+/_-]+=*)", re.A | re.I)
_RUN = re.compile(r"[A-Za-z0-9+/_-]+={0,2}")   # a run that may be base64 or base64url


def _basic(text: str, creds: set, users: list) -> str:
    """text with every Authorization value, every Basic token and every base64 run that reads as a known
    credential (or as a known user, ':' and anything) replaced by _MARK; scheme and header name are kept."""
    return _join(text, _basic_spans(text, creds, users))


def _basic_spans(text: str, creds: set, users: list) -> list:
    """The spans _basic replaces: the value of every Authorization match, every Basic token, every run."""
    spans = [m.span(4) for m in _AUTH.finditer(text)]
    spans += [m.span(3) for m in _BASIC.finditer(text) if b":" in (_unbase64(m.group(3)) or b"")]
    for m in _RUN.finditer(text):
        b = _unbase64(m.group(0))
        if b is not None and (b in creds or any(b.startswith(u + b":") for u in users)):
            spans.append(m.span())
    return spans


def _redact(text: str, secrets: list) -> str | None:
    """Text with every piece of every URL in secrets taken out, in every written form (_FORMS, and base64
    of the user info), compared on the skeleton (_skel), with escapes read and as written (_hide); then
    every Authorization value, Basic token and base64 of a known credential (_basic). Pieces:
    the URL, without scheme, netloc, host, path, query, each query value, user, password, fragment, each
    path segment. A path segment under _SHORT is removed only where it stands alone (not inside a longer
    word). None when a query value, user, password or fragment is under _SHORT: it cannot be removed
    safely, so the caller drops the text."""
    longs, shorts = {False: set(), True: set()}, {False: set(), True: set()}
    basic_creds, basic_users = set(), []
    for url in secrets:
        p = _split(url)
        creds = []
        for kv in p["query"].split("&"):
            if "=" in kv:
                v = kv.split("=", 1)[1]
                creds += [v, urllib.parse.unquote(v.replace("+", " "))]
        creds += [p["user"], p["pw"], p["frag"]]
        creds = [c for c in creds + [urllib.parse.unquote(c) for c in creds] if c]
        if any(len(_skel(c)[0]) < _SHORT for c in creds):
            return None
        segs = [s for s in p["path"].split("/") if s]
        segs += [urllib.parse.unquote(s) for s in segs]
        # an Authorization: Basic header the node may print back, in every byte sequence a client sends
        raws = _cred_bytes([p["user"], p["pw"]]) if p["at"] else []
        basic_creds |= set(raws)
        if p["at"] and p["user"]:
            basic_users += _cred_bytes([p["user"]])
        b64s = [base64.b64encode(raw).decode() for raw in raws]
        basics = b64s + [b.replace("+", "-").replace("/", "_") for b in b64s]
        for esc in (False, True):
            longs[esc] |= _longs([url, p["bare"], p["netloc"], p["host"], p["path"], p["query"], *creds, *segs], esc)
            # F5: base64 or base64url, padded or not, each in every _FORMS spelling (%-encoded, JSON, HTML)
            longs[esc] |= _longs(basics + [b.rstrip("=") for b in basics], esc)
            shorts[esc] |= {s for s in segs if 0 < len(_skel(s, esc)[0]) < _SHORT}
    # the Authorization values, Basic tokens and runs are found in the text as given (a cut piece can neither
    # take a header name away nor split a token) and taken out with the pieces; then _basic once more
    return _basic(_hide(text, {esc: (_order(longs[esc]), [_skel(p, esc)[0] for p in sorted(
        shorts[esc], key=lambda s: (-len(_skel(s, esc)[0]), _skel(s, esc)[0], s))]) for esc in (False, True)},
        _basic_spans(text, basic_creds, basic_users)), basic_creds, basic_users)


def _scrub(text: str, secret: str) -> str | None:
    """Node text with the RPC URL taken out (_redact), then any URL left keeps only its scheme.
    None: the caller drops the node text altogether."""
    text = _redact(text, [secret])
    return None if text is None else _URL.sub("://[redacted]", text)


def seal(obj, secrets=None):
    """obj (dict, list, str) with every configured RPC URL taken out of every string: the URL whole, without
    its scheme, and host with path (and query), in the forms F0-F4. Never a lone piece, so a chain name that
    is also a path segment stays; never withholds. The last check on every answer the tools give."""
    pieces = []
    for url in _secrets() if secrets is None else secrets:
        p = _split(url)
        if p["host"]:
            pieces += [url, p["bare"]]
            for np in (p["netloc"] + p["path"], p["netloc"].rpartition("@")[2] + p["path"]):   # with and without user info
                pieces += [np, *([f"{np}?{p['query']}"] if p["query"] else [])]
    keys = {esc: (_order(_longs(pieces, esc)), []) for esc in (False, True)}
    if not any(longs for longs, _ in keys.values()):
        return obj

    def walk(o):
        if isinstance(o, str):
            return _hide(o, keys)
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        return [walk(v) for v in o] if isinstance(o, (list, tuple)) else o
    return walk(obj)


def rpc(url: str, method: str, params: list):
    r = _http(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, secret=url)
    if not isinstance(r, dict) or "result" not in r:
        err = r.get("error") if isinstance(r, dict) else None
        msg = err.get("message", "no result") if isinstance(err, dict) else "no result"
        clean = _scrub(msg, url) if isinstance(msg, str) else None
        raise BPError("rpc_error", f"your RPC answered an error: {clean[:200]}" if clean is not None
                      else "your RPC answered an error (its text is withheld: it could carry your RPC key)")
    return r["result"]


# ---- checks ------------------------------------------------------------------------------------

def route_consistent(route, tin: str, tout: str) -> bool:
    hops = route[0]
    return (len(hops) > 0 and hops[0][0] == tin and hops[-1][1] == tout
            and all(hops[i][0] == hops[i - 1][1] for i in range(1, len(hops)))
            and all(len(h[4]) > 0 for h in hops))


# The Router's V4 hook gate, copied from bp-dex 0d32d2f so the pure verifier refuses from calldata what the
# Router refuses with RouterE(9). Pinned line by line: tests/fixtures/router-hook-gate.json, checked here by
# tests/test_offline.py and against bp-dex itself by tests/test_dex_parity.py.
THETA_ATTR = 0x040A9400A9                  # BlazePhoenixCore.sol: 4 attribute bits per kind, kind k at [4k+3 : 4k]
A_RESERVES, A_CONC_POOL, A_CONC_SING = 0x1, 0x2, 0x4
KIND_EXTERNAL = 9
HOOK_DELTA_FLAGS = (1 << 3) | (1 << 2)     # Core.hookAltersDeltas: the hook can return swap deltas
HOOK_SWAP_FLAGS = 0xCC                     # Core.hookRunsInSwap: the manager enters the hook during a swap


def _kind_has(kind: int, mask: int) -> bool:
    return ((THETA_ATTR >> (kind << 2)) & 0xF) & mask == mask


def runs_v4(kind: int) -> bool:
    """Does the Router send a leg of this kind to the V4 singleton (Router._execScaled: reserves first, then
    pool-concentrated or external, then the singleton)? Only there are the leg's hooks gated."""
    return (not _kind_has(kind, A_RESERVES) and not (_kind_has(kind, A_CONC_POOL) or kind == KIND_EXTERNAL)
            and _kind_has(kind, A_CONC_SING))


def v4_hooks(route) -> list:
    """(hop, leg, hook) for every leg the Router sends to V4 with a nonzero hook. A leg the Router would
    scale to zero input is skipped there before the gate; it is gated here anyway (stricter, fails closed)."""
    return [(i, j, leg[1]) for i, hop in enumerate(route[0]) for j, leg in enumerate(hop[4])
            if int(leg[1], 16) != 0 and runs_v4(leg[2])]


def phoenix_check(pv: dict, tin: str, tout: str) -> str:
    impact = min(10_000, pv["route"][4])
    if not pv["canExecute"] or not route_consistent(pv["route"], tin, tout):
        return "blocked"
    return "danger" if impact >= HARD_IMPACT_BPS else "caution" if impact >= CAUTION_IMPACT_BPS else "ok"


RANK = {"ok": 0, "caution": 1, "danger": 2, "blocked": 3}


def same_path(a, b) -> bool:
    """Same pools, in the same order and direction: amounts (leg fields 7-8) may differ, the path (fields 0-6 and the
    auxId in 9, which selects a V4 pool) may not."""
    key = lambda r: [(h[0].lower(), h[1].lower(), [[str(f).lower() for f in (*leg[:7], leg[9])] for leg in h[4]]) for h in r[0]]
    return key(a) == key(b)


def read_exact(cid: int, url: str, tin: str, tout: str, amt: int, block: str = "latest"):
    """The Quoter's dry-run of the same request (previewPlanExact) on your node:
    {"net", "route", "raw"} with net = exactOut less the fee rounded up, {"reverted": True} when it
    finds no fill, None when it could not be read (nothing is assumed then)."""
    data = "0x" + SEL_EXACT + _enc(["address", "address", "uint256"], [tin, tout, amt]).hex()
    try:
        r = _http(url, {"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                        "params": [{"to": CHAINS[cid]["quoter"], "data": data}, block]}, secret=url)
    except BPError:
        return None
    if not isinstance(r, dict):
        return None
    if "result" not in r:
        err = r.get("error") if isinstance(r.get("error"), dict) else {}
        msg = err.get("message")
        revert = err.get("code") == 3 or (isinstance(msg, str) and "revert" in msg.lower())
        return {"reverted": True} if revert else None
    try:
        route, out = abi_decode(EXACT_OUT, _hex(r["result"]), strict=False)
    except Exception:
        return None
    if not route[0] or out == 0:
        return {"reverted": True}
    return {"net": out - (out * FEE_BPS + 9_999) // 10_000, "route": route, "raw": r["result"]}


def execution_check(pv: dict, x, tol: int) -> dict:
    """The preview against the dry-run, as @blazephoenix/sdk executionCheck: no fill in the dry-run
    while the preview executes, or a preview above it at or past the hard line, is danger; a gap beyond
    your slippage is caution."""
    if x is None:
        return {"established": False, "verdict": "not established", "toleranceBps": tol,
                "note": "The dry-run was not read: the quote and the minimum come from the fast preview alone."}
    net = 0 if x.get("reverted") else x["net"]
    out = {"established": True, "previewNetOut": str(pv["netOut"]), "exactNetOut": str(net), "toleranceBps": tol}
    if net == 0:
        out["verdict"] = "danger" if pv["canExecute"] else "blocked"
        out["note"] = "The dry-run finds no fill for this request while the preview does: do not send."
        return out
    d = pv["netOut"] - net
    gap = abs(d) * 10_000 // net * (1 if d >= 0 else -1)   # truncated toward zero, as BigInt division
    out["gapBps"], out["samePath"] = gap, x["samePath"]
    # Thresholds compare the unrounded gap by cross-multiplication; only the reported gapBps is truncated.
    scaled = d * 10_000
    above, below = scaled > tol * net, scaled < -tol * net
    at_hard_line = scaled >= HARD_IMPACT_BPS * net   # inclusive, as for the price impact
    out["verdict"] = "danger" if at_hard_line else "caution" if above or below else "ok"
    out["note"] = ("The preview promises more than the dry-run pays: the minimum is set from the dry-run, so the swap reverts rather than under-deliver."
                   if above else
                   "The fast preview is conservative here (thin concentrated venue): execution pays more than it shows. The quote and the minimum use the dry-run."
                   if below else "The preview and the dry-run agree within your slippage.")
    if not x["samePath"]:
        out["note"] += " The dry-run priced a different path; the minimum stays on the preview."
    return out


def verify_swap(cid: int, tx: dict, *, token_in: str, token_out: str, amount_in: int, recipient: str,
                min_out: int, deadline: int | None = None, route=None, approval: dict | None = None,
                now: int | None = None) -> dict:
    """Pure check of unsigned Router calldata against what the user asked for. Raises calldata_mismatch."""
    c, bad = CHAINS[cid], []
    tin, tout, rcp = token_in.lower(), token_out.lower(), recipient.lower()
    if str(tx.get("to", "")).lower() != c["router"].lower():
        bad.append(f"to {tx.get('to')} is not the {c['name']} Router {c['router']}")
    if int(str(tx.get("value", "0")), 0) != 0:
        bad.append("value must be 0 for swapExactIn")

    def early(why):   # a refusal before the fields are read (selector, decoding) still names those already found
        return BPError("calldata_mismatch", "; ".join([why, *bad]), {"mismatches": [why, *bad]} if bad else None)
    try:
        data = _hex(tx.get("data", ""))
    except (BPError, ValueError):   # no 0x prefix, a non-hex character, an odd length: the input is not echoed
        raise early("data is not 0x-prefixed hex bytes") from None
    sfx = BUILDER_SUFFIX.get(cid, b"")
    tagged = bool(sfx) and data.endswith(sfx)
    if tagged:   # the exact suffix, at the end, removed once; what is left must decode strictly
        data = data[:-len(sfx)]
    if data[:4].hex() != SEL_SWAP:
        raise early(f"not swapExactIn calldata (selector {data[:4].hex()})")
    try:
        r, amt, mn, to, dl = abi_decode(SWAP_IN, data[4:])
    except BPError as e:
        raise early(f"calldata does not decode as swapExactIn: {e}") from None
    now = int(time.time()) if now is None else now
    if amt != amount_in:
        bad.append(f"amountIn {amt} != {amount_in}")
    if to != rcp:
        bad.append(f"recipient {to} != {rcp}")
    if int(to, 16) == 0:
        bad.append("recipient is the zero address: the output would be burned")
    if mn < max(min_out, 1):
        bad.append(f"userMinOut {mn} < required {max(min_out, 1)}")
    if deadline is not None and dl != deadline:
        bad.append(f"deadline {dl} != {deadline}")
    if not now < dl <= now + MAX_DEADLINE_SEC:
        bad.append(f"deadline {dl} is not within the next {MAX_DEADLINE_SEC} s")
    if not route_consistent(r, tin, tout):
        bad.append("route does not connect tokenIn to tokenOut")
    if route is not None and r != route:
        bad.append("encoded route differs from the route your node returned")
    hooked = v4_hooks(r)
    for i, j, hook in hooked:
        if int(hook, 16) & HOOK_DELTA_FLAGS:
            bad.append(f"hop {i} leg {j}: V4 hook {hook} can return swap deltas, the Router refuses it (RouterE(9))")
    if approval is not None and (str(approval.get("token", "")).lower() != tin
                                 or str(approval.get("spender", "")).lower() != c["router"].lower()
                                 or int(str(approval.get("amount", "0"))) != amount_in):
        bad.append("approval is not exactly amountIn of tokenIn to the Router")
    if bad:
        raise BPError("calldata_mismatch", "calldata refused, it does not execute what was asked: " + "; ".join(bad),
                      {"mismatches": bad})
    return {"ok": True, "function": "swapExactIn", "router": c["router"], "amountIn": str(amt),
            "userMinOut": str(mn), "recipient": to, "deadline": dl, "hops": len(r[0]),
            "checked": ["router address", "selector", "canonical encoding", "amountIn", "recipient",
                        "userMinOut", "deadline", "route connects tokenIn to tokenOut", "value",
                        "no V4 hook that can return swap deltas (hook address bits)"]
            + (["route equals your node's preview"] if route is not None else [])
            + (["Base Builder Code suffix (exact ERC-8021 bytes)"] if tagged else [])
            + (["exact approval"] if approval is not None else []),
            # The Router's second RouterE(9) reads the Hub (hookPaused); calldata alone cannot decide it.
            "notChecked": [f"hook admission: hop {i} leg {j} runs V4 hook {hook} in the swap; the Router refuses it "
                           "(RouterE(9)) while the Hub has it paused (revoked, or its code changed since it was "
                           "pinned), which is Hub state on your node, not in the calldata"
                           for i, j, hook in hooked if int(hook, 16) & HOOK_SWAP_FLAGS]}


# ---- quote -------------------------------------------------------------------------------------

def _same_chain(v, cid: int) -> bool:
    """A chain id from an answer is the same chain only as an int: True or 1.0 compare equal to 1 and are refused."""
    return type(v) is int and v == cid


def _round(cid: int, url: str, tin: str, tout: str, amt: int, min_out: int, recipient, slip: int,
           x=None, block: str = "latest"):
    c = CHAINS[cid]
    q = {"chain": cid, "in": tin, "out": tout, "amountIn": amt, "userMinOut": min_out, "version": 1,
         "slippageBps": slip}
    if recipient:
        q["recipient"] = recipient
    prep = _http(f"{API}/api/quote/prepare?{urllib.parse.urlencode(q)}")
    if not prep.get("ok"):
        raise BPError(prep.get("code", "prepare_failed"), str(prep.get("error", "prepare failed"))[:300])
    req = prep.get("request") or {}
    call = prep.get("call") or {}
    data = "0x" + SEL_PREVIEW + _enc(["address", "address", "uint256", "uint256"], [tin, tout, amt, min_out]).hex()
    want = {"chainId": cid, "tokenIn": tin, "tokenOut": tout, "amountIn": str(amt), "userMinOut": str(min_out)}
    got = {k: (str(req.get(k, "")).lower() if k.startswith("token") else req.get(k) if k == "chainId" else str(req.get(k)))
           for k in want}
    if (got != want or not _same_chain(req.get("chainId"), cid)
            or str(call.get("to", "")).lower() != c["quoter"].lower() or call.get("data") != data
            or str((prep.get("contracts") or {}).get("router", "")).lower() != c["router"].lower()):
        raise BPError("prepare_mismatch", "prepare does not match the pinned Quoter/Router and your request: refused")
    raw = rpc(url, "eth_call", [{"to": c["quoter"], "data": data}, block])
    pv_t, _fallback, _has = abi_decode(PREVIEW_OUT, _hex(raw), strict=False)
    pv = dict(zip(PV_FIELDS, pv_t))
    # The dry-run goes to the decode only when it priced the preview's path (or found no fill):
    # the decode then sets the quote and raises the minimum from it, as this plugin expects.
    send = x is not None and (x.get("reverted") or same_path(x["route"], pv["route"]))
    if x is not None and not x.get("reverted"):
        x["samePath"] = same_path(x["route"], pv["route"])
    body = {"request": req, "result": raw}
    if send:
        body["exactResult"] = "0x" if x.get("reverted") else x["raw"]
    dec = _http(f"{API}/api/quote/decode", body)
    if not dec.get("ok"):
        raise BPError(dec.get("code", "decode_failed"), str(dec.get("error", "decode failed"))[:300])
    want = x["net"] if send and not x.get("reverted") else pv["netOut"]
    if (str(dec.get("amountOut")) != str(want) or str(dec.get("grossAmountOut")) != str(pv["grossOut"])
            or str(dec.get("tokenIn", "")).lower() != tin or str(dec.get("tokenOut", "")).lower() != tout):
        raise BPError("decode_mismatch", "the hosted decode disagrees with the result your node returned: refused")
    return req, pv, dec


def quote(chain, token_in: str, token_out: str, amount_in, recipient: str | None = None,
          min_out=None, slippage_bps: int = 50) -> dict:
    cid = resolve_chain(chain)
    tin, tout, amt = resolve_token(cid, token_in), resolve_token(cid, token_out), _uint(amount_in, "amount_in")
    rcp = _addr(recipient, "recipient") if recipient else None
    if type(slippage_bps) is not int:
        raise BPError("bad_request", "slippage_bps must be an integer (basis points), not a string, bool or float")
    slip = slippage_bps
    if not 0 <= slip <= 5000:
        raise BPError("bad_request", "slippage_bps must be 0-5000")
    mn = _uint(min_out, "min_out") if min_out not in (None, "") else None
    url = rpc_url(cid)
    if int(rpc(url, "eth_chainId", []), 16) != cid:
        raise BPError("rpc_wrong_chain", f"your RPC for {CHAINS[cid]['name']} serves another chain")
    _n, block = _snapshot(url, "latest")   # preview and dry-run read the same block, pinned by hash (EIP-1898)
    x = read_exact(cid, url, tin, tout, amt, block)
    req, pv, dec = _round(cid, url, tin, tout, amt, mn or 1, rcp, slip, x, block)
    exact_net = x["net"] if x and not x.get("reverted") and x["samePath"] else None
    verify_min = mn
    if rcp and mn is None and pv["canExecute"]:
        # The preview-based minimum keeps the node's canExecute meaningful (the Quoter sets it as
        # netOut >= minimum); the decode raises the signed minimum to the dry-run net less slippage.
        mn = max(pv["netOut"] - pv["netOut"] * slip // 10_000, 1)   # same rounding as the SDK minOutFor
        req, pv, dec = _round(cid, url, tin, tout, amt, mn, rcp, slip, x, block)
        exact_net = x["net"] if x and not x.get("reverted") and x["samePath"] else None
        if exact_net is not None:
            # The signed minimum is the dry-run net less slippage, even when it is below the preview-based
            # one: the preview call above keeps the preview-based minimum (canExecute), the decode gets this.
            # Above it, the decode already raises the signed minimum to this (the quote net less slippage);
            # sent as userMinOut it could exceed the preview net and turn the node's canExecute false.
            verify_min = max(exact_net - exact_net * slip // 10_000, 1)
            if verify_min < mn:
                req, _pv, dec = _round(cid, url, tin, tout, amt, verify_min, rcp, slip, x, block)
                if _pv["route"] != pv["route"]:
                    raise BPError("decode_mismatch", "your node's route changed between the two reads: refused")
        else:
            verify_min = mn
    xc = execution_check(pv, x, slip)
    impact = phoenix_check(pv, tin, tout)
    xv = xc["verdict"] if xc["established"] else "ok"
    local = impact if impact == "blocked" else max(impact, xv, key=RANK.get)
    out = {
        "chain": CHAINS[cid]["name"], "chainId": cid, "tokenIn": tin, "tokenOut": tout, "amountIn": str(amt),
        "amountOut": str(pv["netOut"] if exact_net is None else exact_net),
        "amountOutBasis": "preview" if exact_net is None else "exact",
        "previewNetOut": str(pv["netOut"]), "grossOut": str(pv["grossOut"]), "protocolFee": str(pv["protocolFee"]),
        "ironFloor": str(pv["ironFloor"]), "effectiveMinOut": str(pv["effectiveMinOut"]),
        "impactBps": pv["route"][4], "hops": pv["hops"], "legs": pv["legs"], "canExecute": pv["canExecute"],
        "phoenixCheck": {"verdict": local, "impactVerdict": impact, "execution": xc, "hostedVerdict": (dec.get("checks") or {}).get("verdict"),
                         "agree": local == (dec.get("checks") or {}).get("verdict")},
        "measuredOn": f"your RPC (BLAZEPHOENIX_RPC_{CHAINS[cid]['key']}), Quoter {CHAINS[cid]['quoter']}",
    }
    if dec.get("tx") and not pv["canExecute"]:
        # Your node measured this route as not executable: its answer outranks the hosted decode.
        out["txError"] = {"code": "not_executable",
                          "message": "your node says this route cannot execute now: no transaction is returned"}
    elif xc["verdict"] in ("danger", "blocked"):
        # The dry-run on your node contradicts the preview: no transaction, whatever the decode says.
        out["txError"] = {"code": "execution_mismatch", "message": xc["note"] + " No transaction is returned."}
    elif dec.get("tx"):
        out["verification"] = verify_swap(cid, dec["tx"], token_in=tin, token_out=tout, amount_in=amt,
                                          recipient=rcp, min_out=verify_min, deadline=int(req["deadline"]),
                                          route=pv["route"], approval=dec.get("approval"))
        # Only the fields verify_swap checked leave here: gas, fees, nonce or sender from the hosted
        # decode are never read, so they are not passed on (your wallet sets gas and fees).
        ap = dec.get("approval")
        out["approval"] = {k: ap[k] for k in ("token", "spender", "amount")} if ap is not None else None
        out["unsignedTx"] = {"to": dec["tx"]["to"], "data": dec["tx"]["data"], "value": dec["tx"].get("value", "0"),
                             "chainId": cid}
        out["note"] = "Unsigned. Review it, then sign in your own wallet; this plugin never signs or sends."
    elif dec.get("txError"):
        out["txError"] = dec["txError"]
    return out


def chains() -> list:
    from agent.secret_scope import get_secret
    return [{"chain": c["name"], "chainId": cid, "rpcEnv": f"BLAZEPHOENIX_RPC_{c['key']}",
             "rpcConfigured": bool((get_secret(f"BLAZEPHOENIX_RPC_{c['key']}") or "").strip()),
             "router": c["router"], "quoter": c["quoter"], "tokens": c["tokens"], "protocolVersion": "1.0.0"}
            for cid, c in CHAINS.items()]


# ---- USD value ---------------------------------------------------------------------------------
# What amount_in of a token is worth in the chain's dollar token, measured only with the pinned
# Quoter (previewPlan) through Multicall3 on YOUR node, every via in one eth_call at one block.
# The dollar token (USDC; USDG on Robinhood Chain) is treated as exactly 1 USD.

MULTICALL3 = "0xcA11bde05977b3631167028862bE2a173976CA11"
SEL_PLAN = "49d5f197"       # previewPlan(address,address,uint256)
SEL_AGG3 = "82ad56cb"       # aggregate3((address,bool,bytes)[])
SEL_BLOCK = "42cbb15c"      # getBlockNumber()
SEL_DECIMALS = "313ce567"   # decimals()
# On Arbitrum and Robinhood Chain (Orbit) block.number, so Multicall3.getBlockNumber, is the L1 block;
# ArbSys(0x64).arbBlockNumber() is the block the RPC tags count (measured 11-20). Read the block there.
ARBSYS = "0x0000000000000000000000000000000000000064"
SEL_ARB_BLOCK = "a3b1b31d"  # arbBlockNumber()
ARBSYS_BLOCK_CHAINS = (42161, 4663)
SEL_ERROR = "08c379a0"      # Error(string)
# Revert data named the way worker/usd.ts names it (viem decodeErrorResult over BLAZE_ERRORS_ABI): selector -> (name, types)
USD_ERRORS = {SEL_ERROR: ("Error", ["string"]), "4e487b71": ("Panic", ["uint256"]),
              "cfcad14c": ("GateQuoteCall", ["uint256"]), "c85d7a0e": ("InputProbe", ["bool"]),
              "3940bcb0": ("QuoteDeltas", ["int256", "int256"]), "765afc20": ("QuoterE", ["uint16"]),
              "3d0ccdde": ("SolverE", ["uint16"]), "9a3fb915": ("HubE", ["uint16"]), "62b0a386": ("RouterE", ["uint16"])}
AGG3_IN = [(["address", "bool", "bytes"],)]
AGG3_OUT = [(["bool", "bytes"],)]
MAX_VIAS = 8                # direct included; every via has at most 2 hops of tokens (T -> X -> dollar)
MAX_USD_AMOUNT = (1 << 128) - 1
SNAPSHOT_TRIES = 2          # a block hash lost to a reorg restarts route discovery once on a new block, then not measured
NOT_MEASURED = "not measured"
USD_BASIS = ("Each via is the netOut the Quoter reports for A in one block: after the 0.28% fee, including price impact; "
             "an X -> dollar leg is priced at refX and scaled linearly. The value is the minimum over measured vias; "
             "the dollar token counts as 1 USD.")   # worker/usd.ts USD_BASIS, verbatim
USD_PROBE_DIVISOR = 10_000  # the marginal price ladder, the SDK's numbers (usd.ts): the probe is 1/10_000 of a whole token,
USD_LADDER_STEP = 1_000     # each rung multiplies it by STEP, and a rung that reads at least STEP dollar base units is final
USD_LADDER_RUNGS = 4        # (its rounding is then at most 1/STEP of the value, the factor one rung adds)


def usd_reference_sizes(dt, amt: int) -> list:
    """SDK usdReferenceSizes: 10**dt * STEP**r // PROBE_DIVISOR for r < RUNGS (multiplied before dividing), each
    capped at amt, so the reference is never larger than the amount; a size that rounds to 0 is skipped and a
    duplicate after the cap ends the ladder."""
    if not isinstance(dt, int) or not 0 <= dt <= 255:
        return []
    out = []
    for r in range(USD_LADDER_RUNGS):
        raw = 10**dt * USD_LADDER_STEP**r // USD_PROBE_DIVISOR
        if raw <= 0:
            continue
        size = min(raw, amt)
        if out and out[-1] == size:
            break
        out.append(size)
        if size == amt:
            break
    return out


def _reference(tok: str, amt: int, dt, rungs: list) -> dict:
    """SDK referenceOf: each rung is the minimum over its measured vias; the chosen rung is the first that read at
    least USD_LADDER_STEP, else the highest that measured. Readings at other sizes give no marginal price."""
    rows = []
    for size, vias in rungs:
        got = [int(v["usd"]) for v in vias if v["status"] == "measured"]
        rows.append({"amountIn": str(size), "usdValue": str(min(got)) if got else None, "vias": vias})

    def no(why):
        return {"rungs": rows, "chosen": None, "final": False, "reason": why}
    if dt is None:
        return no("the token's decimals() failed: no reference size")
    want = usd_reference_sizes(dt, amt)
    if not want:
        return no("no reference size for these decimals")
    if [s for s, _ in rungs] != want:
        return no("the reference readings are not the reference sizes for these decimals")
    for size, vias in rungs:   # every leg read at the rung size must be at the rung size, from the token
        for v in vias:
            if not v["legs"] or v["legs"][0]["amountIn"] != str(size) or v["legs"][0]["tokenIn"].lower() != tok:
                return no("a reference via is not read at its rung size")
    fin = next((i for i, g in enumerate(rows) if g["usdValue"] is not None and int(g["usdValue"]) >= USD_LADDER_STEP), None)
    if fin is not None:
        return {"rungs": rows, "chosen": fin, "final": True}
    for i in range(len(rows) - 1, -1, -1):
        if rows[i]["usdValue"] is not None:
            return {"rungs": rows, "chosen": i, "final": False}
    return no("no reference rung measured")


def _marginal_at(amt: int, dt: int, dd, usd, size: int, ref_usd: int) -> dict:
    """amt at the price of `ref_usd` dollar base units for `size` token base units; impact = 1 - usd / that, exact."""
    out = {}
    if dd is not None:
        e18 = ref_usd * 10 ** (dt + 18) // (size * 10 ** dd)
        if e18:
            out["marginalUnitPrice"] = format_units(e18, 18)
    mv = amt * ref_usd // size
    if mv:
        out["marginalUsdValue"] = str(mv)
        if dd is not None:
            out["marginalUsd"] = format_units(mv, dd)
    if usd is not None:   # truncated toward zero, as the SDK's bigint division; never // (floor) nor float /
        out["impactBps"] = int(Fraction((amt * ref_usd - usd * size) * 10_000, amt * ref_usd))
    return out


def usd_marginal(tok: str, amt: int, dt, dd, usd, rungs: list) -> dict:
    """The marginal price of the token, read from the reference ladder `rungs` [(size, vias)], and what it says of amt.
    Pure (no RPC): the same readings give the same fields as the SDK's usdFromVias (tests/fixtures parity vector)."""
    reference = _reference(tok, amt, dt, rungs)
    out = {"marginalUnitPrice": NOT_MEASURED, "marginalUsdValue": None, "marginalUsd": NOT_MEASURED,
           "impactBps": None, "reference": reference}
    if reference["chosen"] is None:
        return out
    g = reference["rungs"][reference["chosen"]]
    size, ref_usd = int(g["amountIn"]), int(g["usdValue"])
    return {**out, **_marginal_at(amt, dt, dd, usd, size, ref_usd)}


def dollar_token(cid: int) -> tuple:
    t = CHAINS[cid]["tokens"]
    sym = "USDC" if "USDC" in t else "USDG"
    return sym, t[sym].lower()


def format_units(v: int, decimals: int) -> str:
    """viem formatUnits: integer part, then the fraction without trailing zeros."""
    s = str(abs(v)).rjust(decimals, "0")
    i, f = s[:len(s) - decimals], s[len(s) - decimals:].rstrip("0")
    return ("-" if v < 0 else "") + (i or "0") + ("." + f if f else "")


def _call3(target: str, sel: str, types=(), args=()) -> list:
    return [target, True, "0x" + sel + _enc(list(types), list(args)).hex()]


def _plan_call(cid: int, a: str, b: str, amt: int) -> list:
    return _call3(CHAINS[cid]["quoter"], SEL_PLAN, ["address", "address", "uint256"], [a, b, amt])


def aggregate3_data(calls: list) -> str:
    return "0x" + SEL_AGG3 + _enc(AGG3_IN, [calls]).hex()


PIN_LOST = "your RPC stopped serving the block the probe is pinned to"


class _SnapshotGone(Exception):
    """The node no longer serves the pinned block hash (a reorg), or takes no EIP-1898 blockHash at all."""


def _snapshot(url: str, tag: str) -> tuple:
    """The block both aggregates read, from YOUR node: (number, EIP-1898 pin by hash). A pin by number would read
    the block that replaced it after a reorg at the same height, and the height check would still pass."""
    h = rpc(url, "eth_getBlockByNumber", [tag, False])
    num, bh = (h.get("number"), h.get("hash")) if isinstance(h, dict) else (None, None)
    if not (isinstance(num, str) and re.fullmatch(r"0x[0-9a-fA-F]+", num) and isinstance(bh, str) and len(bh) == 66
            and bh.startswith("0x") and all(c in "0123456789abcdefABCDEF" for c in bh[2:])):
        raise BPError("rpc_error", "your RPC returned no block header to pin the measurement to")
    return int(num, 16), {"blockHash": bh.lower(), "requireCanonical": True}


def _multicall(url: str, calls: list, tag) -> list:
    try:
        raw = rpc(url, "eth_call", [{"to": MULTICALL3, "data": aggregate3_data(calls)}, tag])
    except BPError:
        if isinstance(tag, dict):   # the hash is gone or not understood: never fall back to a number
            raise _SnapshotGone() from None
        raise
    try:
        (res,) = abi_decode(AGG3_OUT, _hex(raw))
    except BPError as e:
        raise BPError("rpc_error", f"the Multicall3 answer from your RPC does not decode ({e})") from None
    if len(res) != len(calls):
        raise BPError("rpc_error", "the Multicall3 answer has the wrong number of results")
    return res


def _revert_reason(ret: str) -> str:
    """'call reverted (no reason)', 'call reverted: Name(args)' or 'call reverted (0xselector)', as worker/usd.ts."""
    b = _hex(ret)
    if not b:
        return "call reverted (no reason)"
    name, types = USD_ERRORS.get(b[:4].hex(), (None, []))
    if name:
        try:
            args = abi_decode(["bytes" if t == "string" else t for t in types], b[4:], strict=False)
            words = [bytes.fromhex(a[2:]).decode("utf-8", "replace") if t == "string"   # whole: cut after the scrub
                     else str(a).lower() if t == "bool" else str(a) for t, a in zip(types, args)]
            return f"call reverted: {name}({', '.join(words)})"
        except BPError:
            pass
    return f"call reverted (0x{b[:4].hex()})"


REVERT_TEXT = 200   # characters of a revert string an answer keeps, counted after the scrub
_ERROR_HEAD = "call reverted: Error("


def _capped(reason: str) -> str:
    """A scrubbed revert reason with its string cut to REVERT_TEXT characters; the whole reason cut to the
    same length when the scrub took a word of the frame."""
    if reason.startswith(_ERROR_HEAD) and reason.endswith(")"):
        return f"{_ERROR_HEAD}{reason[len(_ERROR_HEAD):-1][:REVERT_TEXT]})"
    return reason[:len(_ERROR_HEAD) + REVERT_TEXT + 1]


def _preview(r, tin: str, tout: str, amt: int) -> tuple:
    """(preview, None) for a usable previewPlan answer of the leg tin -> tout for amt, else (None, reason).
    Absent is not zero."""
    ok, ret = r
    if not ok:
        return None, _revert_reason(ret)
    try:
        pv = dict(zip(PV_FIELDS, abi_decode(PREVIEW_OUT, _hex(ret), strict=False)[0]))
    except BPError:
        return None, "undecodable Quoter result"
    if not pv["route"][0]:
        return None, "empty route"
    if not route_consistent(pv["route"], tin, tout):
        return None, "route does not connect the leg tokens"
    h0 = pv["route"][0][0]   # Blaze-Phoenix-API worker/codec.ts overspends: the first hop, or its legs, above the leg amount
    if h0[2] > amt or sum(leg[7] for leg in h0[4]) > amt:
        return None, "route spends more than the leg amount"
    if pv["netOut"] == 0:
        return None, "netOut is 0"
    return pv, None


def _uint_result(r, types) -> int | None:
    ok, ret = r
    if not ok:
        return None
    try:
        return abi_decode(types, _hex(ret))[0]
    except BPError:
        return None


def _vias_from(results: list, specs: list) -> tuple:
    """Turn the Multicall3 results of each via's legs into via objects; also return the direct preview."""
    vias, k, direct = [], 0, None
    for path, legs in specs:
        pvs = []
        for a, b, amt in legs:
            pvs.append(_preview(results[k], a, b, amt))
            k += 1
        via = {"path": path, "legs": [{"tokenIn": a, "tokenOut": b, "amountIn": str(amt),
                                       **({"out": str(pv["netOut"])} if pv else {})}
                                      for (a, b, amt), (pv, _) in zip(legs, pvs)]}
        if len(legs) == 1:
            direct = pvs[0][0]
        bad = [why for pv, why in pvs if pv is None]
        if len(legs) > 1:   # a two-leg via names its refX, measured or not
            via["scaledFrom"] = str(legs[1][2])
        if bad:
            via.update(status=NOT_MEASURED, reason=bad[0])   # the first leg that failed
        else:
            if len(legs) == 1:
                usd = pvs[0][0]["netOut"]
            else:
                ref = legs[1][2]
                usd = pvs[0][0]["netOut"] * pvs[1][0]["netOut"] // ref
            if usd == 0:
                via.update(status=NOT_MEASURED, reason="scaled value is 0")
            else:
                via.update(status="measured", usd=str(usd))
        vias.append(via)
    return vias, direct


def _route_tokens(pv, skip: set) -> list:
    """Tokens the direct route touches, in route order, each with the amount of it the route moves."""
    out = []
    for hop in pv["route"][0]:
        for t in (hop[0], hop[1]):
            if t not in skip:
                skip.add(t)
                ref = next((h[2] for h in pv["route"][0] if h[0] == t), 0)
                if 0 < ref <= MAX_USD_AMOUNT:   # a refX above the Router cap is no via
                    out.append((t, ref))
    return out


def _block_call(cid: int) -> list:
    return _call3(ARBSYS, SEL_ARB_BLOCK) if cid in ARBSYS_BLOCK_CHAINS else _call3(MULTICALL3, SEL_BLOCK)


def _block_of(r, pin) -> int:
    n = _uint_result(r, ["uint256"])
    if n is None or (pin is not None and n != pin):
        raise BPError("rpc_error", "your RPC did not answer at the requested block")
    return n


def _measure(cid: int, tok: str, dol: str, weth: str, amt: int, n: int, at: dict, call, ladder=True):
    """Every aggregate of one measurement at the block hash `at` (number n). The dollar token: its decimals;
    else (token decimals, dollar decimals, vias). Raises _SnapshotGone when the node stops serving that hash."""
    if tok == dol:   # the dollar token itself: 1 USD per unit; block and decimals still read on-chain
        res = call([_block_call(cid), _call3(dol, SEL_DECIMALS)], at)
        _block_of(res[0], n)
        return _uint_result(res[1], ["uint8"])
    specs = [([tok, dol], [(tok, dol, amt)])]
    if tok != weth:
        specs.append(([tok, weth, dol], [(tok, weth, amt), (weth, dol, 10**18)]))
    base = list(specs)   # what a reference rung reads at its size: direct, and via WETH reusing the 1 WETH leg

    def calls(sp):
        return [_plan_call(cid, a, b, x) for _, legs in sp for a, b, x in legs]

    head = [_block_call(cid), _call3(tok, SEL_DECIMALS), _call3(dol, SEL_DECIMALS)]
    res = call(head + calls(specs), at)
    _block_of(res[0], n)
    dt, dd = _uint_result(res[1], ["uint8"]), _uint_result(res[2], ["uint8"])
    vias, direct = _vias_from(res[3:], specs)
    found = _route_tokens(direct, {tok, dol, weth})[:MAX_VIAS - len(specs)] if direct else []
    sizes = usd_reference_sizes(dt, amt) if dt is not None and ladder else []   # find_token's depth: no ladder
    rungs = []
    if found or sizes:   # every via again, and the reference ladder, in ONE eth_call pinned at the same block HASH
        specs += [([tok, x, dol], [(tok, x, amt), (x, dol, ref)]) for x, ref in found]
        lad = [(a, b, s) for s in sizes for _, legs in base for a, b, _ in legs[:1]]
        res2 = call([_block_call(cid), *calls(specs), *[_plan_call(cid, a, b, s) for a, b, s in lad]], at)
        if _uint_result(res2[0], ["uint256"]) != n:
            raise BPError("rpc_error", "your RPC did not honour the block pin of the second request")
        vias, _ = _vias_from(res2[1:], specs)
        rr = res2[1 + len(calls(specs)):]
        for j, s in enumerate(sizes):
            sp = [(path, [(legs[0][0], legs[0][1], s), *legs[1:]]) for path, legs in base]
            got = [rr[j * len(base)]]
            if len(base) == 2:   # token -> WETH at the rung size; WETH -> dollar is the main read's (same block)
                got += [rr[j * len(base) + 1], res2[3]]
            rungs.append((s, _vias_from(got, sp)[0]))
    return dt, dd, vias, rungs


def usd_value(chain, token: str, amount_in, block=None, *, ladder=True, pinned=None) -> dict:
    # pinned: (number, EIP-1898 pin) of a block the caller already read (find_token). Every read runs in that block
    # hash, never on a new snapshot: a node that lost it raises PIN_LOST.
    cid = resolve_chain(chain)
    weth = CHAINS[cid]["tokens"]["WETH"].lower()
    tok = weth if str(token).strip().upper() == "ETH" else resolve_token(cid, token)
    amt = _uint(amount_in, "amount_in")
    if amt > MAX_USD_AMOUNT:
        raise BPError("bad_request", "amount_in: must be at most 2^128 - 1 (the Router cap)")
    pin = _uint(block, "block") if block not in (None, "") else None
    sym, dol = dollar_token(cid)
    out = {"chainId": cid, "version": 1, "label": f"USD (via {sym})", "dollarToken": dol,
           "dollarDecimals": None, "token": tok, "amountIn": str(amt), "tokenDecimals": None,
           "blockNumber": None, "usdValue": None, "usd": NOT_MEASURED, "unitPrice": NOT_MEASURED,
           "marginalUnitPrice": NOT_MEASURED, "marginalUsdValue": None, "marginalUsd": NOT_MEASURED, "impactBps": None,
           "reference": None, "vias": [], "spread": None, "rpc": {"requests": 0}, "basis": USD_BASIS}
    url = rpc_url(cid)
    if int(rpc(url, "eth_chainId", []), 16) != cid:
        raise BPError("rpc_wrong_chain", f"your RPC for {CHAINS[cid]['name']} serves another chain")
    tag = "latest" if pin is None else hex(pin)
    sent = [0]

    def call(calls, at):
        sent[0] += 1
        return _multicall(url, calls, at)

    for _ in range(SNAPSHOT_TRIES):
        n, at = _snapshot(url, tag) if pinned is None else pinned
        if pin is not None and n != pin:
            raise BPError("rpc_error", "your RPC did not answer at the requested block")
        try:
            got = _measure(cid, tok, dol, weth, amt, n, at, call, ladder)
        except _SnapshotGone:
            if pinned is not None:
                raise BPError("rpc_error", PIN_LOST) from None
            continue    # restart discovery on a new snapshot; never reuse candidates from the lost one
        break
    else:
        out["rpc"] = {"requests": sent[0]}
        return out      # no block hash held for both aggregates: not measured, never a value
    if tok == dol:
        dd = got
        out.update(blockNumber=str(n), tokenDecimals=dd, dollarDecimals=dd, usdValue=str(amt), rpc={"requests": sent[0]},
                   vias=[{"path": [dol], "status": "identity", "usd": str(amt), "legs": []}])
        if dd is not None:
            out.update(usd=format_units(amt, dd), unitPrice=format_units(amt * 10 ** (dd + 18) // (amt * 10 ** dd), 18))
        out.update(_marginal_at(amt, dd, dd, amt, amt, amt))   # identity: 1 USD per unit, no impact, no ladder read
        return out
    dt, dd, vias, rungs = got
    for v in vias + [v for _, rv in rungs for v in rv]:   # a revert text is bytes from your node: the same question as rpc() asks of its error text,
        # on the whole text: a cut first can leave the key less its last characters, which no piece matches
        if "reason" in v:
            clean = _scrub(v["reason"], url)
            v["reason"] = _capped(clean) if clean is not None else "call reverted (text withheld: it could carry your RPC key)"
    measured = [int(v["usd"]) for v in vias if v["status"] == "measured"]
    out.update(blockNumber=str(n), tokenDecimals=dt, dollarDecimals=dd, vias=vias, rpc={"requests": sent[0]})
    usd = None
    if measured:
        usd = min(measured)   # conservative: the least any via says the amount is worth
        out["usdValue"] = str(usd)
        if dd is not None:
            out["usd"] = format_units(usd, dd)
    out.update(usd_marginal(tok, amt, dt, dd, usd, rungs))
    out["unitPrice"] = out["marginalUnitPrice"]   # the marginal price, no longer usdValue / amountIn (the average)
    if len(measured) >= 2:
        lo, hi = min(measured), max(measured)
        out["spread"] = {"min": str(lo), "max": str(hi), "diff": str(hi - lo), "bps": str((hi - lo) * 10_000 // hi)}
    return out


# ---- find a token: proposals from a search, every fact about each one read on YOUR node ----------

SEL_SYMBOL = "95d89b41"     # symbol()
SEL_NAME = "06fdde03"       # name()
FIND_MAX = 10               # candidates measured; the rest are reported in omitted/omittedAddresses, never dropped
FIND_QUERY_MAX = 100
FIND_TEXT = 64              # characters kept of a symbol, name or source name, counted after the scrub
FIND_RUNGS = (1, 10**3, 10**6)   # whole tokens per depth rung (times 10**decimals)
FIND_ONCHAIN = ("onchain", "both")
FIND_STRIP = ("Cc", "Cf", "Cs", "Zl", "Zp")   # controls, format (bidi), surrogates, line/paragraph separators
FIND_NO_CHOICE = "none: these are proposals, never a pick; compare the addresses and choose one yourself"
FIND_LABEL = "deepest on your node"
FIND_WITHHELD = "(text withheld: it could carry your RPC key)"
FIND_QUERY_SEEN = ("your query (the chain and the text, nothing else) was sent to blazephoenix.xyz, which asks "
                   "CoinGecko and Dexscreener; the candidates are their proposals, each then read on your own node")
FIND_BASIS = ("Candidates are proposals of a search, never a pick. Each one is read on your node at one block: code, "
              "symbol, name, decimals. Depth is the largest USD value (usd_value: the minimum over its vias) of 1, "
              "1e3 and 1e6 whole tokens at that block. Liquidity and look-alike checks are not measured here.")
_FIND_NM = {"liquidity": "pool liquidity is not read by this plugin",
            "lookalike": "no look-alike detector in this plugin: compare the address yourself"}


def _find_text(s, cap: int):
    """Text from a token or a source, safe to show: controls, format (bidi) and separators out, every piece
    of a configured RPC URL out (_redact; withheld when it cannot be done safely), any URL left keeps only its
    scheme, and only then cut: a cut first can leave a key less its last characters, which no piece matches."""
    if not isinstance(s, str):
        return None
    s = "".join(c for c in s if unicodedata.category(c) not in FIND_STRIP)
    s = _redact(s, _secrets())
    return FIND_WITHHELD if s is None else _URL.sub("://[redacted]", s)[:cap]


def _find_addr(a) -> str:
    try:
        return _addr(a, "address")
    except (BPError, ValueError):
        raise BPError("source_mismatch", "the search answered an address that is not a 0x address") from None


def _find_api(cid: int, query: str) -> dict:
    """GET /api/token/find on blazephoenix.xyz: only the chain and the query leave this machine, never the RPC."""
    r = _http(f"{API}/api/token/find?" + urllib.parse.urlencode({"chain": cid, "query": query}))
    if not isinstance(r, dict) or r.get("ok") is not True:
        err = _find_text(r.get("error"), REVERT_TEXT) if isinstance(r, dict) else None
        raise BPError("source_error", "blazephoenix.xyz did not answer the search" + (f": {err}" if err else ""))
    if not _same_chain(r.get("chainId"), cid):
        raise BPError("source_mismatch", "the search answered for another chain")
    cands, seen = [], set()
    for c in r.get("candidates") if isinstance(r.get("candidates"), list) else []:
        a = _find_addr(c.get("address") if isinstance(c, dict) else None)
        if not _same_chain(c.get("chainId"), cid):
            raise BPError("source_mismatch", "the search proposed a token on another chain")
        if a in seen:
            raise BPError("source_mismatch", "the search proposed the same address twice")
        seen.add(a)
        src = c.get("sources") if isinstance(c.get("sources"), list) else []
        cands.append({"address": a, "sources": [_find_text(s, FIND_TEXT) for s in src if isinstance(s, str)]})
    om = r.get("omitted")
    oa = r.get("omittedAddresses") if isinstance(r.get("omittedAddresses"), list) else []
    nm = None if "omittedNotMeasured" not in r else r["omittedNotMeasured"]
    sources = [{"name": _find_text(s.get("name"), FIND_TEXT), "ok": s.get("ok") is True,
                **({"error": _find_text(s["error"], REVERT_TEXT)} if isinstance(s.get("error"), str) else {})}
               for s in (r.get("sources") if isinstance(r.get("sources"), list) else []) if isinstance(s, dict)]
    failed = [_find_text(s, FIND_TEXT) for s in r.get("failedSources") or [] if isinstance(s, str)]
    return {"candidates": cands, "omitted": om if isinstance(om, int) and not isinstance(om, bool) and om >= 0 else len(oa),
            "omittedAddresses": [_find_addr(a) for a in oa],
            "omittedNotMeasured": None if nm is None else [_find_addr(a) for a in (nm if isinstance(nm, list) else [])],
            "sources": sources, "failed": failed}


def _find_string(r):
    """A string return of symbol()/name(), or None: a bytes32 return or anything that does not decode."""
    ok, ret = r
    if not ok:
        return None
    try:
        (b,) = abi_decode(["bytes"], _hex(ret))
        return bytes.fromhex(b[2:]).decode("utf-8")
    except (BPError, ValueError):
        return None


def _find_depth(cid: int, tok: str, d, n: int, at: dict) -> dict:
    out = {"status": NOT_MEASURED, "usdValue": None, "usd": NOT_MEASURED, "blockNumber": str(n), "rungs": []}
    if tok == dollar_token(cid)[1]:
        return {**out, "reason": "the dollar token itself: 1 USD per unit by definition, not a depth"}
    if d is None:
        return {**out, "reason": "decimals() did not answer at this block: no amount to measure"}
    best = None
    for k in FIND_RUNGS:
        amt = 10**d * k
        try:
            # a depth is the usdValue (no marginal read), in the block of the metadata and code, by its hash
            v = usd_value(cid, tok, str(amt), ladder=False, pinned=(n, at))
            got, usd, why = v["usdValue"], v["usd"], None if v["usdValue"] is not None else "no via measured at this block"
        except BPError as e:
            got, usd, why = None, NOT_MEASURED, str(e)
        out["rungs"].append({"amountIn": str(amt), "status": NOT_MEASURED if got is None else "measured",
                             "usdValue": got, "usd": usd, **({"reason": _find_text(why, REVERT_TEXT)} if why else {})})
        if got is not None and (best is None or int(got) > int(best[0])):
            best = (got, usd)
    if best is None:
        return {**out, "reason": "no rung measured at this block"}
    return {**out, "status": "measured", "usdValue": best[0], "usd": best[1]}


def find_token(chain, query, sources="onchain") -> dict:
    """Candidates for a token name or symbol. sources="onchain" (the default) is not available here; "centralized"
    asks blazephoenix.xyz (CoinGecko, Dexscreener) for proposals, then reads each one on YOUR node at one block."""
    cid = resolve_chain(chain)
    q = query.strip() if isinstance(query, str) else ""
    if not 0 < len(q) <= FIND_QUERY_MAX:
        raise BPError("bad_request", f"query: a token name or symbol, 1 to {FIND_QUERY_MAX} characters")
    src = str(sources if sources is not None else "onchain").strip().lower()
    if src in FIND_ONCHAIN:
        raise BPError("onchain_discovery_unavailable",
                      "on-chain discovery is not available in this plugin yet; sources=centralized asks blazephoenix.xyz "
                      "(which asks CoinGecko and Dexscreener) for proposals, each then read on your own node")
    if src != "centralized":
        raise BPError("bad_request", "sources: onchain or centralized")
    url = rpc_url(cid)
    if int(rpc(url, "eth_chainId", []), 16) != cid:
        raise BPError("rpc_wrong_chain", f"your RPC for {CHAINS[cid]['name']} serves another chain")
    api = _find_api(cid, q)
    shown, excess = api["candidates"][:FIND_MAX], [c["address"] for c in api["candidates"][FIND_MAX:]]
    oa, nm, omitted = excess + api["omittedAddresses"], api["omittedNotMeasured"], api["omitted"] + len(excess)
    if nm is not None:
        nm = excess + nm    # never read on your node: absence would read as a measurement
    n, at = _snapshot(url, "latest")
    try:
        meta = _multicall(url, [_call3(c["address"], s) for c in shown for s in (SEL_SYMBOL, SEL_NAME, SEL_DECIMALS)], at) \
            if shown else []
    except _SnapshotGone:
        raise BPError("rpc_error", PIN_LOST) from None
    found = []
    for i, c in enumerate(shown):
        a = c["address"]
        try:
            code = rpc(url, "eth_getCode", [a, at])
            has, why = isinstance(code, str) and code.lower() not in ("0x", "0x0", ""), None
        except BPError as e:
            has, why = None, _find_text(str(e), REVERT_TEXT)
        sym, nam, d = _find_string(meta[3 * i]), _find_string(meta[3 * i + 1]), _uint_result(meta[3 * i + 2], ["uint8"])
        if not has:
            depth = {"status": NOT_MEASURED, "usdValue": None, "usd": NOT_MEASURED, "blockNumber": str(n), "rungs": [],
                     "reason": why or "no contract code at this block"}
        else:
            depth = _find_depth(cid, a, d, n, at)
        found.append({"address": a, "chainId": cid, "sources": c["sources"], "symbol": _find_text(sym, FIND_TEXT),
                      "name": _find_text(nam, FIND_TEXT), "decimals": d, "blockNumber": str(n), "hasCode": has,
                      **({"codeError": why} if why else {}), "depth": depth,
                      **{k: {"status": NOT_MEASURED, "reason": v} for k, v in _FIND_NM.items()}})
    ranked = sorted(found, key=lambda c: (0, -int(c["depth"]["usdValue"])) if c["depth"]["status"] == "measured" else (1, 0))
    dm = [int(c["depth"]["usdValue"]) for c in ranked if c["depth"]["status"] == "measured"]
    for r, c in enumerate(ranked, 1):
        c["rank"] = r
    for c in ranked[:1]:
        if c["depth"]["status"] == "measured" and (len(dm) < 2 or dm[0] > dm[1]):
            c["label"] = FIND_LABEL
    warnings = [FIND_QUERY_SEEN] + [f"source {s} failed: its proposals are missing" for s in api["failed"]]
    if omitted:
        warnings.append(f"{omitted} more candidate(s) not shown: see omittedAddresses"
                        + (f" ({len(nm)} of them not measured by the source)" if nm else ""))
    return {"choice": FIND_NO_CHOICE, "candidateSource": "centralized", "warnings": warnings, "query": q,
            "chainId": cid, "candidates": ranked, "sources": api["sources"], "omitted": omitted, "omittedAddresses": oa,
            **({"omittedNotMeasured": nm} if nm is not None else {}), "basis": FIND_BASIS}


def _tp():
    # Imported on first use: the quote and verify paths never load it.
    try:
        from . import thirdparty
    except ImportError:
        import thirdparty
    return thirdparty


def third_party_signals(chain, address, *, fetch=None) -> dict:
    """Optional extra checks by independent teams (StockGuard NAV reference, Proof of Stock issuer list).

    Separate from quote() and verify_swap(): nothing here feeds a quote, a
    Phoenix Check verdict or calldata. Each provider failure is that signal's
    own status "unavailable"; this never fails because a provider did.
    """
    cid = resolve_chain(chain)
    tp = _tp()
    issuer = tp.proof_of_stock_issuer(cid, address, fetch=fetch)
    nav = tp.stockguard_nav(cid, address, fetch=fetch)
    return {
        "chainId": cid,
        "about": "Extra optional checks by independent teams; they never change the quote or the Phoenix Check.",
        "stockguard": nav,
        "proofofstock": issuer,
    }
