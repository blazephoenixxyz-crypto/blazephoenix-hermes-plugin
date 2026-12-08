"""Optional third-party signals: StockGuard (read-only NAV reference) and Proof of Stock (issuer list).

The signals are extra checks by independent teams. They live outside the swap path: the quote, the
Phoenix Check verdict and calldata are byte-identical whether a provider answers, is switched off,
raises or hangs. Every provider failure is the signal's own "unavailable".

Mutants (tests/mutants.py, FILE_MUTANTS), each red here:
  TP1 signal merged into the quote object             -> test_quote_and_phoenix_check_byte_identical_in_every_provider_mode
  TP2 provider failure propagated (guard narrowed)    -> golden throws/timeout cases, test_failure_modes_never_raise
  TP3 NAV row looked up by the impostor's symbol      -> test_tool_never_lends_the_listed_nav_to_an_impostor
  TP4 "unavailable" cached per URL                    -> test_unavailable_is_never_cached
  TP5 provider's grade exposed                        -> golden forbiddenOutputKeys, test_output_shape_is_exact
  TP6 nav gap rounded with round() (banker's)         -> test_round_half_away_from_zero
  TP7 nav gap rounded half-up (floor(x + 0.5))        -> test_round_half_away_from_zero
  TP8 HTTP redirect followed                          -> test_http_get_against_a_local_server
  TP9 non-boolean "listed" taken as truthy            -> test_listed_must_be_a_real_boolean
  TP10 User-Agent header dropped (fetch gets {})      -> golden cases, test_only_chain_and_token_address_leave_the_machine,
                                                         test_http_get_against_a_local_server
  TP11 http_get drops the caller's headers            -> test_http_get_against_a_local_server
  TP12 User-Agent version drifts from plugin.yaml     -> test_user_agent_matches_the_plugin_version
  TP13 identity checked only for a listed answer      -> golden *_other_address_is_unavailable cases
  TP14 identity check skips the chain                 -> golden issuer_not_listed_other_chain_is_unavailable
  TP15 one byte of the fixture changed                -> test_golden_fixture_is_the_shared_copy (sha256 pin, same in SDK and MCP)
  TP16 nav gap as (p / nav - 1) * 1e4                 -> test_nav_gap_exact_half_bp_ties
  TP17 nav gap adds 0.5 before the boundary test      -> test_round_tests_the_fraction_before_adding
  TP18 body shorter than its Content-Length accepted  -> test_http_get_rejects_a_body_shorter_than_its_content_length
  TP19 body without a Content-Length rejected         -> test_http_get_rejects_a_body_shorter_than_its_content_length
  TP20 transfer deadline dropped                      -> test_http_get_stops_a_dripping_body_at_the_deadline
  TP21 in-flight cap dropped                          -> test_in_flight_fetches_are_capped_per_provider
  TP22 slot freed when the caller stops waiting       -> test_in_flight_fetches_are_capped_per_provider
  TP23 slot never freed                               -> golden cases, test_fuzz_hostile_shapes_never_raise
  TP24 one slot pool for both providers               -> test_in_flight_fetches_are_capped_per_provider
  TP25 listed symbol taken without a type check       -> test_fuzz_hostile_shapes_never_raise
  TP26 impostor kinds iterated without a list check   -> test_fuzz_hostile_shapes_never_raise
  TP27 provider text shown raw                        -> test_provider_text_is_shown_without_hidden_characters,
                                                         test_invisible_imitated_symbol_still_warns
  TP28 format (bidi) characters kept                  -> test_provider_text_is_shown_without_hidden_characters
  TP29 impostor verdict gated on the cleaned symbol   -> test_invisible_imitated_symbol_still_warns
  TP33 empty imitated symbol in the headline          -> test_invisible_imitated_symbol_still_warns
  TP34 every impostor headline without its symbol     -> test_provider_text_is_shown_without_hidden_characters
  TP30 malformed board read as one with no rows       -> test_malformed_board_is_unavailable
  TP31 board fields shown before the rows check       -> test_malformed_board_is_unavailable
  TP32 empty rows list taken as malformed             -> test_board_rows_list_is_an_answer,
                                                         test_malformed_board_is_unavailable[object]
"""
import copy
import hashlib
import http.server
import importlib.util
import json
import math
import pathlib
import random
import re
import sys
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import bp  # noqa: E402
import thirdparty as tp  # noqa: E402
import test_offline as T  # noqa: E402  (the offline quote harness and its fixture)

RAW = (ROOT / "tests/fixtures/thirdparty-golden.json").read_bytes()
GOLD = json.loads(RAW)
COMMON = GOLD["common"]
CASES = [(p, c) for p in ("stockguard", "proofofstock") for c in GOLD[p]["cases"]]
FN = {"stockguard": tp.stockguard_nav, "proofofstock": tp.proof_of_stock_issuer}
BY_NAME = {c["name"]: c for _, c in CASES}
BOARD = BY_NAME["nav_ok"]["response"]["body"]
LISTED = BY_NAME["issuer_listed"]["response"]["body"]
IMPOSTOR = BY_NAME["issuer_impostor"]["response"]["body"]
AAPL = "0xb200000000000000000000C2e324d24d7eEcd1fb"
FAKE = "0x" + "ee" * 20
SG_URL = "https://stockguard.dev/api/board?client=blazephoenix"
UA_HDR = {"User-Agent": "BlazePhoenix/1.1.0 (hermes)"}  # the only header sent

NAV_KEYS = {"provider", "providerName", "url", "label", "note", "status", "symbol", "navUsd", "navUpdatedAt",
            "dexUsd", "premiumBps", "basisUnverified", "thinLiquidity", "providerDisclaimer", "checkedAt"}
ISSUER_KEYS = {"provider", "providerName", "url", "label", "note", "status", "headline", "chain", "issuer",
               "symbol", "name", "imitatesSymbol", "listedAddress", "passport", "checkedAt"}
NAV_STATES = {"ok", "stale", "market_closed", "no_nav", "unavailable", "unsupported_chain"}
ISSUER_STATES = {"listed", "impostor", "not_listed", "unavailable", "unsupported_chain"}


@pytest.fixture
def release():
    """Frees every hung fake fetch at teardown, so no blocked thread outlives the test."""
    ev = threading.Event()
    yield ev
    ev.set()
    _drain()


def _drain():
    """Wait for every third-party worker to exit, so the next test starts with every slot free."""
    for t in threading.enumerate():
        if t.name == "bp-thirdparty":
            t.join(5)


@pytest.fixture
def loopback(monkeypatch):
    """The loopback server is reached directly even when the developer has http_proxy set.
    urllib reads no_proxy per request, so the production tp._OPENER is still the one tested."""
    monkeypatch.setenv("no_proxy", "127.0.0.1")


class Provider:
    """Stand-in for a provider. Records every request; tests assert on the record after the call
    returns (an assert raised inside the fetch would be swallowed as "unavailable")."""

    def __init__(self, routes, release=None):
        self.routes, self.release, self.calls = routes, release, []

    def __call__(self, url, headers, timeout_s):
        self.calls.append((url, dict(headers)))
        r = self.routes(url) if callable(self.routes) else self.routes
        if r.get("throws") == "timeout":
            (self.release or threading.Event()).wait(5)
            raise TimeoutError("timed out")
        if r.get("throws") == "network":
            raise OSError("network unreachable")
        if r.get("mustNotFetch"):
            return 200, b"{}"
        body = r["raw"] if "raw" in r else json.dumps(r["body"])
        return r["status"], body.encode()


def serve(sg=BOARD, pos=LISTED, status=200):
    return lambda url: {"status": status, "body": sg if url.startswith(SG_URL) else pos}


def _keys(o):
    if isinstance(o, dict):
        return set(o) | set().union(*map(_keys, o.values()))
    if isinstance(o, list):
        return set().union(*map(_keys, o)) if o else set()
    return set()


def _plugin(name):
    """The plugin package as Hermes loads it (its own bp and thirdparty submodules)."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---- golden parity: the same fixture bytes in every BlazePhoenix repo ---------------------------

def test_golden_fixture_is_the_shared_copy():
    assert hashlib.sha256(RAW).hexdigest() == "2724349184f562b89f314bd1a87c6af99a54c3462064d27e8ed640ae0b757531"
    assert (len(GOLD["stockguard"]["cases"]), len(GOLD["proofofstock"]["cases"])) == (16, 15)
    assert (tp.LABEL, tp.NOTE) == (COMMON["label"], COMMON["note"])


@pytest.mark.parametrize("provider,case", CASES, ids=[c["name"] for _, c in CASES])
def test_golden_case(provider, case, release):
    fake = Provider(case["response"], release)
    hang = case["response"].get("throws") == "timeout"
    out = FN[provider](case["input"]["chainId"], case["input"]["address"], fetch=fake,
                       timeout_ms=50 if hang else 3000)
    assert {k: out.get(k, "<absent>") for k in case["expect"]} == case["expect"]
    assert (out["label"], out["note"]) == (COMMON["label"], COMMON["note"])
    assert (out["providerName"], out["url"]) == tuple(COMMON["providers"][provider][k] for k in ("name", "url"))
    assert not _keys(out) & set(COMMON["forbiddenOutputKeys"])
    urls = [u for u, _ in fake.calls]
    if case["response"].get("mustNotFetch"):
        assert urls == []
    else:
        assert len(urls) == 1 and fake.calls[0][1] == UA_HDR
    if "expectRequest" in case:
        assert urls == [case["expectRequest"]["url"]]
    assert not [s for u in urls for s in COMMON["forbiddenRequestSubstrings"] if s in u.lower()]


def test_output_shape_is_exact():
    """Every status carries exactly the contract keys, nothing of the provider's own verdicts."""
    for routes in (serve(), {"status": 503, "body": {}}, {"mustNotFetch": True}):
        for chain in (8453, 4663, 1):
            for addr in (AAPL, FAKE, "0x12"):
                assert set(tp.stockguard_nav(chain, addr, fetch=Provider(routes))) == NAV_KEYS
                assert set(tp.proof_of_stock_issuer(chain, addr, fetch=Provider(routes))) == ISSUER_KEYS


# ---- the quote never depends on a provider ------------------------------------------------------

def _raising(url, headers, timeout_s):
    raise OSError("provider down")


@pytest.mark.parametrize("can_execute", [True, False])
def test_quote_and_phoenix_check_byte_identical_in_every_provider_mode(monkeypatch, release, can_execute):
    """quote + Phoenix Check serialize to the same bytes with the providers answering, switched off,
    raising, or hanging past the timeout; the tool is called before and after each quote."""
    def hanging(url, headers, timeout_s):
        release.wait(5)
        return 200, b"{}"
    seen, signals = {}, {}
    for mode in ("ok", "off", "raising", "hanging"):
        with monkeypatch.context() as m:
            if mode == "ok":
                m.setattr(tp, "http_get", Provider(serve()))
            elif mode == "off":
                m.setitem(sys.modules, "thirdparty", None)
            elif mode == "raising":
                m.setattr(tp, "http_get", _raising)
            else:
                m.setattr(tp, "http_get", hanging)
                m.setattr(tp, "DEFAULT_TIMEOUT_MS", 50)
            got = []
            for _ in range(2):
                try:
                    s = bp.third_party_signals("base", AAPL)
                    got.append((s["stockguard"]["status"], s["proofofstock"]["status"]))
                except ImportError:
                    got.append("off")
                if not seen.get(mode):
                    q = T._quote(m, can_execute=can_execute, min_out=str(T.MIN), hosted_verdict="ok", server="honest")
                    seen[mode] = json.dumps(q)
            signals[mode] = got
    assert signals == {"ok": [("ok", "listed")] * 2, "off": ["off"] * 2,
                       "raising": [("unavailable", "unavailable")] * 2,
                       "hanging": [("unavailable", "unavailable")] * 2}
    assert len(set(seen.values())) == 1
    q = json.loads(seen["ok"])
    assert q["phoenixCheck"]["verdict"] and not _keys(q) & {"thirdParty", "stockguard", "proofofstock"}


def test_tool_never_lends_the_listed_nav_to_an_impostor(monkeypatch):
    """A token that copies AAPLc's symbol gets no NAV: the board row is matched by address only."""
    out = bp.third_party_signals("base", FAKE, fetch=Provider(serve(pos=IMPOSTOR)))
    assert out["proofofstock"]["status"] == "impostor" and out["proofofstock"]["imitatesSymbol"] == "AAPLc"
    assert out["stockguard"]["status"] == "no_nav" and out["stockguard"]["navUsd"] is None
    assert out["stockguard"]["symbol"] is None


# ---- privacy: only the chain and the token address leave the machine ----------------------------

def test_only_chain_and_token_address_leave_the_machine(monkeypatch):
    mod = _plugin("bpplugin_tp_priv")
    rec = Provider(serve())
    monkeypatch.setattr(mod.bp._tp(), "http_get", rec)
    rpc = "https://rpc.invalid/base/KEY0123456789abcdef"
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", rpc)
    wallet = "0x" + "11" * 20
    out = json.loads(mod.third_party_signals({"chain": "base", "address": AAPL, "recipient": wallet,
                                              "amount_in": "987654321", "token_in": "WETH", "side": "buy"}))
    assert out["ok"] is True and out["result"]["proofofstock"]["status"] == "listed"
    assert [u for u, _ in rec.calls] == [
        f"https://proofofstock.com/verify?chain=base&address={AAPL.lower()}", SG_URL]
    assert [h for _, h in rec.calls] == [UA_HDR, UA_HDR]
    sent = " ".join(u for u, _ in rec.calls).lower()
    for leak in (wallet[2:], "987654321", "weth", "buy", "rpc.invalid", "key0123456789abcdef"):
        assert leak not in sent
    assert AAPL.lower()[2:] not in rec.calls[1][0].lower()       # StockGuard: the address never leaves


def test_tool_is_registered_with_a_closed_schema():
    mod = _plugin("bpplugin_tp_reg")
    got = {}

    class Ctx:
        def register_tool(self, name, toolset, schema, handler):
            got[name] = (toolset, schema, handler)
    mod.register(Ctx())
    toolset, schema, handler = got["blazephoenix_third_party_signals"]
    assert toolset == "blazephoenix" and handler is mod.third_party_signals
    p = schema["parameters"]
    assert set(p["properties"]) == {"chain", "address"} and p["additionalProperties"] is False
    assert "no advice" in schema["description"] and "not our on-chain breaker" in schema["description"]
    assert not [k for k in COMMON["forbiddenOutputKeys"] if k in schema["description"]]
    assert len(got) == 6       # five on main (find_token included) plus this one


# ---- #7: what a hostile provider echoes is sealed like every other answer -----------------------

SEAL_CASES = [c for c in json.loads((ROOT / "tests/fixtures/scrub-vectors.json").read_bytes())["cases"]
              if c["layer"] == "seal"]


@pytest.mark.parametrize("case", SEAL_CASES, ids=[c["name"] for c in SEAL_CASES])
def test_hostile_provider_text_is_sealed(monkeypatch, case):
    mod = _plugin("bpplugin_tp_seal")
    monkeypatch.setattr(mod.bp, "_secrets", lambda: list(case["secrets"]))
    board = copy.deepcopy(BOARD)
    board["disclaimer"] = case["text"]
    board["rows"][0]["symbol"] = case["text"]
    pos = dict(LISTED, name=case["text"], passport=case["text"])
    monkeypatch.setattr(mod.bp._tp(), "http_get", Provider(serve(sg=board, pos=pos)))
    out = json.loads(mod.third_party_signals({"chain": "base", "address": AAPL}))["result"]
    assert out["stockguard"]["providerDisclaimer"] == case["expect"]
    assert out["stockguard"]["symbol"] == case["expect"]
    assert (out["proofofstock"]["name"], out["proofofstock"]["passport"]) == (case["expect"],) * 2


def test_tool_errors_are_sealed(monkeypatch):
    mod = _plugin("bpplugin_tp_err")
    url = "https://arb.invalid/v2/ARB0123456789abcdef"
    monkeypatch.setenv("BLAZEPHOENIX_RPC_ARBITRUM", url)

    def boom(*a, **k):
        raise mod.bp.BPError("bad_request", f"chain {url} refused", details={"where": [url.split("://")[1]]})
    monkeypatch.setattr(mod.bp, "third_party_signals", boom)
    text = mod.third_party_signals({"chain": "base", "address": AAPL})
    assert json.loads(text)["ok"] is False and "arb.invalid" not in text and "ARB0123" not in text
    bad = json.loads(_plugin("bpplugin_tp_err2").third_party_signals({"chain": "nochain", "address": AAPL}))
    assert bad["ok"] is False and bad["code"] == "bad_request"


# ---- text a provider chose is shown without what a reader cannot see ------------------------------
# The expected side is written out by hand: the oracle is not the code under test.

HIDDEN = [
    ("AAPL‮c", "AAPLc"),                              # right-to-left override (Cf, bidi)
    ("⁦AAPLc⁩‏", "AAPLc"),                  # isolate and right-to-left mark (Cf, bidi)
    ("Ap‍ple​ Inc.", "Apple Inc."),              # zero-width joiner and space (Cf)
    ("﻿AAPLc­", "AAPLc"),                        # byte-order mark, soft hyphen (Cf)
    ("AAPLc\U000e0041\U000e0042", "AAPLc"),                # tag characters (Cf): text a model reads, nobody sees
    ("\x1b[31mAAPLc\x1b[0m", "[31mAAPLc[0m"),              # terminal escapes (Cc)
    ("AA\x00PL\x07c\x7f\x85", "AAPLc"),                    # NUL, BEL, DEL, NEL (Cc)
    ("line\nbreak\ttab\r", "linebreaktab"),                # line feed, tab, carriage return (Cc)
    ("AAPL c ", "AAPLc"),                        # line and paragraph separators (Zl, Zp)
    ("AAPL\ud800c\udfff", "AAPLc"),                        # lone surrogates (Cs), sent as JSON \ud800 escapes
    ("Société Générale – 日本",
     "Société Générale – 日本"),   # visible text: kept as sent
]


@pytest.mark.parametrize("raw,shown", HIDDEN, ids=[f"v{i}" for i in range(len(HIDDEN))])
def test_provider_text_is_shown_without_hidden_characters(monkeypatch, raw, shown):
    """Every string a provider chose, in both signals and every verdict that shows one, through the tool."""
    mod = _plugin("bpplugin_tp_text")
    board = copy.deepcopy(BOARD)
    board["disclaimer"] = raw
    board["rows"][0].update(symbol=raw, navUpdatedAt=raw)
    listed = dict(LISTED, issuer=raw, symbol=raw, name=raw, passport=raw, checked_at=raw)
    imp = copy.deepcopy(IMPOSTOR)
    imp["impostor"]["imitates_symbol"] = raw
    imp.update(name=raw, passport=raw, checked_at=raw)
    monkeypatch.setattr(mod.bp._tp(), "http_get", Provider(serve(sg=board, pos=listed)))
    out = json.loads(mod.third_party_signals({"chain": "base", "address": AAPL}))["result"]
    monkeypatch.setattr(mod.bp._tp(), "http_get", Provider(serve(sg=board, pos=imp)))
    fake = json.loads(mod.third_party_signals({"chain": "base", "address": FAKE}))["result"]
    sg, pos = out["stockguard"], out["proofofstock"]
    assert sg["status"] == "ok" and pos["status"] == "listed"
    assert (sg["providerDisclaimer"], sg["symbol"], sg["navUpdatedAt"]) == (shown,) * 3
    assert (pos["issuer"], pos["symbol"], pos["name"], pos["passport"], pos["checkedAt"]) == (shown,) * 5
    assert pos["headline"] == f"Issuer-listed · {shown} · Coinbase"
    imp_out = fake["proofofstock"]
    assert imp_out["status"] == "impostor" and imp_out["listedAddress"] == AAPL.lower()
    assert (imp_out["imitatesSymbol"], imp_out["name"], imp_out["passport"], imp_out["checkedAt"]) == (shown,) * 4
    assert imp_out["headline"] == f"Imitates {shown}"
    assert fake["stockguard"]["providerDisclaimer"] == shown


def test_invisible_imitated_symbol_still_warns():
    """A strong imitation claim whose symbol is only hidden characters stays an impostor verdict: the
    verdict reads what the provider sent and only what is shown is cleaned, so no warning is lost."""
    imp = copy.deepcopy(IMPOSTOR)
    imp["impostor"]["imitates_symbol"] = "‮​"
    out = tp.proof_of_stock_issuer(8453, FAKE, fetch=Provider(serve(pos=imp)))
    assert (out["status"], out["imitatesSymbol"], out["listedAddress"]) == ("impostor", "", AAPL.lower())
    assert out["headline"] == "Imitates a listed symbol"   # never "Imitates " with nothing after it
    imp["impostor"]["imitates_symbol"] = ""
    assert tp.proof_of_stock_issuer(8453, FAKE, fetch=Provider(serve(pos=imp)))["status"] == "not_listed"


# ---- ranges and vectors ---------------------------------------------------------------------------

@pytest.mark.parametrize("premium", [-27, 0, 29, None])
def test_premium_is_the_providers_own_figure(premium):
    board = copy.deepcopy(BOARD)
    board["rows"][0]["premiumBps"] = premium
    out = tp.stockguard_nav(8453, AAPL, fetch=Provider(serve(sg=board)))
    assert out["status"] == "ok" and out["premiumBps"] == premium


_NO_ROWS = object()


@pytest.mark.parametrize("rows", [_NO_ROWS, None, {}, {"0": BOARD["rows"][0]}, "rows", 42, True, 1.5],
                         ids=["absent", "null", "empty-object", "object", "string", "int", "bool", "float"])
def test_malformed_board_is_unavailable(rows):
    """A board without a rows list is a provider failure, not an answer about this token:
    "unavailable" with nothing of the board shown, as the SDK (rows checked before any field is read)."""
    board = copy.deepcopy(BOARD)
    if rows is _NO_ROWS:
        del board["rows"]
    else:
        board["rows"] = rows
    out = tp.stockguard_nav(8453, AAPL, fetch=Provider(serve(sg=board)))
    assert out == tp._nav_signal()
    assert out["status"] == "unavailable" and (out["providerDisclaimer"], out["checkedAt"]) == (None, None)


@pytest.mark.parametrize("rows,status", [
    ([], "no_nav"),                                          # a list with no row for this token: an answer
    ([None, 7, "x", [], {}, {"address": 7}], "no_nav"),
    ([None, 7, "x", {"address": FAKE}, BOARD["rows"][0]], "ok"),
])
def test_board_rows_list_is_an_answer(rows, status):
    board = copy.deepcopy(BOARD)
    board["rows"] = copy.deepcopy(rows)
    out = tp.stockguard_nav(8453, AAPL, fetch=Provider(serve(sg=board)))
    assert out["status"] == status
    assert out["providerDisclaimer"] == BOARD["disclaimer"] and out["checkedAt"] is not None


def test_round_half_away_from_zero():
    """JS Math.sign(x) * Math.round(Math.abs(x)): halves go away from zero on both sides."""
    cases = {2.5: 3, -2.5: -3, 0.5: 1, -0.5: -1, 1.5: 2, -1.5: -2, 2.4999: 2, -2.4999: -2, 0.0: 0, -0.3: 0,
             28.5: 29, -27.5: -28}
    assert {x: tp._round_half_away(x) for x in cases} == cases
    assert all(type(tp._round_half_away(x)) is int for x in cases)
    # Parity with the SDK: (p - nav) * 1e4 / nav is exactly -9999.5 here, and goes to -10000.
    ok = {"status": "ok", "basisUnverified": False, "navUsd": 1}
    assert (0.000049999999999994466 - 1) * 1e4 / 1 == -9999.5
    assert tp.nav_gap_bps(0.000049999999999994466, ok) == -10000


def test_round_tests_the_fraction_before_adding():
    """floor(|x|) then +1 if the fraction is >= 0.5: adding 0.5 first rounds the float itself."""
    assert 0.49999999999999994 + 0.5 == 1.0                           # the trap, measured
    big = 2 ** 52 + 1
    assert float(big) + 0.5 == big + 1                                 # the trap at 2^52 + 1
    cases = {0.49999999999999994: 0, -0.49999999999999994: 0, float(big): big, -float(big): -big,
             4503599627370495.5: 4503599627370496, -4503599627370495.5: -4503599627370496,
             0.5000000000000001: 1, 1e300: int(1e300), -0.0: 0}
    assert {x: tp._round_half_away(x) for x in cases} == cases
    assert all(type(tp._round_half_away(x)) is int for x in cases)
    # CodeRabbit's pair: the gap is 0.49999999999999994 bp, JS Math.round gives 0.
    p, nav = 60003.00000000001, 60000.00000000001
    assert (p - nav) * 1e4 / nav == 0.49999999999999994
    ok = {"status": "ok", "basisUnverified": False, "navUsd": nav}
    assert tp.nav_gap_bps(p, ok) == 0


def test_nav_gap_bps():
    ok = tp.stockguard_nav(8453, AAPL, fetch=Provider(serve()))
    nav = ok["navUsd"]
    assert tp.nav_gap_bps(nav, ok) == 0
    assert tp.nav_gap_bps(nav * 1.00294, ok) == 29                 # 29.4 -> 29
    assert tp.nav_gap_bps(nav * (1 - 0.00276), ok) == -28          # -27.6 -> -28
    for p in (0, -1, None, "353", True, math.nan, math.inf):
        assert tp.nav_gap_bps(p, ok) is None
    for sig in (dict(ok, status="stale"), dict(ok, basisUnverified=True), dict(ok, navUsd=None),
                dict(ok, navUsd=0), {"status": "ok"}, None, "ok"):
        assert tp.nav_gap_bps(nav, sig) is None
    sndk = tp.stockguard_nav(8453, "0xb200000000000000000000397293Cb8cda9a10c5", fetch=Provider(serve()))
    assert sndk["basisUnverified"] is True and tp.nav_gap_bps(sndk["navUsd"], sndk) is None


def test_nav_gap_exact_half_bp_ties():
    # Same cases as the SDK: 19999 over 20000 is exactly -0.5 bp; (p / nav - 1) * 1e4 would round it to 0.
    def ok(nav):
        return {"status": "ok", "basisUnverified": False, "navUsd": nav}
    assert [tp.nav_gap_bps(19999, ok(20000)), tp.nav_gap_bps(20001, ok(20000))] == [-1, 1]
    assert [tp.nav_gap_bps(19999.0002, ok(20000)), tp.nav_gap_bps(20000.9998, ok(20000))] == [0, 0]
    assert tp.nav_gap_bps(100, ok(1e-308)) is None and tp.nav_gap_bps(1e308, ok(1e-10)) is None


def test_timeout_boundary(release):
    fast = tp.stockguard_nav(8453, AAPL, fetch=Provider(serve()), timeout_ms=200)
    assert fast["status"] == "ok"
    t0 = time.monotonic()
    slow = tp.proof_of_stock_issuer(8453, AAPL, fetch=Provider({"throws": "timeout"}, release), timeout_ms=50)
    assert slow["status"] == "unavailable" and time.monotonic() - t0 < 1.0


@pytest.mark.parametrize("resp", [
    {"status": 503, "body": {}}, {"status": 429, "body": {}}, {"status": 302, "body": {}},
    {"status": 200, "raw": "<!doctype html><html>busy</html>"}, {"status": 200, "raw": "[1,2]"},
    {"status": 200, "raw": "\"listed\""}, {"status": 200, "raw": ""}, {"throws": "network"}])
def test_failure_modes_never_raise(resp):
    assert tp.stockguard_nav(8453, AAPL, fetch=Provider(resp))["status"] == "unavailable"
    issuer = tp.proof_of_stock_issuer(8453, AAPL, fetch=Provider(resp))
    assert (issuer["status"], issuer["headline"]) == ("unavailable", "Issuer check unavailable")


def test_unavailable_is_never_cached():
    flaky = iter([{"status": 503, "body": {}}, None])
    fetch = Provider(lambda url: next(flaky) or serve()(url))
    assert tp.stockguard_nav(8453, AAPL, fetch=fetch)["status"] == "unavailable"
    assert tp.stockguard_nav(8453, AAPL, fetch=fetch)["status"] == "ok"
    flaky = iter([{"status": 503, "body": {}}, None])
    assert tp.proof_of_stock_issuer(8453, AAPL, fetch=fetch)["status"] == "unavailable"
    assert tp.proof_of_stock_issuer(8453, AAPL, fetch=fetch)["status"] == "listed"
    assert len(fetch.calls) == 4


@pytest.mark.parametrize("listed", ["false", "true", 1, 0, None, [], {}])
def test_listed_must_be_a_real_boolean(listed):
    out = tp.proof_of_stock_issuer(8453, AAPL, fetch=Provider(serve(pos=dict(LISTED, listed=listed))))
    assert out["status"] == "unavailable"


def test_impostor_needs_a_strong_kind_and_a_symbol():
    imp = IMPOSTOR["impostor"]
    for kinds, sym, want in [(["registry_symbol"], "AAPLc", "impostor"), (["issuer_name_suffix"], "AAPLc", "impostor"),
                             (["registry_name"], "AAPLc", "impostor"), (["weak_lookalike"], "AAPLc", "not_listed"),
                             (["registry_symbol"], None, "not_listed"), (["registry_symbol"], 5, "not_listed"),
                             ("registry_symbol", "AAPLc", "not_listed"), ([["registry_symbol"]], "AAPLc", "not_listed")]:
        body = dict(IMPOSTOR, impostor=dict(imp, kinds=kinds, imitates_symbol=sym))
        out = tp.proof_of_stock_issuer(8453, FAKE, fetch=Provider(serve(pos=body)))
        assert out["status"] == want and "fake" not in out["headline"].lower()
    body = dict(IMPOSTOR, impostor=dict(imp, listed_address="not-an-address"))
    assert tp.proof_of_stock_issuer(8453, FAKE, fetch=Provider(serve(pos=body)))["listedAddress"] is None


def test_headlines():
    assert tp.proof_of_stock_issuer(8453, AAPL, fetch=Provider(serve()))["headline"] == "Issuer-listed · AAPLc · Coinbase"
    rh = tp.proof_of_stock_issuer(4663, AAPL, fetch=Provider(serve(pos=dict(LISTED, chain="robinhood"))))
    assert rh["headline"] == "Issuer-listed · AAPLc · Robinhood" and rh["chain"] == "robinhood"
    un = tp.proof_of_stock_issuer(1, AAPL, fetch=Provider(serve()))
    assert un["chain"] is None and "fake" not in un["headline"].lower()


@pytest.mark.parametrize("chain,nav_fetches,issuer_fetches", [(8453, 1, 1), (4663, 0, 1), (1, 0, 0), (10, 0, 0)])
def test_supported_chains(chain, nav_fetches, issuer_fetches):
    a, b = Provider(serve()), Provider(serve())
    tp.stockguard_nav(chain, AAPL, fetch=a)
    tp.proof_of_stock_issuer(chain, AAPL, fetch=b)
    assert (len(a.calls), len(b.calls)) == (nav_fetches, issuer_fetches)
    for addr in (AAPL + "\n", AAPL[:-1], AAPL + "0", " " + AAPL, AAPL.replace("0x", "0X"), 123, None):
        assert tp.stockguard_nav(8453, addr, fetch=a)["status"] == "unsupported_chain"
        assert tp.proof_of_stock_issuer(8453, addr, fetch=a)["status"] == "unsupported_chain"
    assert (len(a.calls), len(b.calls)) == (nav_fetches, issuer_fetches)


def test_checked_at_matches_js_to_iso_string():
    out = tp.stockguard_nav(8453, AAPL, fetch=Provider(serve()))
    assert out["checkedAt"] == "2026-11-30T17:12:59.855Z"
    for v, want in [(0, "1970-01-01T00:00:00.000Z"), (253402300799999, "9999-12-31T23:59:59.999Z"),
                    (253402300800000, None), (-1, None), (math.nan, None), ("1796058779855", None), (True, None)]:
        assert tp._iso_ms(v) == want


def test_fuzz_hostile_shapes_never_raise():
    rng = random.Random(1130)
    atoms = [None, True, False, 0, -1, 1.5, 10 ** 400, math.nan, math.inf, "", "OK", "x" * 300, [], {},
             AAPL, AAPL.lower(), "NAV_STALE_OVER_26H", "registry_symbol", ["NAV_BASIS_UNVERIFIED"], [None, 3],
             ["registry_symbol", 7]]

    def shape(keys, depth=0):
        d = {}
        for k in keys:
            if rng.random() < 0.8:
                d[k] = rng.choice(atoms) if depth or rng.random() < 0.7 else shape(keys, depth + 1)
        return d
    row_keys = ["address", "symbol", "navUsd", "dexUsd", "premiumBps", "status", "flags", "navUpdatedAt", "grade"]
    pos_keys = ["listed", "issuer", "symbol", "name", "passport", "checked_at", "impostor", "kinds",
                "imitates_symbol", "listed_address"]
    reached = {}
    for _ in range(400):
        rows = [dict(shape(row_keys), address=rng.choice([AAPL, AAPL.lower(), 7, None])) for _ in range(rng.randint(0, 3))]
        board = dict(shape(["stale", "marketClosed", "generatedAt", "disclaimer"]), rows=rng.choice([rows, {}, "x", None]))
        pos = shape(pos_keys)
        if rng.random() < 0.5:
            pos["impostor"] = shape(pos_keys)
        if rng.random() < 0.6:   # the asked token: the hostile fields are read, for both verdicts
            pos.update(chain="base", address=rng.choice([AAPL, AAPL.lower(), AAPL.upper().replace("0X", "0x")]),
                       listed=rng.choice([True, False]))
            if rng.random() < 0.3:   # a strong imitation claim, the rest of it hostile
                pos["impostor"] = dict(shape(pos_keys), kinds=rng.choice([["registry_symbol"], [None, "registry_name"]]),
                                       imitates_symbol=rng.choice(["AAPLc", "x" * 300]))
        else:                    # another token, chain or shape: rejected before any field is read
            pos.update(chain=rng.choice(["base", "robinhood", None, 8453]),
                       address=rng.choice([FAKE, AAPL[:-1], None, 7, AAPL]), listed=rng.choice([True, False, 1]))
            if pos["chain"] == "base" and pos["address"] == AAPL:
                pos["address"] = FAKE
        nav = tp.stockguard_nav(8453, AAPL, fetch=Provider(serve(sg=board)))
        iss = tp.proof_of_stock_issuer(8453, AAPL, fetch=Provider(serve(pos=pos)))
        assert nav["status"] in NAV_STATES and iss["status"] in ISSUER_STATES
        assert set(nav) == NAV_KEYS and set(iss) == ISSUER_KEYS
        for k in ("navUsd", "dexUsd", "premiumBps"):
            assert nav[k] is None or (type(nav[k]) in (int, float) and math.isfinite(nav[k]))
        if nav["status"] in ("no_nav", "unavailable"):
            assert (nav["navUsd"], nav["dexUsd"], nav["premiumBps"]) == (None, None, None)
        assert not (_keys(nav) | _keys(iss)) & set(COMMON["forbiddenOutputKeys"])
        json.dumps(nav, allow_nan=False)
        json.dumps(iss, allow_nan=False)
        reached[iss["status"]] = reached.get(iss["status"], 0) + 1
    # Every verdict branch was reached with hostile fields, and so was the identity rejection.
    assert {"listed", "not_listed", "impostor", "unavailable"} <= set(reached), reached


# ---- the default transport against a local server -------------------------------------------------

def test_http_get_against_a_local_server(loopback):
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            code, body, extra = {"/ok": (200, b'{"a":1}', {}), "/down": (503, b"busy", {}),
                                 "/moved": (302, b"", {"Location": "/ok"}),
                                 "/big": (200, b"x" * (tp.MAX_BODY + 1), {})}[self.path]
            self.send_response(code)
            for k, v in extra.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        assert tp.http_get(base + "/ok", {}, 2) == (200, b'{"a":1}')
        assert tp.http_get(base + "/down", {}, 2) == (503, b"")
        assert tp.http_get(base + "/moved", {}, 2) == (302, b"")      # not followed
        with pytest.raises(ValueError):
            tp.http_get(base + "/big", {}, 2)
        assert tp._fetch_json(tp.http_get, base + "/big", 2000) is None
        assert tp._fetch_json(tp.http_get, base + "/ok", 2000) == {"a": 1}
    finally:
        srv.shutdown()
        srv.server_close()
    assert [p for p, _ in seen] == ["/ok", "/down", "/moved", "/big", "/big", "/ok"]
    sent = {k.lower() for _, h in seen for k in h}
    assert sent <= {"host", "user-agent", "accept-encoding", "connection"}
    ua = [{k.lower(): v for k, v in h.items()}["user-agent"] for _, h in seen]
    assert ua[4:] == ["BlazePhoenix/1.1.0 (hermes)"] * 2                  # what the signals send
    assert all(a.startswith("Python-urllib/") for a in ua[:4])           # http_get({}) adds nothing


def _server(routes):
    """Loopback HTTP/1.0 server: routes[path] -> (code, headers, chunks, pause_s); closes after each answer."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            code, headers, chunks, pause = routes[self.path]
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            try:
                for c in chunks:
                    self.wfile.write(c)
                    self.wfile.flush()
                    time.sleep(pause)
            except OSError:   # the client hung up (the deadline test)
                pass

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_http_get_rejects_a_body_shorter_than_its_content_length(loopback):
    body = b'{"a":1}'
    srv, base = _server({"/short": (200, {"Content-Length": str(len(body) + 13)}, [body], 0),
                         "/exact": (200, {"Content-Length": str(len(body))}, [body], 0),
                         "/nolen": (200, {}, [body[:3], body[3:]], 0.01)})
    try:
        with pytest.raises(ValueError):
            tp.http_get(base + "/short", {}, 2)
        assert tp._fetch_json(tp.http_get, base + "/short", 2000) is None       # never a verdict from it
        assert tp.http_get(base + "/exact", {}, 2) == (200, body)
        assert tp.http_get(base + "/nolen", {}, 2) == (200, body)             # no length: read to EOF
        assert tp._fetch_json(tp.http_get, base + "/nolen", 2000) == {"a": 1}
    finally:
        srv.shutdown()
        srv.server_close()
        _drain()


def test_http_get_stops_a_dripping_body_at_the_deadline(loopback):
    """Each byte arrives well within the socket timeout, the whole body would take 3 s: the
    transfer stops at timeout_s, so the worker does not outlive the caller's wait."""
    srv, base = _server({"/drip": (200, {"Content-Length": "60"}, [b" "] * 60, 0.05)})
    try:
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            tp.http_get(base + "/drip", {}, 0.4)
        assert time.monotonic() - t0 < 1.5
    finally:
        srv.shutdown()
        srv.server_close()


def test_in_flight_fetches_are_capped_per_provider(release):
    """MAX_IN_FLIGHT workers per provider; a busy provider is "unavailable" at once without
    fetching, the other provider still answers, and a slot frees when its worker exits."""
    assert tp.MAX_IN_FLIGHT == 2
    hung = Provider({"throws": "timeout"}, release)
    for _ in range(2):   # the caller stops waiting after 50 ms; both workers stay in the fetch
        assert tp.stockguard_nav(8453, AAPL, fetch=hung, timeout_ms=50)["status"] == "unavailable"
    assert len(hung.calls) == 2
    fresh = Provider(serve())
    t0 = time.monotonic()
    assert tp.stockguard_nav(8453, AAPL, fetch=fresh)["status"] == "unavailable"
    assert fresh.calls == [] and time.monotonic() - t0 < 0.5           # no slot: no fetch, no wait
    assert tp.proof_of_stock_issuer(8453, AAPL, fetch=fresh)["status"] == "listed"   # other provider
    assert len(fresh.calls) == 1
    release.set()
    _drain()   # the workers exit: their slots are free again
    assert tp.stockguard_nav(8453, AAPL, fetch=fresh)["status"] == "ok"
    assert len(fresh.calls) == 2


def test_user_agent_matches_the_plugin_version():
    version = re.search(r'^version: "([^"]+)"$', (ROOT / "plugin.yaml").read_text(), re.M).group(1)
    assert tp.USER_AGENT == f"BlazePhoenix/{version} (hermes)" == UA_HDR["User-Agent"]
    assert bp.UA == f"blazephoenix-hermes/{version}"
