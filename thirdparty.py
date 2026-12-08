"""Optional third-party signals: extra checks run by independent teams.

Two read-only lookups, both optional and both outside the swap path:

- StockGuard (https://stockguard.dev): a read-only NAV reference for
  tokenized stocks on Base. It shows the gap between the token's DEX price and
  the published NAV, with no advice. This is the StockGuard web API, not an
  on-chain breaker.
- Proof of Stock (https://proofofstock.com): whether a token address is on the
  issuer's own list (Coinbase on Base, Robinhood on Robinhood Chain), or copies
  a listed token's symbol or name.

These signals never change a quote, a Phoenix Check verdict or any calldata.
Every provider failure (HTTP error, 429, 503, timeout, network, bad JSON,
redirect, oversized or short body, provider still busy with MAX_IN_FLIGHT
earlier requests) becomes the signal's own status "unavailable"; no function
here raises to its caller. Nothing is cached.

What leaves the machine: StockGuard gets a GET of its whole board (nothing
about the user); Proof of Stock gets only the chain name and the token address
in lowercase. Never a wallet, an amount, a side, an RPC URL or a key. One
header: a User-Agent naming BlazePhoenix (USER_AGENT), nothing about the user.

Every string a provider chose is shown without what a reader cannot see: the
characters in bp.FIND_STRIP, the same list as for the text a token chooses.
Stdlib only, besides that one list from bp.py.
"""

import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import unicodedata

try:   # bp never imports this module at load (bp._tp() does it on first use): no cycle
    from . import bp as _bp
except ImportError:
    import bp as _bp

LABEL = "Third-party data source"
NOTE = ("Third-party services are run by their own teams, not by BlazePhoenix. "
        "BlazePhoenix is not responsible for their data, availability or results.")

STOCKGUARD_BOARD = "https://stockguard.dev/api/board?client=blazephoenix"
POS_VERIFY = "https://proofofstock.com/verify"
USER_AGENT = "BlazePhoenix/1.1.0 (hermes)"  # version kept equal to plugin.yaml by the tests
DEFAULT_TIMEOUT_MS = 4000
MAX_BODY = 2_000_000
MAX_IN_FLIGHT = 2  # per provider: fetches whose worker thread has not exited yet

# One pool of slots per provider host, so a provider that keeps its workers busy never takes
# the other provider's slots. A slot is freed when its worker exits, not when the caller stops
# waiting. Any other host (a test's loopback server) shares the last pool.
_SLOTS = {"stockguard.dev": threading.BoundedSemaphore(MAX_IN_FLIGHT),
          "proofofstock.com": threading.BoundedSemaphore(MAX_IN_FLIGHT)}
_OTHER_SLOTS = threading.BoundedSemaphore(MAX_IN_FLIGHT)

_ADDR = re.compile(r"0x[0-9a-fA-F]{40}")
SG_CHAINS = frozenset({8453})
POS_CHAINS = {8453: "base", 4663: "robinhood"}
ISSUER_NAMES = {"base": "Coinbase", "robinhood": "Robinhood"}
STRONG_KINDS = frozenset({"registry_symbol", "issuer_name_suffix", "registry_name"})

FLAG_BASIS_UNVERIFIED = "NAV_BASIS_UNVERIFIED"
FLAG_THIN_LIQUIDITY = "THIN_DEX_LIQUIDITY_UNDER_50K"
FLAG_AFTER_HOURS = "US_AFTER_HOURS_OR_WEEKEND"
FLAG_NAV_STALE = "NAV_STALE_OVER_26H"

_MAX_MS = 253402300799999  # 9999-12-31T23:59:59.999Z, the last instant ISO 8601 can carry


# ---------------------------------------------------------------- transport

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is not followed: it surfaces as an HTTP 3xx, so "unavailable"."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_get(url, headers, timeout_s):
    """Default fetch: (url, headers, timeout_s) -> (status, body bytes).

    timeout_s bounds each socket wait and, between reads, the whole transfer: a body that
    drips stops at the deadline. A body shorter than its Content-Length is an error; a body
    with no Content-Length is read to the end of the stream. Both stop at MAX_BODY.
    """
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    deadline = time.monotonic() + timeout_s
    try:
        with _OPENER.open(req, timeout=timeout_s) as resp:
            status = resp.status
            expected = resp.length   # Content-Length, or None when absent, invalid or chunked
            buf = bytearray()
            while len(buf) <= MAX_BODY:
                if time.monotonic() > deadline:   # past the total deadline: stop, `with` closes the socket
                    raise TimeoutError("third-party transfer over the deadline")
                part = resp.read1(MAX_BODY + 1 - len(buf))
                if not part:
                    break
                buf += part
    except urllib.error.HTTPError as e:
        return e.code, b""
    body = bytes(buf)
    if len(body) > MAX_BODY:
        raise ValueError("third-party body over the size cap")
    if expected is not None and len(body) < expected:
        raise ValueError("third-party body shorter than its Content-Length")
    return status, body


def _within(fetch, url, timeout_ms):
    """Run fetch on a daemon thread; give up after timeout_ms.

    At most MAX_IN_FLIGHT workers per provider: with none free, fail at once (no wait).
    """
    box = {}
    timeout_s = timeout_ms / 1000.0
    slots = _SLOTS.get(urllib.parse.urlsplit(url).hostname, _OTHER_SLOTS)
    if not slots.acquire(blocking=False):
        raise TimeoutError("third-party provider still busy with earlier requests")

    def run():
        try:
            try:
                box["value"] = fetch(url, {"User-Agent": USER_AGENT}, timeout_s)
            except BaseException as e:  # handed back to the caller's thread below
                box["error"] = e
        finally:
            slots.release()   # the worker exits: its slot is free again

    t = threading.Thread(target=run, name="bp-thirdparty", daemon=True)
    try:
        t.start()
    except BaseException:
        slots.release()   # no worker started: nothing holds the slot
        raise
    t.join(timeout_s)
    if t.is_alive():
        raise TimeoutError("third-party fetch timed out")
    if "error" in box:
        raise box["error"]
    return box["value"]


def _fetch_json(fetch, url, timeout_ms):
    """GET url and parse a JSON object; None on any failure (never raises)."""
    try:
        status, body = _within(fetch, url, timeout_ms)
        if status != 200:
            return None
        if isinstance(body, (bytes, bytearray)):
            body = bytes(body).decode("utf-8")
        if len(body) > MAX_BODY:
            return None
        data = json.loads(body)
    except Exception:  # a provider failure stays inside the signal: status "unavailable"
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- shapes

def _is_addr(v):
    return isinstance(v, str) and _ADDR.fullmatch(v) is not None


def _str(v):
    """Provider text as shown: controls, format (bidi), surrogates and separators out (bp.FIND_STRIP)."""
    if not isinstance(v, str):
        return None
    return "".join(c for c in v if unicodedata.category(c) not in _bp.FIND_STRIP)


def _num(v):
    """A finite JSON number, else None (bools, strings, NaN and Infinity are not numbers)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return v if math.isfinite(f) else None


def _iso_ms(v):
    """Epoch milliseconds -> ISO 8601 UTC with milliseconds, as JS toISOString()."""
    v = _num(v)
    if v is None:
        return None
    ms = int(v)
    if ms < 0 or ms > _MAX_MS:
        return None
    import datetime as _dt
    secs, rem = divmod(ms, 1000)
    d = _dt.datetime(1970, 1, 1) + _dt.timedelta(seconds=secs)
    return (f"{d.year:04d}-{d.month:02d}-{d.day:02d}T"
            f"{d.hour:02d}:{d.minute:02d}:{d.second:02d}.{rem:03d}Z")


def _row_for(rows, address):
    """The board row for this token, matched by ADDRESS only (case-insensitive).

    Never by symbol: a token that copies a listed symbol must not borrow the
    listed token's NAV.
    """
    want = address.lower()
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("address"), str) \
                and row["address"].lower() == want:
            return row
    return None


# ---------------------------------------------------------------- StockGuard

def _nav_signal():
    return {
        "provider": "stockguard",
        "providerName": "StockGuard",
        "url": "https://stockguard.dev",
        "label": LABEL,
        "note": NOTE,
        "status": "unavailable",
        "symbol": None,
        "navUsd": None,
        "navUpdatedAt": None,
        "dexUsd": None,
        "premiumBps": None,
        "basisUnverified": False,
        "thinLiquidity": False,
        "providerDisclaimer": None,
        "checkedAt": None,
    }


def stockguard_nav(chain_id, address, *, fetch=None, timeout_ms=None):
    """Read-only NAV reference for a tokenized stock on Base (shows the gap, no advice).

    status: ok | stale | market_closed | no_nav | unavailable | unsupported_chain.
    premiumBps is StockGuard's own figure. Never raises.
    """
    out = _nav_signal()
    if type(chain_id) is not int or chain_id not in SG_CHAINS or not _is_addr(address):
        out["status"] = "unsupported_chain"
        return out
    fetch = fetch or http_get
    timeout_ms = DEFAULT_TIMEOUT_MS if timeout_ms is None else timeout_ms
    board = _fetch_json(fetch, STOCKGUARD_BOARD, timeout_ms)
    if board is None or not isinstance(board.get("rows"), list):   # no rows list: no answer about any token
        return out
    out["providerDisclaimer"] = _str(board.get("disclaimer"))
    out["checkedAt"] = _iso_ms(board.get("generatedAt"))
    row = _row_for(board["rows"], address)
    if row is None:
        out["status"] = "no_nav"
        return out
    out["symbol"] = _str(row.get("symbol"))
    nav = _num(row.get("navUsd"))
    if row.get("status") != "OK" or nav is None or nav <= 0:
        out["status"] = "no_nav"
        return out
    flags = row.get("flags")
    flags = {f for f in flags if isinstance(f, str)} if isinstance(flags, list) else set()
    dex = _num(row.get("dexUsd"))
    out.update(
        navUsd=nav,
        navUpdatedAt=_str(row.get("navUpdatedAt")),
        dexUsd=dex if dex is not None and dex > 0 else None,
        premiumBps=_num(row.get("premiumBps")),
        basisUnverified=FLAG_BASIS_UNVERIFIED in flags,
        thinLiquidity=FLAG_THIN_LIQUIDITY in flags,
    )
    if board.get("stale") is True:
        out["status"] = "stale"
    elif board.get("marketClosed") is True or FLAG_AFTER_HOURS in flags:
        out["status"] = "market_closed"
    elif FLAG_NAV_STALE in flags:
        out["status"] = "stale"
    else:
        out["status"] = "ok"
    return out


def _round_half_away(x):
    """Round half away from zero, as JS Math.sign(x) * Math.round(Math.abs(x)).

    Floor of the magnitude, plus 1 when the fraction is at least 0.5 (a - n is exact), then the
    sign. Adding 0.5 first would round 0.49999999999999994 up to 1, and 2**52 + 1 up to 2**52 + 2.
    """
    a = abs(x)
    n = math.floor(a)
    if a - n >= 0.5:
        n += 1
    return -n if x < 0 else n


def nav_gap_bps(price_usd_per_token, nav_signal):
    """Gap in bps between a USD-per-token price and StockGuard's NAV; None if not comparable.

    Only meaningful when the price is against the chain's canonical dollar
    (USDC on Base). None unless the signal is "ok" with a verified basis.
    No threshold, no colour, no advice.
    """
    if not isinstance(nav_signal, dict) or nav_signal.get("status") != "ok" \
            or nav_signal.get("basisUnverified") is not False:
        return None
    p = _num(price_usd_per_token)
    nav = _num(nav_signal.get("navUsd"))
    if p is None or nav is None or p <= 0 or nav <= 0:
        return None
    try:
        # (p - nav) * 1e4 / nav, as the SDK: an exact half (19999 over 20000 is -0.5) stays exact,
        # where (p / nav - 1) * 1e4 gives -0.49999999999994493 and rounds to 0.
        x = (p - nav) * 1e4 / nav
    except (OverflowError, ZeroDivisionError):
        return None
    if not math.isfinite(x):
        return None
    return _round_half_away(x)


# ---------------------------------------------------------------- Proof of Stock

def _issuer_signal(chain):
    return {
        "provider": "proofofstock",
        "providerName": "Proof of Stock",
        "url": "https://proofofstock.com",
        "label": LABEL,
        "note": NOTE,
        "status": "unavailable",
        "headline": "Issuer check unavailable",
        "chain": chain,
        "issuer": None,
        "symbol": None,
        "name": None,
        "imitatesSymbol": None,
        "listedAddress": None,
        "passport": None,
        "checkedAt": None,
    }


def proof_of_stock_issuer(chain_id, address, *, fetch=None, timeout_ms=None):
    """Is this address on the issuer's own list (Coinbase on Base, Robinhood on Robinhood Chain)?

    status: listed | impostor | not_listed | unavailable | unsupported_chain.
    Never raises.
    """
    chain = POS_CHAINS.get(chain_id) if type(chain_id) is int else None
    if chain is None or not _is_addr(address):
        out = _issuer_signal(None)
        out["status"] = "unsupported_chain"
        out["headline"] = "No issuer check for this chain or address"
        return out
    out = _issuer_signal(chain)
    fetch = fetch or http_get
    timeout_ms = DEFAULT_TIMEOUT_MS if timeout_ms is None else timeout_ms
    url = f"{POS_VERIFY}?chain={chain}&address={address.lower()}"
    body = _fetch_json(fetch, url, timeout_ms)
    if body is None:
        return out
    listed = body.get("listed")
    if not isinstance(listed, bool):
        return out
    # Any verdict counts only for the token asked: the answer must name the same chain and address.
    answered = body.get("address")
    if body.get("chain") != chain or not isinstance(answered, str) or answered.lower() != address.lower():
        return out
    issuer_name = ISSUER_NAMES[chain]
    out.update(
        issuer=_str(body.get("issuer")),
        symbol=_str(body.get("symbol")),
        name=_str(body.get("name")),
        passport=_str(body.get("passport")),
        checkedAt=_str(body.get("checked_at")),
    )
    if listed:
        out["status"] = "listed"
        out["headline"] = " · ".join(
            p for p in ("Issuer-listed", out["symbol"], issuer_name) if p)
        return out
    imp = body.get("impostor")
    if isinstance(imp, dict):
        kinds = imp.get("kinds")
        claimed = imp.get("imitates_symbol")
        sym = _str(claimed)   # what is shown; the verdict reads what was sent, so no warning is lost
        strong = isinstance(kinds, list) and any(
            isinstance(k, str) and k in STRONG_KINDS for k in kinds)
        if strong and isinstance(claimed, str) and claimed:
            la = imp.get("listed_address")
            out.update(
                status="impostor",
                headline=f"Imitates {sym}" if sym else "Imitates a listed symbol",   # sym: only hidden characters
                imitatesSymbol=sym,
                listedAddress=la.lower() if _is_addr(la) else None,
            )
            return out
    out["status"] = "not_listed"
    out["headline"] = f"Not on {issuer_name}'s list"
    return out
