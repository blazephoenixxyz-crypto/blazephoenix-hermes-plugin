"""Offline tests of the marginal USD price: the reference ladder read at small sizes of the token, and what it
says of the amount (marginalUnitPrice, marginalUsdValue, marginalUsd, impactBps, reference).

The parity vector tests/fixtures/usd-marginal-parity.json is a byte-for-byte copy of the SDK's: the same readings
must give the same fields in the SDK, the API and this plugin. Each test names the mutant that turns it red
(see tests/mutants.py)."""
import importlib.util
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bp  # noqa: E402

pytest.importorskip("eth_abi")

# Load the fake node without importing test_usd as a test module (pytest would collect its tests twice).
_spec = importlib.util.spec_from_file_location("_usd_node", ROOT / "tests" / "test_usd.py")
_usd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_usd)
T, D, W, E18, BLOCK, Node = _usd.T, _usd.D, _usd.W, _usd.E18, _usd.BLOCK, _usd.Node
preview, error, KEY_URL = _usd.preview, _usd.error, _usd.KEY_URL
NM = bp.NOT_MEASURED

PARITY = json.loads((ROOT / "tests" / "fixtures" / "usd-marginal-parity.json").read_text())
CASES = {c["name"].split(":")[0]: c for c in PARITY["cases"]}
DERIVED = [k for k in CASES if k != "reference sizes that are not the derived ones"]


@pytest.fixture
def node(monkeypatch):
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://node.example")

    def make(plans, **kw):
        n = Node(plans, **kw)
        monkeypatch.setattr(bp, "rpc", n)
        return n
    return make


def answer(leg):
    """The Multicall3 result of one fixture leg: a previewPlan of one hop, or the revert of its error text."""
    if "error" in leg:
        return False, "0x" + error(leg["error"]).hex()
    a, b, amt = leg["tokenIn"].lower(), leg["tokenOut"].lower(), int(leg["amountIn"])
    return True, "0x" + preview(int(leg["netOut"]), [(a, b, amt)]).hex()


def vias_of(vias):
    specs = [([t.lower() for t in v["path"]], [(g["tokenIn"].lower(), g["tokenOut"].lower(), int(g["amountIn"]))
                                               for g in v["legs"]]) for v in vias]
    return bp._vias_from([answer(g) for v in vias for g in v["legs"]], specs)[0]


def from_readings(r):
    """The pure path: fixture readings -> via objects -> usd_marginal, no RPC."""
    vias = vias_of(r["vias"])
    got = [int(v["usd"]) for v in vias if v["status"] == "measured"]
    usd = min(got) if got else None
    rungs = [(int(x["amountIn"]), vias_of(x["vias"])) for x in r["reference"]]
    return usd, bp.usd_marginal(r["token"].lower(), int(r["amountIn"]), r["tokenDecimals"], r["dollarDecimals"],
                                usd, rungs)


def check(expect, usd, out):
    ref = out["reference"]
    assert (str(usd) if usd is not None else None) == expect["usdValue"]
    assert (ref["chosen"], ref["final"]) == (expect["chosen"], expect["final"])
    e18 = expect["marginalPriceE18"]
    assert out["marginalUnitPrice"] == (bp.format_units(int(e18), 18) if e18 is not None else NM)
    assert out["marginalUsdValue"] == expect["marginalUsdValue"] and out["impactBps"] == expect["impactBps"]
    mv = expect["marginalUsdValue"]
    assert out["marginalUsd"] == (bp.format_units(int(mv), 6) if mv is not None else NM)


# ---- constants and the ladder sizes ----------------------------------------------------------------

def test_ladder_constants_are_the_sdk_ones():
    c = PARITY["constants"]
    assert (bp.USD_PROBE_DIVISOR, bp.USD_LADDER_STEP, bp.USD_LADDER_RUNGS) == (
        int(c["probeDivisor"]), int(c["ladderStep"]), c["ladderRungs"])


@pytest.mark.parametrize("dt,amt,want", [
    (18, 10**30, [10**14, 10**17, 10**20, 10**23]),           # every rung below the amount
    (18, E18, [10**14, 10**17, E18]),                         # capped at the amount, which ends the ladder
    (18, 10**17, [10**14, 10**17]),                           # a rung equal to the amount ends it
    (18, 10**17 + 1, [10**14, 10**17, 10**17 + 1]),           # +1 above a rung: one capped rung more
    (18, 1, [1]),                                             # one base unit: never larger than the amount
    (6, 1, [1]),
    (6, 10**12, [100, 10**5, 10**8, 10**11]),
    (4, 10**12, [1, 1000, 10**6, 10**9]),                     # the probe is exactly one base unit
    (3, 10**12, [100, 10**5, 10**8]),                         # the probe rounds to 0: skipped, the next rungs kept
    (0, 10**12, [100, 10**5]),                                # two rungs round to 0     (mutant M176: continue -> break)
    (0, 50, [50]),                                            # first non-zero rung capped
    (255, 2**128 - 1, [2**128 - 1]),                          # the largest uint8 decimals
])
def test_reference_sizes(dt, amt, want):  # mutants: M174 (cap dropped), M176 (continue -> break)
    assert bp.usd_reference_sizes(dt, amt) == want


@pytest.mark.parametrize("dt", [None, -1, 256, 10**6, "18", 18.0])
def test_reference_sizes_outside_uint8_are_none(dt):  # mutant: M177 (uint8 range check dropped)
    assert bp.usd_reference_sizes(dt, 10**30) == []


# ---- the parity vector (pure, no RPC) --------------------------------------------------------------

def test_parity_fixture_is_the_sdk_copy():
    assert len(PARITY["cases"]) == 10 and len(CASES) == 10


@pytest.mark.parametrize("name", list(CASES))
def test_parity_case(name):  # mutants: M172 (marginal := usd / amt), M173 (>= STEP), M175 (size check), M178 (min -> max), M179 (Fraction -> //)
    c = CASES[name]
    usd, out = from_readings(c["readings"])
    check(c["expect"], usd, out)


def test_reference_reasons():  # mutants: M34 (decimals guard), M175 (size check)
    _, out = from_readings(CASES["decimals unknown"]["readings"])
    assert out["reference"]["reason"] == "the token's decimals() failed: no reference size"
    _, out = from_readings(CASES["reference sizes that are not the derived ones"]["readings"])
    assert out["reference"]["reason"] == "the reference readings are not the reference sizes for these decimals"
    _, out = from_readings(CASES["no price"]["readings"])
    assert out["reference"]["reason"] == "no reference rung measured"


# ---- the rung choice, at its boundaries -------------------------------------------------------------

def rung(size, usd, tok=T, amount=None):
    leg = {"tokenIn": tok, "tokenOut": D, "amountIn": str(size if amount is None else amount), "out": str(usd)}
    return size, [{"path": [tok, D], "legs": [leg], "status": "measured", "usd": str(usd)}]


SIZES = bp.usd_reference_sizes(18, 10**30)


@pytest.mark.parametrize("first,chosen,final", [
    (bp.USD_LADDER_STEP - 1, 1, True), (bp.USD_LADDER_STEP, 0, True), (bp.USD_LADDER_STEP + 1, 0, True)])
def test_a_rung_of_exactly_step_is_final(first, chosen, final):  # mutant: M173 (>= -> >)
    rungs = [rung(SIZES[0], first), rung(SIZES[1], 10**6)] + [rung(s, 10**9) for s in SIZES[2:]]
    ref = bp.usd_marginal(T, 10**30, 18, 6, None, rungs)["reference"]
    assert (ref["chosen"], ref["final"]) == (chosen, final)


def test_no_final_rung_takes_the_highest_measured():  # mutant: M180 (lowest measured rung)
    rungs = [rung(s, 10 + i) for i, s in enumerate(SIZES)]
    out = bp.usd_marginal(T, 10**30, 18, 6, None, rungs)
    assert (out["reference"]["chosen"], out["reference"]["final"]) == (3, False)
    assert out["marginalUsdValue"] == str(10**30 * 13 // SIZES[3])


@pytest.mark.parametrize("tok,amount,why", [
    (W, None, "a reference via is not read at its rung size"),        # read from another token  (mutant M182)
    (T, SIZES[1] + 1, "a reference via is not read at its rung size"),  # read at another size   (mutant M181)
])
def test_a_rung_read_elsewhere_is_not_a_reference(tok, amount, why):  # mutants: M181, M182
    rungs = [rung(s, 10**6) for s in SIZES]
    rungs[1] = rung(SIZES[1], 10**6, tok=tok, amount=amount)
    out = bp.usd_marginal(T, 10**30, 18, 6, None, rungs)
    assert (out["reference"]["chosen"], out["reference"]["reason"], out["marginalUnitPrice"]) == (None, why, NM)


def test_impact_truncates_toward_zero_both_signs():  # mutant: M179 (Fraction -> //)
    amt = 10**18
    sizes = bp.usd_reference_sizes(18, amt)
    rungs = [rung(sizes[0], 3)] + [rung(s, 10**9) for s in sizes[1:]]   # rung 0 not final: rung 1, 1e17 -> 1e9, marginal 1e10
    assert bp.usd_marginal(T, amt, 18, 6, 10**10 + 1, rungs)["impactBps"] == 0   # -0.000001 bps -> 0, never -1
    assert bp.usd_marginal(T, amt, 18, 6, 10**10 - 10**6 - 1, rungs)["impactBps"] == 1   # 1.000001 -> 1
    assert bp.usd_marginal(T, amt, 18, 6, 10**10 + 10**6 + 1, rungs)["impactBps"] == -1  # -1.000001 -> -1, never -2


@pytest.mark.parametrize("amt, size, ref_usd, usd, mv, bps", [
    (3, 2, 1001, 1500, "1501", 9),     # exact marginal 1501.5: 9 bps, where the rounded 1501 would give 6
    (3, 2, 1001, 1502, "1501", -3),    # exit above the marginal: -3.33 bps -> -3, the rounded 1501 would give -6
    (4, 2, 1001, 2000, "2002", 9),     # an integer marginal: both readings agree (the test is not red by construction)
])
def test_impact_is_read_against_the_unrounded_marginal_value(amt, size, ref_usd, usd, mv, bps):  # mutant: M188
    out = bp._marginal_at(amt, 18, 6, usd, size, ref_usd)
    assert (out["marginalUsdValue"], out["impactBps"]) == (mv, bps)


# ---- end to end: the same readings served by a node --------------------------------------------------

def plans_of(r):
    plans = {}
    for v in r["vias"] + [v for x in r["reference"] for v in x["vias"]]:
        for g in v["legs"]:
            key = (g["tokenIn"].lower(), g["tokenOut"].lower(), int(g["amountIn"]))
            p = error(g["error"]) if "error" in g else (int(g["netOut"]), [key])
            assert plans.setdefault(key, p) == p, key   # one block: one answer per leg
    return plans


@pytest.mark.parametrize("name", DERIVED)
def test_parity_case_end_to_end(node, name):  # mutants: M40, M64 (ladder not pinned), M183 (no WETH leg in a rung)
    c = CASES[name]
    r = c["readings"]
    tok = r["token"].lower()
    n = node(plans_of(r), decimals={tok: r["tokenDecimals"]})
    out = bp.usd_value("base", tok, r["amountIn"])
    check(c["expect"], int(out["usdValue"]) if out["usdValue"] else None, out)
    assert out["unitPrice"] == out["marginalUnitPrice"]   # unitPrice is the marginal price, never usdValue / amountIn
    assert [x["amountIn"] for x in out["reference"]["rungs"]] == [x["amountIn"] for x in r["reference"]]
    assert set(n.tags[1:]) == {"hash:" + hex(BLOCK + 1)}   # every read in one block, pinned by its hash
    assert len(n.calls) == (2 if r["reference"] else 1)


def test_one_million_weth_is_valued_at_its_exit_not_at_the_marginal(node):  # mutant: M172 (marginal := usd / amt)
    c = CASES["huge"]
    node(plans_of(c["readings"]))
    out = bp.usd_value("base", "WETH", c["readings"]["amountIn"])
    assert (out["usdValue"], out["marginalUsdValue"], out["impactBps"]) == ("8303763558656", "1644570000000000", 9949)
    assert out["unitPrice"] == "1644.57" and out["marginalUsd"] == "1644570000"


def test_dollar_token_is_its_own_marginal(node):  # mutant: M47 (identity)
    n = node({})
    out = bp.usd_value("base", "USDC", "2500000")
    assert (out["marginalUnitPrice"], out["marginalUsdValue"], out["marginalUsd"], out["impactBps"]) == (
        "1", "2500000", "2.5", 0)
    assert out["reference"] is None and n.calls == [2]   # no ladder read for the dollar token


def test_unknown_decimals_reads_no_ladder(node):  # mutant: M34 (decimals guard)
    p = plans_of(CASES["decimals unknown"]["readings"])
    tok = CASES["decimals unknown"]["readings"]["token"].lower()
    n = node(p, decimals={tok: None})
    out = bp.usd_value("base", tok, CASES["decimals unknown"]["readings"]["amountIn"])
    assert out["reference"]["reason"] == "the token's decimals() failed: no reference size"
    assert (out["usdValue"], out["unitPrice"], out["impactBps"], n.calls) == ("2000000", NM, None, [6])


@pytest.mark.parametrize("text", ["bad key KEY0123456789abcdef", "see node.invalid/v3/KEY0123456789abcdef"])
def test_a_rung_revert_never_echoes_the_rpc_key(node, monkeypatch, text):  # mutant: M184 (rung vias not scrubbed)
    plans = _usd.parity_plans()
    plans[(T, D, 10**14)] = error(text)
    node(plans)
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", KEY_URL)
    out = bp.usd_value("base", T, str(2 * E18))
    reason = out["reference"]["rungs"][0]["vias"][0]["reason"]
    assert reason.startswith("call reverted: Error(") and "[redacted]" in reason
    assert "456789abcdef" not in json.dumps(out).lower()


# ---- what the docs say of the block pin and of the impact is what the code does -----------------------

def test_node_ignoring_the_block_hash_is_an_rpc_error_never_a_value(node):  # mutant: M39 (answer block not checked)
    node(_usd.parity_plans(), honour_pin=False)   # takes the hash, answers at another block
    with pytest.raises(bp.BPError) as e:
        bp.usd_value("base", T, str(2 * E18))
    assert e.value.code == "rpc_error" and "requested block" in str(e.value)   # the first aggregate, no user block either


def _docs():
    spec = importlib.util.spec_from_file_location("bpplugin_usd_docs", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bpplugin_usd_docs"] = mod
    spec.loader.exec_module(mod)
    return {"llms.txt": (ROOT / "llms.txt").read_text(), "README.md": (ROOT / "README.md").read_text(),
            "tool description": mod.USD["description"]}


def test_docs_do_not_claim_one_call_nor_a_rounded_impact():  # guards the docs: red against the old wording (the code mutants cannot reach the docs)
    for name, text in _docs().items():
        text = " ".join(text.split())
        assert "single Multicall3" not in text and "all in one Multicall3" not in text and "all inside one Multicall3" not in text, name
        assert "usdValue / marginalUsdValue)" not in text, name
    for name in ("llms.txt", "README.md"):
        text = " ".join(_docs()[name].split())
        assert "or the node does not take `blockHash`" not in text, name
        assert "`rpc_error`" in text and "rejects `blockHash`" in text, name
        assert "rounded down; `impactBps` = (1 - usdValue / m) × 10,000, where m is that same value unrounded" in text, name
