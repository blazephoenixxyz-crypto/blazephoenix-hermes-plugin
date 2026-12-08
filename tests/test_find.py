"""Offline tests of find_token. The candidates come from a stubbed blazephoenix.xyz answer. Each one is then read on
a fake node: the Node of tests/test_usd.py, extended with symbol()/name() and eth_getCode. No network.

Each test names the mutant that turns it red (see tests/mutants.py, which runs them)."""

import importlib.util
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bp  # noqa: E402

eth_abi = pytest.importorskip("eth_abi")

# Load the fake node without importing test_usd as a test module (pytest would collect its tests twice).
_spec = importlib.util.spec_from_file_location("_usd_node", ROOT / "tests" / "test_usd.py")
_usd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_usd)
T, D, X, Node, Raw = _usd.T, _usd.D, _usd.X, _usd.Node, _usd.Raw
KEY_URL = _usd.KEY_URL
SHORT_URL = "https://node.invalid/rpc?k=a1b"
SEEN = bp.FIND_QUERY_SEEN
NM = bp.NOT_MEASURED


class FindNode(Node):
    """Node plus symbol()/name() (meta[token] = (symbol, name); str, bytes, Raw or None for a revert) and eth_getCode
    (code[token], default "0x60"). code_error makes the node fail eth_getCode with a BPError; rung_error fails every
    eth_chainId after the first (find_token's own): the read each rung's usd_value starts with."""

    def __init__(self, plans, meta=None, code=None, code_error=None, rung_error=None, reorg_after=None, reorg_plans=None,
                 **kw):
        super().__init__(plans, **kw)
        self.reorg_after, self.reorg_plans = reorg_after, reorg_plans   # Node.reorg: the block at every height replaced
        self.meta, self.code = meta or {}, code or {}
        self.code_error, self.rung_error, self.code_tags, self.chain_reads = code_error, rung_error, [], 0

    def answer(self, target, cd, block):
        sel = cd[:4].hex()
        if sel in (bp.SEL_SYMBOL, bp.SEL_NAME):
            sym, nam = self.meta.get(target, ("TOK", "Token"))
            v = sym if sel == bp.SEL_SYMBOL else nam
            if v is None:
                return False, b""
            if isinstance(v, Raw):
                return True, bytes(v)
            return True, eth_abi.encode(["bytes" if isinstance(v, bytes) else "string"], [v])
        return super().answer(target, cd, block)

    def __call__(self, url, method, params):
        if method == "eth_getCode":
            self.code_tags.append(params[1])
            if self.code_error:
                raise bp.BPError("rpc_error", self.code_error)
            return self.code.get(params[0].lower(), "0x60")
        if method == "eth_chainId":
            self.chain_reads += 1
            if self.rung_error and self.chain_reads > 1:
                raise bp.BPError("rpc_error", self.rung_error)
        return super().__call__(url, method, params)


def ladder(tok, d, outs):
    """Direct via tok -> dollar token per rung: outs[i] dollar units (6 decimals) for FIND_RUNGS[i] whole tokens."""
    return {(tok, D, 10**d * k): (o, [(tok, D, 10**d * k)]) for k, o in zip(bp.FIND_RUNGS, outs) if o is not None}


def answer(cands, **extra):
    """A search answer from blazephoenix.xyz proposing cands on Base."""
    return {"ok": True, "chainId": 8453,
            "candidates": [{"address": a, "chainId": 8453, "sources": ["coingecko"]} for a in cands],
            "sources": [{"name": "coingecko", "ok": True}], **extra}


@pytest.fixture
def find(monkeypatch):
    for cid in bp.CHAINS:   # _secrets() reads every chain's RPC: none from the shell may leak into the scrub
        monkeypatch.delenv(bp._rpc_env(cid), raising=False)
    monkeypatch.setenv(bp._rpc_env(8453), "https://node.example")
    urls = []

    def make(api=None, plans=None, env=None, query="TOK", sources="centralized", **kw):
        n = FindNode(ladder(T, 18, [2_000_000, 2_000_000_000, 2_000_000_000_000]) if plans is None else plans, **kw)
        monkeypatch.setattr(bp, "rpc", n)
        r = answer([T]) if api is None else api

        def http(url, body=None, secret=None):
            urls.append(url)
            return r
        monkeypatch.setattr(bp, "_http", http)
        if env:
            monkeypatch.setenv(bp._rpc_env(8453), env)
        return n, bp.find_token("base", query, sources)
    make.urls = urls
    return make


# ---- one candidate: what is read, and at which block -----------------------------------------------------------

def test_one_candidate_is_read_on_the_node_and_labelled(find):  # mutant: M119 (omitted warning always)
    n, r = find()
    assert r["choice"] == bp.FIND_NO_CHOICE and r["candidateSource"] == "centralized" and r["basis"] == bp.FIND_BASIS
    assert r["warnings"] == [SEEN] and r["omitted"] == 0 and r["omittedAddresses"] == []
    assert "omittedNotMeasured" not in r and r["chainId"] == 8453 and r["query"] == "TOK"
    (c,) = r["candidates"]
    assert (c["address"], c["symbol"], c["name"], c["decimals"], c["hasCode"], c["rank"], c["label"]) == \
        (T, "TOK", "Token", 18, True, 1, bp.FIND_LABEL)
    assert "codeError" not in c
    assert (c["depth"]["status"], c["depth"]["usdValue"], c["depth"]["usd"]) == ("measured", str(2 * 10**12), "2000000")
    assert [g["amountIn"] for g in c["depth"]["rungs"]] == [str(10**18 * k) for k in bp.FIND_RUNGS]
    assert c["liquidity"]["status"] == c["lookalike"]["status"] == NM


def test_one_block_pinned_by_hash_for_every_read(find):
    # mutants: M120 (getCode at latest), M121 (rungs at latest), M122 (metadata at latest), M250 (rungs by number)
    # Red at a5092b2: usd_value re-read the header by number for every rung.
    n, r = find()
    num = int(r["candidates"][0]["blockNumber"])
    assert n.code_tags == [{"blockHash": n.hash_of(num, 0), "requireCanonical": True}]
    assert n.tags[0] == "latest" and n.tags.count("latest") == 1
    assert set(n.tags[1:]) == {"hash:" + hex(num)}   # one header read; every eth_call, the rungs' included, by its hash
    assert r["candidates"][0]["depth"]["blockNumber"] == str(num)


PIN_LOST = "your RPC stopped serving the block the probe is pinned to"


@pytest.mark.parametrize("reorg_after", [None, 1, 2, 4, 6])   # no reorg; before the first rung; between two rungs of
def test_a_reorg_at_the_same_height_never_mixes_blocks_in_one_answer(find, reorg_after):   # a; between a and b; on b
    # mutants: M250 (rungs by number), M251 (lost hash read as no via), M252 (lost hash retried on a new snapshot)
    # Red at a5092b2: every rung read after the reorg came from the block that replaced the probe's, at its height,
    # and b (deeper there) took the label. Aggregates: 1 is the metadata, then one per rung, a's three then b's three.
    a, b = X[0], X[1]
    before = {**ladder(a, 18, [1, 2, 3_000_000]), **ladder(b, 18, [4, 5, 1_000])}
    after = {**ladder(a, 18, [7, 8, 9]), **ladder(b, 18, [10**9, 10**9, 10**9])}
    n, r = find(api=answer([a, b]), plans=before, decimals={a: 18, b: 18}, reorg_after=reorg_after, reorg_plans=after)
    num = int(r["candidates"][0]["blockNumber"])
    got = {c["address"]: c for c in r["candidates"]}
    for i, tok in enumerate((a, b)):
        rungs = got[tok]["depth"]["rungs"]
        for j, (g, k) in enumerate(zip(rungs, bp.FIND_RUNGS)):
            read = 2 + 3 * i + j   # the aggregate this rung is
            if reorg_after is None or read <= reorg_after:
                assert (g["status"], g["usdValue"]) == ("measured", str(before[(tok, D, 10**18 * k)][0]))
            else:
                assert (g["status"], g["usdValue"], g.get("reason")) == (NM, None, PIN_LOST)
    labelled = [c["address"] for c in r["candidates"] if c.get("label")]
    assert labelled == ([a] if reorg_after != 1 else [])
    assert n.tags.count("latest") == 1 and set(n.tags[1:]) == {"hash:" + hex(num)}   # no other block, by number or hash


def _routed_rungs():
    """Each depth rung's direct route goes through X[0]: usd_value discovers that via and reads it again."""
    p = {}
    for k, o in zip(bp.FIND_RUNGS, [2_000_000, 2_000_000_000, 2_000_000_000_000]):
        amt = 10**18 * k
        p[(T, D, amt)] = (o, [(T, X[0], amt), (X[0], D, 10**6)])
        p[(T, X[0], amt)] = (10**24, [(T, X[0], amt)])   # worth more than the direct: the direct stays the min
    p[(X[0], D, 10**6)] = (4_000_000, [(X[0], D, 10**6)])
    return p


@pytest.mark.parametrize("routed, calls", [
    (False, [3, 6, 6, 6]),                    # no via discovered: one aggregate per rung
    (True, [3, 6, 6, 6, 6, 6, 6]),           # a discovered via: the 2nd aggregate reads only the vias (1 + 3 + 2)
])
def test_depth_reads_no_reference_ladder(find, routed, calls):
    # mutants: M185 (find reads the ladder), M186 (ladder off whenever a via is discovered)
    # Red at 62635c4: [3, 6, 10, 6, 12, 6, 12] and [3, 6, 12, 6, 14, 6, 14]. A depth is the usdValue of each rung,
    # never its marginal price: the reference ladder of usd_value is not read for it.
    n, r = find(plans=_routed_rungs() if routed else None)
    assert n.calls == calls
    d = r["candidates"][0]["depth"]
    assert (d["status"], d["usdValue"]) == ("measured", str(2 * 10**12))
    assert [g["usdValue"] for g in d["rungs"]] == ["2000000", "2000000000", "2000000000000"]


# ---- depth: rungs, decimals, the dollar token, no code ---------------------------------------------------------

@pytest.mark.parametrize("outs, best", [([5_000_000, 9_000_000_000, 7_000_000_000], "9000000000"),
                                        ([3, None, 1], "3"), ([None, None, 4], "4")])
def test_depth_is_the_largest_measured_rung(find, outs, best):  # mutant: M123 (smallest rung kept)
    n, r = find(plans=ladder(T, 18, outs))
    d = r["candidates"][0]["depth"]
    assert d["status"] == "measured" and d["usdValue"] == best
    assert [g["status"] for g in d["rungs"]] == [NM if o is None else "measured" for o in outs]
    assert all(g["reason"] == "no via measured at this block" for g in d["rungs"] if g["status"] == NM)


@pytest.mark.parametrize("d", [0, 6, 32])   # 32: the top rung is 1e38, still under 2**128 - 1
def test_rungs_are_whole_tokens_at_the_token_decimals(find, d):  # mutant: M124 (rungs at 18 decimals)
    n, r = find(plans=ladder(T, d, [1_000_000, 2_000_000, 3_000_000]), decimals={T: d})
    c = r["candidates"][0]
    assert c["decimals"] == d
    assert [g["amountIn"] for g in c["depth"]["rungs"]] == [str(10**d * k) for k in bp.FIND_RUNGS]
    assert [g["status"] for g in c["depth"]["rungs"]] == ["measured"] * 3 and c["depth"]["usdValue"] == "3000000"


def test_rung_past_uint128_is_refused_and_the_others_still_count(find):  # mutant: M123
    n, r = find(plans=ladder(T, 33, [1_000_000, 8_000_000, 9_000_000]), decimals={T: 33})
    g = r["candidates"][0]["depth"]["rungs"]
    assert [x["status"] for x in g] == ["measured", "measured", NM]
    assert g[2]["amountIn"] == str(10**39) and g[2]["usdValue"] is None and g[2]["reason"]
    assert r["candidates"][0]["depth"]["usdValue"] == "8000000"


def test_unknown_decimals_is_not_measured_and_not_labelled(find):
    # mutants: M125 (decimals None measured), M126 (label without a measurement)
    n, r = find(decimals={T: None})
    (c,) = r["candidates"]
    assert c["decimals"] is None and c["depth"]["status"] == NM and c["depth"]["rungs"] == []
    assert c["depth"]["reason"].startswith("decimals() did not answer") and "label" not in c and c["rank"] == 1


def test_the_dollar_token_is_not_a_depth(find):  # mutant: M127 (dollar token measured as its own depth)
    n, r = find(api=answer([D]), plans={})
    (c,) = r["candidates"]
    assert c["depth"]["status"] == NM and c["depth"]["reason"].startswith("the dollar token itself")
    assert c["depth"]["rungs"] == [] and "label" not in c


@pytest.mark.parametrize("code", ["0x", "0x0", ""])
def test_no_code_is_not_measured_and_reads_no_rung(find, code):  # mutant: M128 (code not checked)
    n, r = find(code={T: code})
    (c,) = r["candidates"]
    assert c["hasCode"] is False and "codeError" not in c and "label" not in c
    assert c["depth"] == {"status": NM, "usdValue": None, "usd": NM, "blockNumber": c["blockNumber"], "rungs": [],
                          "reason": "no contract code at this block"}
    assert hex(int(c["blockNumber"])) not in n.tags


# ---- text from the node and the search: the RPC key never comes back -------------------------------------------

def test_code_error_from_the_node_is_scrubbed(find):  # mutant: M129 (codeError not scrubbed)
    n, r = find(env=KEY_URL, code_error="bad key KEY0123456789abcdef")
    (c,) = r["candidates"]
    assert c["hasCode"] is None and "[redacted]" in c["codeError"] and "456789abcdef" not in c["codeError"].lower()
    assert c["depth"]["reason"] == c["codeError"] and c["depth"]["rungs"] == []


def test_rung_error_from_the_node_is_scrubbed(find):  # mutant: M130 (rung reason not scrubbed)
    n, r = find(env=KEY_URL, rung_error="see node.invalid/v3/KEY0123456789abcdef")
    d = r["candidates"][0]["depth"]
    assert d["status"] == NM and d["reason"] == "no rung measured at this block" and len(d["rungs"]) == 3
    for g in d["rungs"]:
        assert g["status"] == NM and "[redacted]" in g["reason"] and "456789abcdef" not in g["reason"].lower()


def test_controls_and_bidi_are_stripped_from_symbol_and_name(find):  # mutant: M131 (strip off)
    n, r = find(meta={T: ("US‮DC\n", "To​ken \x00")})
    (c,) = r["candidates"]
    assert (c["symbol"], c["name"]) == ("USDC", "Token")


@pytest.mark.parametrize("sym, want", [("KEY0123456789abcdef", "[redacted]"),
                                       ("go https://other.example/x?k=1 now", "go https://[redacted] now")])
def test_symbol_never_echoes_the_rpc_key_or_a_url(find, sym, want):  # mutants: M132 (no redaction), M133 (URL kept)
    n, r = find(env=KEY_URL, meta={T: (sym, "Token")})
    assert r["candidates"][0]["symbol"] == want


def test_text_withheld_when_a_credential_is_short(find):  # mutant: M132
    n, r = find(env=SHORT_URL)
    (c,) = r["candidates"]
    assert c["symbol"] == c["name"] == bp.FIND_WITHHELD and c["sources"] == [bp.FIND_WITHHELD]


@pytest.mark.parametrize("pad", [46, 50, 54])   # the key ends at 65, 69, 73: past the cut; "[redacted]" still fits
def test_text_scrubbed_before_it_is_cut(find, pad):  # mutant: M134 (cut before the scrub)
    n, r = find(env=KEY_URL, meta={T: ("x" * pad + "KEY0123456789abcdef", "Token")})
    assert r["candidates"][0]["symbol"] == "x" * pad + "[redacted]"


@pytest.mark.parametrize("size, kept", [(63, 63), (64, 64), (65, 64), (500, 64)])
def test_text_cut_to_64_characters(find, size, kept):  # mutant: M135 (cap 65)
    n, r = find(meta={T: ("y" * size, "Token")})
    assert r["candidates"][0]["symbol"] == "y" * kept


@pytest.mark.parametrize("raw", [b"\xff\xfeTOK", Raw(b"TOK".ljust(32, b"\0")), None])   # bad UTF-8, bytes32, revert
def test_symbol_that_is_not_a_utf8_string_is_none(find, raw):  # mutant: M158 (bad UTF-8 decoded with replacement)
    n, r = find(meta={T: (raw, "Token")})
    (c,) = r["candidates"]
    assert c["symbol"] is None and c["name"] == "Token" and c["depth"]["status"] == "measured"


# ---- ranking and the label: a proposal is never a pick ---------------------------------------------------------

def test_a_tie_at_the_top_has_no_label(find):  # mutant: M136 (tie labelled)
    a, b = X[0], X[1]
    n, r = find(api=answer([a, b]), plans={**ladder(a, 18, [1, 2, 3_000_000]), **ladder(b, 18, [1, 2, 3_000_000])},
                decimals={a: 18, b: 18})
    assert [c["rank"] for c in r["candidates"]] == [1, 2] and all("label" not in c for c in r["candidates"])
    assert {c["depth"]["usdValue"] for c in r["candidates"]} == {"3000000"}


def test_ranked_by_depth_and_only_the_deepest_is_labelled(find):
    # mutants: M137 (every candidate may be labelled), M138 (ascending), M139 (not measured first)
    eoa, small, big = X[0], X[1], X[2]   # proposed shallowest first: the sort has to reorder them
    n, r = find(api=answer([eoa, small, big]),
                plans={**ladder(small, 18, [1_000, 2_000, 3_000]), **ladder(big, 18, [10**6, 10**9, 10**12])},
                decimals={eoa: 18, small: 18, big: 18}, code={eoa: "0x"})
    assert [c["address"] for c in r["candidates"]] == [big, small, eoa]
    assert [c["rank"] for c in r["candidates"]] == [1, 2, 3]
    assert [c.get("label") for c in r["candidates"]] == [bp.FIND_LABEL, None, None]


# ---- candidates past the cap: reported, never dropped ----------------------------------------------------------

def test_candidates_past_the_cap_are_reported_never_dropped(find):
    # mutants: M140 (cap 11), M141 (excess not counted), M142 (excess not in omittedNotMeasured)
    ys = ["0x%040x" % (0xc0 + i) for i in range(3)]
    n, r = find(api=answer(X[:12], omitted=3, omittedAddresses=ys, omittedNotMeasured=ys[:1]), plans={})
    assert [c["address"] for c in r["candidates"]] == X[:10]
    assert r["omitted"] == 5 and r["omittedAddresses"] == X[10:12] + ys
    assert r["omittedNotMeasured"] == X[10:12] + ys[:1]
    assert r["warnings"] == [SEEN, "5 more candidate(s) not shown: see omittedAddresses "
                                   "(3 of them not measured by the source)"]


@pytest.mark.parametrize("cands, extra, want", [(X[:1], {}, "absent"), (X[:1], {"omittedNotMeasured": []}, []),
                                                (X[:11], {"omittedNotMeasured": []}, [X[10]])])
def test_not_measured_by_the_source_is_absent_only_when_the_source_says_nothing(find, cands, extra, want):
    # mutants: M142, M143 (key always), M144 (empty list dropped)
    n, r = find(api=answer(cands, **extra), plans={})
    if want == "absent":
        assert "omittedNotMeasured" not in r
    else:
        assert r["omittedNotMeasured"] == want
    one = "1 more candidate(s) not shown: see omittedAddresses (1 of them not measured by the source)"
    assert r["warnings"] == ([SEEN] if len(cands) <= bp.FIND_MAX else [SEEN, one])


# ---- the query and the source: what leaves the machine ---------------------------------------------------------

def test_only_the_chain_and_the_query_leave_the_machine(find):  # mutant: M145 (query not trimmed)
    n, r = find(env=KEY_URL, query="  Wrapped Ether  ")
    assert find.urls == [bp.API + "/api/token/find?chain=8453&query=Wrapped+Ether"] and r["query"] == "Wrapped Ether"


@pytest.mark.parametrize("query", ["a", "a" * 100])
def test_query_at_the_bounds_is_accepted(find, query):  # mutant: M146 (100 characters refused)
    n, r = find(query=query)
    assert r["query"] == query


@pytest.mark.parametrize("query", ["", "   ", "a" * 101, None, 7])
def test_query_out_of_range_is_refused_before_it_leaves(find, query):  # mutant: M147 (empty query sent)
    with pytest.raises(bp.BPError) as e:
        find(query=query)
    assert e.value.code == "bad_request" and find.urls == []


@pytest.mark.parametrize("sources", ["onchain", "both", None, " OnChain "])
def test_onchain_discovery_is_refused_not_faked(find, sources):
    # mutants: M148 (onchain falls through), M149 (sources case-sensitive)
    with pytest.raises(bp.BPError) as e:
        find(sources=sources)
    assert e.value.code == "onchain_discovery_unavailable" and find.urls == []


def test_centralized_is_read_whatever_its_case(find):  # mutant: M149
    n, r = find(sources=" Centralized ")
    assert r["candidateSource"] == "centralized"


@pytest.mark.parametrize("sources", ["dex", "", "centralised"])
def test_unknown_sources_are_refused(find, sources):  # mutant: M150 (any source read as centralized)
    with pytest.raises(bp.BPError) as e:
        find(sources=sources)
    assert e.value.code == "bad_request" and find.urls == []


def test_a_node_on_another_chain_is_refused_before_the_query_leaves(find):  # mutant: M151 (chain of the node)
    with pytest.raises(bp.BPError) as e:
        find(chain=10)
    assert e.value.code == "rpc_wrong_chain" and find.urls == []


# ---- the search answer is checked, never trusted ---------------------------------------------------------------

@pytest.mark.parametrize("api, code", [
    ({"ok": False, "error": "busy"}, "source_error"),
    ("not an object", "source_error"),
    ({**answer([T]), "chainId": 10}, "source_mismatch"),                                          # M152
    ({**answer([T]), "candidates": [{"address": T, "chainId": 10, "sources": []}]}, "source_mismatch"),  # M153
    ({**answer([T]), "candidates": [{"address": T, "chainId": 8453}] * 2}, "source_mismatch"),     # M154
    ({**answer([T]), "candidates": [{"address": "0x1234", "chainId": 8453}]}, "source_mismatch"),
    ({**answer([T]), "omittedAddresses": ["nope"]}, "source_mismatch"),
])
def test_a_search_answer_that_does_not_hold_is_refused(find, api, code):
    # mutants: M152 (chain of the answer), M153 (chain of a candidate), M154 (duplicate accepted)
    with pytest.raises(bp.BPError) as e:
        find(api=api)
    assert e.value.code == code


def test_search_error_text_never_echoes_the_rpc_key(find):  # mutant: M155 (search error not scrubbed)
    with pytest.raises(bp.BPError) as e:
        find(env=KEY_URL, api={"ok": False, "error": "upstream KEY0123456789abcdef down"})
    assert e.value.code == "source_error" and "[redacted]" in str(e.value)
    assert "456789abcdef" not in str(e.value).lower()


def test_a_failed_source_is_a_warning_and_its_error_is_scrubbed(find):
    # mutants: M156 (failed source silent), M157 (source error not scrubbed)
    api = answer([T], failedSources=["dexscreener"],
                 sources=[{"name": "coingecko", "ok": True},
                          {"name": "dexscreener", "ok": False, "error": "key KEY0123456789abcdef"}])
    n, r = find(env=KEY_URL, api=api)
    assert r["warnings"] == [SEEN, "source dexscreener failed: its proposals are missing"]
    assert r["sources"][0] == {"name": "coingecko", "ok": True}
    s = r["sources"][1]
    assert s["ok"] is False and "[redacted]" in s["error"] and "456789abcdef" not in s["error"].lower()


# ---- the tool: manifest, registration, schema, handler --------------------------------------------------------

def _plugin(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_tool_is_in_the_manifest_and_registered():
    mod = _plugin("bpplugin_find")
    assert "  - blazephoenix_find_token\n" in (ROOT / "plugin.yaml").read_text()
    got = {}
    mod.register(type("C", (), {"register_tool": lambda self, **k: got.update({k["name"]: k})})())
    t = got["blazephoenix_find_token"]
    assert t["schema"] is mod.FIND and t["handler"] is mod.find_token and t["toolset"] == "blazephoenix"
    props = mod.FIND["parameters"]["properties"]
    assert set(props) == {"chain", "query", "sources"} and mod.FIND["parameters"]["required"] == ["query"]
    assert props["sources"]["enum"] == ["onchain", "centralized"]   # only values the tool answers


def test_handler_default_is_refused_with_no_request(monkeypatch):
    mod = _plugin("bpplugin_find_default")
    for cid in bp.CHAINS:
        monkeypatch.delenv(bp._rpc_env(cid), raising=False)

    def no_io(*a, **k):
        raise AssertionError("no request may leave on a refusal")
    monkeypatch.setattr(mod.bp, "_http", no_io)
    monkeypatch.setattr(mod.bp, "rpc", no_io)
    out = json.loads(mod.find_token({"query": "USDC"}))
    assert out["ok"] is False and out["code"] == "onchain_discovery_unavailable"
    out = json.loads(mod.find_token({"query": "USDC", "sources": "centralized"}))
    assert out == {"ok": False, "code": "rpc_required", "error": out["error"]}   # no node: nothing leaves


def test_handler_passes_chain_query_and_sources(find, monkeypatch):
    mod = _plugin("bpplugin_find_args")
    monkeypatch.setattr(mod, "bp", bp)
    find()   # installs the fake node and search on bp
    out = json.loads(mod.find_token({"chain": "base", "query": " TOK ", "sources": "centralized"}))
    assert out["ok"] is True and out["result"]["query"] == "TOK" and out["result"]["chainId"] == 8453
    assert out["result"]["candidates"][0]["address"] == T


# ---- chain ids in the search answer: an int, never a bool or a float that compares equal ---------------------------

@pytest.mark.parametrize("cid,chain_id", [(1, True), (1, 1.0), (8453, 8453.0)])
def test_find_refuses_an_answer_chain_id_that_is_not_an_int(monkeypatch, cid, chain_id):  # mutant: M159, M161, red on f562351
    monkeypatch.setattr(bp, "_http", lambda url, body=None, secret=None: {"ok": True, "chainId": chain_id, "candidates": []})
    with pytest.raises(bp.BPError) as e:
        bp._find_api(cid, "TOK")
    assert e.value.code == "source_mismatch" and "answered for another chain" in str(e.value)


@pytest.mark.parametrize("cid,chain_id", [(1, True), (1, 1.0), (8453, 8453.0)])
def test_find_refuses_a_candidate_chain_id_that_is_not_an_int(monkeypatch, cid, chain_id):  # mutant: M159, M162, red on f562351
    body = {"ok": True, "chainId": cid, "candidates": [{"address": T, "chainId": chain_id, "sources": []}]}
    monkeypatch.setattr(bp, "_http", lambda url, body_=None, secret=None: body)
    with pytest.raises(bp.BPError) as e:
        bp._find_api(cid, "TOK")
    assert e.value.code == "source_mismatch" and "proposed a token on another chain" in str(e.value)


def test_find_accepts_int_chain_ids(monkeypatch):
    body = {"ok": True, "chainId": 1, "candidates": [{"address": T, "chainId": 1, "sources": []}]}
    monkeypatch.setattr(bp, "_http", lambda url, body_=None, secret=None: body)
    assert bp._find_api(1, "TOK")["candidates"][0]["address"] == T
