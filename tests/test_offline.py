"""Offline tests: ABI codec, selectors, Phoenix Check and calldata verification. No network.

Each test names the mutant that turns it red (see tests/mutants.py, which runs them)."""

import copy
import json
import pathlib
import random
import re
import socket
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bp  # noqa: E402

FX = json.loads((ROOT / "tests/fixtures/base_weth_usdc.json").read_text())
REQ = FX["request"]
NOW = int(REQ["deadline"]) - 120          # the moment the fixture was prepared
TIN, TOUT = REQ["tokenIn"].lower(), REQ["tokenOut"].lower()
AMT, MIN, RCP = int(REQ["amountIn"]), int(REQ["userMinOut"]), REQ["recipient"].lower()
PV = dict(zip(bp.PV_FIELDS, bp.abi_decode(bp.PREVIEW_OUT, bytes.fromhex(FX["result"][2:]), strict=False)[0]))


@pytest.fixture(autouse=True)
def _no_provider_network(monkeypatch):
    """Offline means offline: a mutant that reaches the third-party providers (TP1) gets a transport
    that refuses at once instead of a live HTTP request."""
    def refuse(url, headers, timeout_s):
        raise OSError("offline test: no provider network")
    monkeypatch.setattr(bp._tp(), "http_get", refuse)


@pytest.fixture(autouse=True)
def _no_socket(monkeypatch):
    """No test here opens a connection. Name resolution and connect are refused and recorded, and a test
    that tried fails at teardown even when the code under test swallowed the refusal (read_exact turns a
    failed read into None, so a refusal alone would stay green)."""
    tried = []

    def refuse(name):
        def call(*a, **k):
            tried.append(f"{name}{a[1:2] if name == 'connect' else a[:1]}")
            raise OSError("offline test: no network")
        return call
    monkeypatch.setattr(socket, "getaddrinfo", refuse("getaddrinfo"))
    monkeypatch.setattr(socket, "create_connection", refuse("create_connection"))
    monkeypatch.setattr(socket.socket, "connect", refuse("connect"))
    yield tried
    assert not tried, f"offline test reached for the network: {tried}"


def verify(tx=None, **kw):
    args = dict(token_in=TIN, token_out=TOUT, amount_in=AMT, recipient=RCP, min_out=MIN,
                deadline=int(REQ["deadline"]), route=PV["route"], approval=FX["approval"], now=NOW)
    args.update(kw)
    return bp.verify_swap(8453, tx or FX["tx"], **args)


def refused(tx=None, **kw):
    with pytest.raises(bp.BPError) as e:
        verify(tx, **kw)
    assert e.value.code == "calldata_mismatch"
    return str(e.value)


# ---- codec: differential against eth-abi (test-only dependency) -------------------------------

def _type_str(t):
    if isinstance(t, str):
        return t
    if isinstance(t, tuple):
        return _type_str(t[0]) + "[]"
    return "(" + ",".join(_type_str(x) for x in t) + ")"


def _rand(t, r):
    if isinstance(t, tuple):
        return [_rand(t[0], r) for _ in range(r.choice([0, 1, 2, 3]))]
    if isinstance(t, list):
        return [_rand(x, r) for x in t]
    if t == "address":
        return "0x%040x" % r.getrandbits(160)
    if t == "bytes32":
        return "0x%064x" % r.getrandbits(256)
    if t == "bool":
        return r.random() < 0.5
    if t == "int24":
        return r.choice([-(1 << 23), -1, 0, 1, (1 << 23) - 1, r.randint(-(1 << 23), (1 << 23) - 1)])
    bits = int(t[4:])
    return r.choice([0, 1, (1 << bits) - 1, r.getrandbits(bits)])


def _norm(v):  # eth-abi returns checksummed addresses, bytes32 as bytes, tuples
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    if isinstance(v, bytes):
        return "0x" + v.hex()
    if isinstance(v, str):
        return v.lower()
    return v


@pytest.mark.parametrize("seed", range(200))
def test_codec_matches_eth_abi_on_random_routes(seed):  # mutant: M1 (array offset), M2 (head size)
    eth_abi = pytest.importorskip("eth_abi")
    r = random.Random(seed)
    v = _rand(bp.SWAP_IN, r)
    ts = [_type_str(x) for x in bp.SWAP_IN]
    ref = eth_abi.encode(ts, [_to_eth(x, t) for x, t in zip(v, bp.SWAP_IN)])
    assert bp._enc(bp.SWAP_IN, v) == ref
    assert bp.abi_decode(bp.SWAP_IN, ref) == v
    assert _norm(eth_abi.decode(ts, ref)) == _norm(v)


def _to_eth(v, t):
    if isinstance(t, tuple):
        return [_to_eth(x, t[0]) for x in v]
    if isinstance(t, list):
        return tuple(_to_eth(x, y) for x, y in zip(v, t))
    if t == "bytes32":
        return bytes.fromhex(v[2:])
    if t == "address":
        from eth_utils import to_checksum_address
        return to_checksum_address(v)
    return v


def test_live_fixture_decodes_like_the_hosted_decode():  # mutant: M3 (PV_FIELDS order)
    assert str(PV["netOut"]) == FX["amountOut"] and str(PV["grossOut"]) == FX["grossAmountOut"]
    assert PV["canExecute"] is True and bp.route_consistent(PV["route"], TIN, TOUT)


@pytest.mark.parametrize("bad,why", [
    ("0x" + "01" + "00" * 31, "dirty address"), ("0x" + "00" * 31 + "02", "dirty bool")])
def test_dirty_words_are_refused(bad, why):  # mutant: M4 (drop dirty-word checks)
    t = "address" if "address" in why else "bool"
    with pytest.raises(bp.BPError):
        bp._scalar(t, int(bad, 16))


def test_ranges_of_small_ints():  # mutant: M5 (drop range check)
    assert bp._scalar("uint24", (1 << 24) - 1) == (1 << 24) - 1
    with pytest.raises(bp.BPError):
        bp._scalar("uint24", 1 << 24)
    assert bp._scalar("int24", (1 << 256) - 1) == -1
    with pytest.raises(bp.BPError):
        bp._scalar("int24", 1 << 23)


def test_hostile_array_length_and_truncation_fail_fast():
    with pytest.raises(bp.BPError):
        bp.abi_decode([("uint256",)], (32).to_bytes(32, "big") + (1 << 200).to_bytes(32, "big"))
    with pytest.raises(bp.BPError):
        bp.abi_decode(bp.SWAP_IN, bytes.fromhex(FX["tx"]["data"][10:])[:-1])


def test_selectors_match_their_signatures():  # mutant: M6 (wrong selector constant)
    keccak = pytest.importorskip("Crypto.Hash.keccak")
    def sel(sig):
        return keccak.new(digest_bits=256, data=sig.encode()).hexdigest()[:8]
    route = _type_str(bp.ROUTE)
    assert sel("previewPlanWithMinOut(address,address,uint256,uint256)") == bp.SEL_PREVIEW
    assert sel(f"swapExactIn({route},uint256,uint256,address,uint256)") == bp.SEL_SWAP
    assert FX["tx"]["data"][2:10] == bp.SEL_SWAP


# ---- verification: the honest calldata passes, every tamper is refused ------------------------

def test_honest_calldata_passes():
    out = verify()
    assert out["ok"] and out["userMinOut"] == str(MIN) and "route equals your node's preview" in out["checked"]


def test_every_single_byte_tamper_is_refused():  # mutant: M7 (drop route equality), M8 (non-strict decode)
    """Each of the 2308 bytes, flipped one bit at a time, is refused, with one designed exception:
    a tamper that only RAISES userMinOut passes, because a higher minimum can only make the swap
    revert, never pay less (monotone against whoever lies)."""
    data = bytearray.fromhex(FX["tx"]["data"][2:])
    passed = []
    for i in range(len(data)):
        t = bytearray(data)
        t[i] ^= 0x01
        try:
            verify({**FX["tx"], "data": "0x" + t.hex()})
            passed.append(i)
        except bp.BPError:
            pass
    for i in passed:
        assert 4 + 64 <= i < 4 + 96, f"byte {i} tamper accepted outside userMinOut"
        t = bytearray(data)
        t[i] ^= 0x01
        assert int.from_bytes(t[68:100], "big") > MIN


def test_intent_tampers_are_refused_without_the_route():
    """Standalone verification (no route known) still refuses any change to the user's intent."""
    d = FX["tx"]["data"]
    words = {1: AMT + 1, 2: MIN - 1, 3: int("beef", 16), 4: int(REQ["deadline"]) + 1}
    for word, value in words.items():                          # amountIn, userMinOut, recipient, deadline
        k = 2 + 8 + word * 64
        bad = d[:k] + "%064x" % value + d[k + 64:]
        refused({**FX["tx"], "data": bad}, route=None)


@pytest.mark.parametrize("field,value", [
    ("to", "0x7262e7483ab6f0db7b8f90eC3a9de3B02Ab36F6A"),  # a real Router, wrong chain     M9
    ("value", "1"),                                        # ETH attached                  M10
])
def test_wrong_target_or_value_is_refused(field, value):
    refused({**FX["tx"], field: value})


@pytest.mark.parametrize("kw", [
    dict(amount_in=AMT + 1), dict(amount_in=AMT - 1),               # +-1 wei                  M11
    dict(recipient="0x000000000000000000000000000000000000beef"),   # someone else             M12
    dict(min_out=MIN + 1),                                          # minimum one wei too low  M13
    dict(deadline=int(REQ["deadline"]) + 1),                        #                          M14
    dict(now=int(REQ["deadline"])),                                 # expired                  M15
    dict(now=int(REQ["deadline"]) - bp.MAX_DEADLINE_SEC - 1),       # too far in the future    M15
    dict(token_out=TIN),                                            # route to another token   M16
    dict(approval={**FX["approval"], "amount": str(AMT * 2)}),      # unlimited-ish approval   M17
    dict(approval={**FX["approval"], "spender": RCP}),              # approval to a stranger   M17
])
def test_caller_intent_mismatch_is_refused(kw):
    refused(**kw)


ZERO = "0x" + "00" * 20


def test_zero_recipient_is_refused_even_when_asked():  # mutant: M200, red on a5092b2
    """A swap paying the zero address burns the output: refused locally, not left to the hosted prepare."""
    data = "0x" + bp.SEL_SWAP + bp._enc(bp.SWAP_IN, [PV["route"], AMT, MIN, ZERO, int(REQ["deadline"])]).hex()
    with pytest.raises(bp.BPError) as e:
        verify({**FX["tx"], "data": data}, recipient=ZERO)
    assert e.value.code == "calldata_mismatch" and "zero address" in str(e.value)
    one = "0x" + "00" * 19 + "01"   # boundary: the lowest non-zero address is only a recipient check
    data1 = "0x" + bp.SEL_SWAP + bp._enc(bp.SWAP_IN, [PV["route"], AMT, MIN, one, int(REQ["deadline"])]).hex()
    assert verify({**FX["tx"], "data": data1}, recipient=one)["recipient"] == one


def test_min_out_boundary():  # range: exactly the encoded minimum passes, one above refuses
    assert verify(min_out=MIN)["ok"]
    refused(min_out=MIN + 1)


def test_zero_min_is_never_accepted():  # mutant: M13
    route = PV["route"]
    data = "0x" + bp.SEL_SWAP + bp._enc(bp.SWAP_IN, [route, AMT, 0, RCP, int(REQ["deadline"])]).hex()
    refused({**FX["tx"], "data": data}, min_out=0)


def test_other_selector_is_refused():
    with pytest.raises(bp.BPError):
        verify({**FX["tx"], "data": "0x095ea7b3" + FX["tx"]["data"][10:]})


# ---- the Router's V4 hook gate (RouterE(9)) -----------------------------------------------------
# The oracle is the bp-dex source, vendored line by line in tests/fixtures/router-hook-gate.json
# (pinned to bp-dex main by tests/test_dex_parity.py), never bp.py itself.

GATE = json.loads((ROOT / "tests/fixtures/router-hook-gate.json").read_text())
CORE = [t for _, t in GATE["files"]["src/BlazePhoenixCore.sol"]]
ROUTER = [t for _, t in GATE["files"]["src/BlazePhoenixRouter.sol"]]
DELTA_BITS = (1 << 3) | (1 << 2)


def _sol_int(pattern):
    """The one integer a vendored Core line carries."""
    (m,) = [m for m in (re.fullmatch(pattern, t) for t in CORE) if m]
    return int(m.group(1), 0)


SOL_THETA = _sol_int(r"uint256 internal constant THETA_ATTR = (0x[0-9A-Fa-f]+);")
SOL_RES, SOL_POOL, SOL_SING = (_sol_int(rf"uint8 internal constant {n} = (0x[0-9A-Fa-f]+);")
                               for n in ("A_RESERVES", "A_CONC_POOL", "A_CONC_SING"))
SOL_EXT = _sol_int(r"uint8 internal constant KIND_EXTERNAL = (\d+);")


def _router_runs_v4(theta, kind):
    """Router._execScaled, from the vendored lines: reserves first, then pool-concentrated or external, then the singleton."""
    def has(mask):
        return ((theta >> (kind << 2)) & 0xF) & mask == mask
    return not has(SOL_RES) and not (has(SOL_POOL) or kind == SOL_EXT) and has(SOL_SING)


def _hook(bits):
    """A hook address whose low 14 bits are `bits`; the high bits are arbitrary, as a CREATE2 miner leaves them."""
    return "0x" + format((0xA11CE << 140) | bits, "040x")


def _hooked(hook, kind, hops=1, at=(-1, -1)):
    """The fixture route (1 hop, 5 legs) with the leg at (hop, leg) index `at` (default: the LAST leg of the LAST hop)
    set to `hook` and `kind`; with hops=2 the hop is split through a middle token."""
    route = copy.deepcopy(PV["route"])
    if hops == 2:
        mid = "0x" + "11" * 20
        first, second = copy.deepcopy(route[0][0]), copy.deepcopy(route[0][0])
        first[1], second[0] = mid, mid
        route[0] = [first, second]
    leg = route[0][at[0]][4][at[1]]
    leg[1], leg[2] = hook, kind
    data = "0x" + bp.SEL_SWAP + bp._enc(bp.SWAP_IN, [route, AMT, MIN, RCP, int(REQ["deadline"])]).hex()
    return {**FX["tx"], "data": data}, route


def test_hook_gate_copy_equals_the_router_source():  # mutants: M244 (delta mask), M247 (one table nibble)
    assert bp.THETA_ATTR == SOL_THETA
    assert (bp.A_RESERVES, bp.A_CONC_POOL, bp.A_CONC_SING, bp.KIND_EXTERNAL) == (SOL_RES, SOL_POOL, SOL_SING, SOL_EXT)
    (m,) = [m for m in (re.fullmatch(r"uint256 deltaFlags = \(1 << (\d+)\) \| \(1 << (\d+)\);", t) for t in CORE) if m]
    assert bp.HOOK_DELTA_FLAGS == (1 << int(m.group(1))) | (1 << int(m.group(2)))
    # Core masks the hook to its low 14 bits first; bp.py drops that mask, exact only while the flags sit inside it.
    assert bp.HOOK_DELTA_FLAGS & ~_sol_int(r"uint256 bits = uint160\(hook\) & (0x[0-9A-Fa-f]+);") == 0
    assert bp.HOOK_SWAP_FLAGS == _sol_int(r"return \(uint160\(hook\) & (0x[0-9A-Fa-f]+)\) != 0;")
    # The shapes bp.py copies: 4 bits per kind, an all-bits kindHas, the dispatch of _execScaled, the gate itself.
    assert "return uint8((THETA_ATTR >> (uint256(kind) << 2)) & 0xF);" in CORE
    assert "return (thetaOf(kind) & mask) == mask;" in CORE
    assert ROUTER[1:9] == [
        "uint8 k = leg.kind;",
        "if (BPC.kindHas(k, BPC.A_RESERVES)) {",
        "} else if (BPC.kindHas(k, BPC.A_CONC_POOL) || k == BPC.KIND_EXTERNAL) {",
        "} else if (BPC.kindHas(k, BPC.A_CONC_SING)) {",
        "(declared, took) = _execV4Amt(leg, tokenIn, amt);",
        "if (leg.hooks != address(0)) {",
        "if (BPC.hookAltersDeltas(leg.hooks)) revert RouterE(9);",
        "if (BPC.hookRunsInSwap(leg.hooks) && hub.hookPaused(leg.hooks)) revert RouterE(9);"]


def _workflow_triggers(text):
    """The event names under a workflow's top-level `on:` key (block or inline list form)."""
    lines = text.splitlines()
    (i,) = [n for n, line in enumerate(lines) if re.match(r"on:", line)]
    inline = lines[i][3:].split("#")[0].strip()
    if inline:
        return set(re.findall(r"[a-z_]+", inline))
    block = []
    for line in lines[i + 1:]:
        if line.strip() and not line.startswith((" ", "#")):
            break
        block.append(line)
    return set(re.findall(r"^  ([a-z_]+):", "\n".join(block), re.M))


def test_the_bp_dex_parity_check_runs_on_a_schedule_never_on_a_pull_request():  # mutants: M271 M272 M273 M274
    """tests/test_dex_parity.py reads bp-dex over the network. A pull request's checks stay offline: the vendored
    copy is checked against the fixture above on every pull request, and against bp-dex itself on a schedule
    or by hand (workflow_dispatch)."""
    flows = {p.name: p.read_text() for p in (ROOT / ".github/workflows").glob("*.y*ml")}
    networked = {n for n, t in flows.items() if "BLAZEPHOENIX_DEX_SRC" in t or "test_dex_parity" in t}
    assert networked == {"dex-parity.yml"}
    assert _workflow_triggers(flows["dex-parity.yml"]) == {"schedule", "workflow_dispatch"}
    assert "pull_request" in _workflow_triggers(flows["ci.yml"])   # the offline jobs still run on every pull request


@pytest.mark.parametrize("theta", [
    None,   # today's table: kinds 4 and 8 only
    # synthetic tables, so each clause of the dispatch decides a kind: 0 singleton only, 2 reserves+singleton,
    # 3 pool+singleton, 7 singleton+pair-verifiable, 9 (external) singleton
    0x4 | (0x5 << 8) | (0x6 << 12) | (0xC << 28) | (0x4 << 36),
])
def test_v4_dispatch_matches_the_router(monkeypatch, theta):  # mutants: M242 M247 M248 M249
    if theta is not None:
        monkeypatch.setattr(bp, "THETA_ATTR", theta)
    for kind in range(256):
        assert bp.runs_v4(kind) == _router_runs_v4(bp.THETA_ATTR, kind), kind
    if theta is None:
        assert {k for k in range(256) if bp.runs_v4(k)} == {4, 8}
    else:
        assert {k for k in range(256) if bp.runs_v4(k)} == {0, 7}


def _where(route, at):
    """The "hop i leg j" text bp.py writes for the leg at index `at` of `route`."""
    i = at[0] % len(route[0])
    return f"hop {i} leg {at[1] % len(route[0][i][4])}"


# at=(0, 0) with hops=2 puts the hook on the first leg of the first hop: the Router gates every leg of every hop
# (_execScaled), so a gate that reads only the last leg (M253) or only the last hop (M254) lets it through.
@pytest.mark.parametrize("at", [(-1, -1), (0, 0)], ids=["last-leg-last-hop", "hop0-leg0"])
@pytest.mark.parametrize("hops", [1, 2])
@pytest.mark.parametrize("kind", [4, 8])
@pytest.mark.parametrize("bits", [1 << 2, 1 << 3, DELTA_BITS, (1 << 2) | (1 << 7) | (1 << 6)])
def test_v4_hook_that_returns_deltas_is_refused(bits, kind, hops, at):  # mutants: M240 M243 M244 M247 M253 M254
    tx, route = _hooked(_hook(bits), kind, hops, at)
    for node_route in (route, None):   # quote (the node's route) and verify_calldata (no route)
        msg = refused(tx, route=node_route)
        assert "RouterE(9)" in msg and _hook(bits) in msg and _where(route, at) + ": V4 hook" in msg


@pytest.mark.parametrize("kind", [0, 1, 5, 6, 9])
def test_delta_hook_on_a_leg_the_router_does_not_send_to_v4_passes(kind):  # mutant: M241 (gate on every kind)
    tx, route = _hooked(_hook(DELTA_BITS), kind)
    out = verify(tx, route=route)
    assert out["ok"] and out["notChecked"] == []


@pytest.mark.parametrize("at", [(-1, -1), (0, 0)], ids=["last-leg-last-hop", "hop0-leg0"])
@pytest.mark.parametrize("hops", [1, 2])
@pytest.mark.parametrize("bits", [1 << 7, 1 << 6, (1 << 7) | (1 << 6) | 0x3F33])
def test_v4_hook_that_runs_in_the_swap_is_listed_as_not_checked(bits, hops, at):  # mutants: M245 (never listed) M253 M254
    tx, route = _hooked(_hook(bits), 8, hops, at)
    out = verify(tx, route=None)
    assert out["ok"] and len(out["notChecked"]) == 1
    assert _hook(bits) in out["notChecked"][0] and "Hub" in out["notChecked"][0]
    assert _where(route, at) + " runs V4 hook" in out["notChecked"][0]


@pytest.mark.parametrize("hook", [_hook(0x10), _hook(0x3F33), _hook(0), "0x" + "00" * 20])
def test_v4_hook_outside_the_swap_passes_with_nothing_unchecked(hook):  # mutant: M246 (listed always)
    tx, route = _hooked(hook, 4)
    out = verify(tx, route=route)
    assert out["ok"] and out["notChecked"] == []
    assert "no V4 hook that can return swap deltas (hook address bits)" in out["checked"]


# ---- Phoenix Check ----------------------------------------------------------------------------

def test_phoenix_check_thresholds():  # mutant: M18 (threshold off by one)
    pv = copy.deepcopy(PV)
    for impact, verdict in [(0, "ok"), (199, "ok"), (200, "caution"), (1999, "caution"), (2000, "danger")]:
        pv["route"][4] = impact
        assert bp.phoenix_check(pv, TIN, TOUT) == verdict
    pv["canExecute"] = False
    assert bp.phoenix_check(pv, TIN, TOUT) == "blocked"
    assert bp.phoenix_check(PV, TIN, TIN) == "blocked"


# ---- inputs -----------------------------------------------------------------------------------

def test_inputs():
    assert bp.resolve_chain(None) == 8453 and bp.resolve_chain("arb") == 42161 and bp.resolve_chain(10) == 10
    with pytest.raises(bp.BPError):
        bp.resolve_chain("solana")
    assert bp.resolve_token(8453, "usdc") == TOUT
    with pytest.raises(bp.BPError) as e:
        bp.resolve_token(8453, "ETH")
    assert e.value.code == "wrap_required"
    for bad in ("0", "-1", "1.5", str(1 << 256)):
        with pytest.raises(bp.BPError):
            bp._uint(bad, "x")
    assert bp._uint(str((1 << 256) - 1), "x") == (1 << 256) - 1


def test_bzpx_coming_soon():
    """BZPX: coming soon. The symbol is refused on every chain, in any case, and no BZPX address
    is in the plugin. Red under M22 (refusal dropped) and M23 (an address put back)."""
    for cid in bp.CHAINS:
        for sym in ("BZPX", "bzpx", " Bzpx "):
            with pytest.raises(bp.BPError) as e:
                bp.resolve_token(cid, sym)
            assert e.value.code == "bad_request"
            assert "BZPX: coming soon" in str(e.value) and "pass a token address" in str(e.value)
        assert "BZPX" not in bp.CHAINS[cid]["tokens"]
    src = (ROOT / "bp.py").read_text() + (ROOT / "__init__.py").read_text()
    assert not __import__("re").search(r"BZPX\s*=\s*\"0x", src, __import__("re").I)


def test_missing_rpc_fails_closed(monkeypatch):
    monkeypatch.delenv("BLAZEPHOENIX_RPC_OPTIMISM", raising=False)
    with pytest.raises(bp.BPError) as e:
        bp.quote("optimism", "WETH", "USDC", "1000")
    assert e.value.code == "rpc_required"


# Plain http:// only to a node on this machine: anywhere else the key in the URL and every eth_call
# result would cross the network in the clear (same rule as @blazephoenix/sdk isAllowedRpcUrl).
# Mutants: M193, M194, M195, red on a5092b2; M196 (https:// with no host). The SDK's WHATWG URL reads
# "https:///KEY123456" as host "key123456" and accepts it; urlsplit finds no host, so it is refused here (fails closed).
RPC_REFUSED = [
    "http://rpc.example/KEY123456",
    "HTTP://rpc.example/KEY123456",
    "http://localhost.evil.example/KEY123456",
    "http://127.0.0.1@evil.example/KEY123456",
    "http://127.0.0.2:8545",
    "http://0.0.0.0:8545",
    "http://[::2]:8545",
    "http://[::1",
    "ftp://rpc.example/KEY123456",
    "javascript:alert(1)",
    "rpc.example/KEY123456",
    "https://",
    "https:///KEY123456",
]
RPC_ACCEPTED = [
    "https://rpc.example/KEY123456",
    "  https://rpc.example/KEY123456  ",
    "http://127.0.0.1:8545",
    "http://localhost:8545",
    "http://[::1]:8545",
]


@pytest.mark.parametrize("url", RPC_REFUSED)
def test_rpc_url_refuses_plain_http_to_a_remote_node(monkeypatch, url):
    monkeypatch.setenv("BLAZEPHOENIX_RPC_OPTIMISM", url)
    with pytest.raises(bp.BPError) as e:
        bp.rpc_url(10)
    assert e.value.code == "rpc_required"
    assert "KEY123456" not in str(e.value) and "evil" not in str(e.value)   # never echo the URL


@pytest.mark.parametrize("url", RPC_ACCEPTED)
def test_rpc_url_accepts_https_and_a_local_http_node(monkeypatch, url):
    monkeypatch.setenv("BLAZEPHOENIX_RPC_OPTIMISM", url)
    assert bp.rpc_url(10) == url.strip()


def test_network_errors_never_echo_the_rpc_url(monkeypatch, _no_socket):
    secret = "https://node.invalid/v1/SECRET-KEY-123"
    with pytest.raises(bp.BPError) as e:
        bp.rpc(secret, "eth_chainId", [])
    assert "SECRET" not in str(e.value) and "node.invalid" not in str(e.value)
    assert _no_socket   # the real transport ran and the guard's refusal was its failure: expected here
    _no_socket.clear()


@pytest.mark.parametrize("secret, echo", [
    ("https://eth-mainnet.infura.io/v3/KEY0123456789abcdef", "Invalid API key: {url}"),
    ("https://eth-mainnet.infura.io/v3/KEY0123456789abcdef", "unknown project /v3/{key}"),
    ("https://eth-mainnet.infura.io/v3/KEY0123456789abcdef", "bad key {KEY}"),
    ("https://node.invalid/rpc?apikey=KEY0123456789abcdef", "rejected {url}"),
    ("https://user:KEY0123456789abcdef@node.invalid/", "auth failed for {url}"),
    ("https://KEY0123456789abcdef.rpc.invalid/", "no such client KEY0123456789abcdef.rpc.invalid"),
    ("https://node.invalid/v2/KEY0123456789abcdef", "see https://other.invalid/v2/KEY0123456789abcdef/x"),
    ("https://KEY0123456789abcdef.rpc.invalid:8545/", "host KEY0123456789abcdef.rpc.invalid refused"),
    ("https://node.invalid/v2/KEY0123456789abcdef%2Fz", "unknown key KEY0123456789abcdef/z"),
])
def test_json_rpc_errors_never_echo_the_rpc_key(monkeypatch, secret, echo):  # mutants: M69-M72
    """A node that answers HTTP 200 with a JSON-RPC error quoting its own endpoint must not put the key
    in the tool output: the transport branch above is guarded, this one carries the node's own text."""
    key = "KEY0123456789abcdef"
    msg = echo.format(url=secret, key=key, KEY=key.upper())
    monkeypatch.setattr(bp, "_http", lambda *a, **k: {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": msg}})
    with pytest.raises(bp.BPError) as e:
        bp.rpc(secret, "eth_chainId", [])
    assert e.value.code == "rpc_error"
    assert key.lower() not in str(e.value).lower()


B64 = __import__("base64").b64encode(b"user:KEY0123456789abcdef").decode()


@pytest.mark.parametrize("secret, echo, gone", [
    ("https://node.invalid/rpc?key=a+b/c==zz", "bad key a%2Bb%2Fc%3D%3Dzz", "a%2Bb%2Fc%3D%3Dzz"),          # F2 query
    ("https://node.invalid/v1/KEY:abc$12", "unknown project KEY%3Aabc%2412", "abc%2412"),                  # F2 segment
    ('https://user1:ab"cd1234@node.invalid/', 'auth {"password":"ab\\"cd1234"} failed', "cd1234"),        # F3 JSON
    ("https://node.invalid/rpc?key=it's<KEY99", "<p>key it&#39;s&lt;KEY99 rejected</p>", "KEY99"),         # F4 HTML
    ("https://user:KEY0123456789abcdef@node.invalid/", f"Authorization: Basic {B64} denied", B64),         # F5 base64
    ("https://node.invalid/v3/KEY0123456789abcdef", "bad key KEY0123\n456789abcdef", "456789abcdef"),      # new line
    ("https://node.invalid/v3/KEY0123456789abcdef", "bad key KEY0123 456789abcdef", "456789abcdef"),       # space
    ("https://node.invalid/v3/KEY0123456789abcdef", "bad key KEY0123​456789abcdef", "456789abcdef"),  # U+200B
    ("https://node.invalid/v3/KEY0123456789abcdef", "bad key KEY0123­456789abcdef", "456789abcdef"),  # U+00AD
    ("https://node.invalid/rpc#KEY0123456789abcdef", "bad key KEY0123456789abcdef", "456789abcdef"),       # fragment
])
def test_json_rpc_errors_never_echo_the_rpc_key_in_any_written_form(monkeypatch, secret, echo, gone):
    """The node may quote a piece of the URL percent-encoded, JSON- or HTML-escaped, as base64 of the user
    info, or broken by white space or invisible characters: every such form is removed.
    Mutants: M77 (no F2), M78 (no F3), M79 (no F4), M80 (no F5), M81 (no fragment), M82 (raw compare)."""
    monkeypatch.setattr(bp, "_http", lambda *a, **k: {"error": {"message": echo}})
    with pytest.raises(bp.BPError) as e:
        bp.rpc(secret, "eth_chainId", [])
    assert e.value.code == "rpc_error" and "[redacted]" in str(e.value)
    assert gone.lower() not in str(e.value).lower()


def test_scrub_vectors_shared_with_the_mcp_server():  # mutants: M80, M210, M211, M212 (red on a5092b2), M255 (red on a91b06c),
    # M259-M265 (the letter-escape cases, red on 1982fee), M267-M270 (the literal and the escape path, cases red on f2cbab4),
    # M275-M285 (Basic credentials in every byte sequence a client sends, and the Authorization value whatever it holds:
    # the 18 cases after 'key written twice in a row', red on 45fb55a except the controls)
    """tests/fixtures/scrub-vectors.json: every expected answer, written by hand, must come out of the
    redactor. The bytes are those of the MCP server's scripts/fixtures/scrub-vectors.json, pinned by the
    same sha256 there (scripts/test-scrub.mjs): a case added on one side only turns both red."""
    raw = (ROOT / "tests/fixtures/scrub-vectors.json").read_bytes()
    assert __import__("hashlib").sha256(raw).hexdigest() == \
        "736aea8c016dd516b733442597f876614125e9dbdd0e8f79594f9c92b28ea74e"   # pinned for every copy
    vec = json.loads(raw)
    assert (vec["short"], vec["mark"]) == (bp._SHORT, "[redacted]") and len(vec["cases"]) == 92
    got = [(c["name"], (bp._redact if c["layer"] == "redact" else bp.seal)(c["text"], c["secrets"]))
           for c in vec["cases"]]
    assert got == [(c["name"], c["expect"]) for c in vec["cases"]]


def test_auth_vectors_shared_with_the_sdk_and_the_mcp_server():  # mutants: M280-M284, M287-M296
    # red on 5be9462 except the four controls and a cut piece glued before Basic: one quoted auth-param, spaces around '=', a list then a bare
    # token, JSON-escaped quotes, punctuation after a Basic token, a cut piece that took the header name or
    # split a token, two Basic tokens with no gap, a Basic token that runs into the header name
    """tests/fixtures/auth-vectors.json: Authorization values and Basic tokens, every expected answer written
    by hand. The same bytes are in the SDK (test/fixtures) and the MCP server (scripts/fixtures), pinned by
    the same sha256 there."""
    raw = (ROOT / "tests/fixtures/auth-vectors.json").read_bytes()
    assert __import__("hashlib").sha256(raw).hexdigest() == \
        "9a24632f55d0d37b985fea76b2d949d6264f02369cc6a4dc74a8ff1c51713f0f"   # pinned for every copy
    vec = json.loads(raw)
    assert vec["mark"] == bp._MARK and len(vec["cases"]) == 24
    got = [(c["name"], bp._redact(c["text"], c["secrets"])) for c in vec["cases"]]
    assert got == [(c["name"], c["expect"]) for c in vec["cases"]]


def test_scrub_keeps_text_without_any_piece():
    """Text that holds no piece of the URL comes back unchanged (no over-redaction)."""
    text = "execution reverted: insufficient funds for gas * price + value (header 0x1)"
    assert bp._scrub(text, "https://node.invalid/v3/KEY0123456789abcdef") == text


def test_seal_keeps_a_chain_name_that_is_also_a_path_segment(monkeypatch):  # mutants: M84, M85, M86
    """seal removes the configured RPC URLs (whole, without scheme, host and path) from every answer, on
    every chain, and never a lone piece: a chain name that is also a path segment stays."""
    for c in bp.CHAINS.values():
        monkeypatch.delenv(f"BLAZEPHOENIX_RPC_{c['key']}", raising=False)
    plain = bp.chains()
    assert bp.seal(plain) == plain                       # nothing configured: the identity
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://rpc.invalid/base/KEY0123456789abcdef")
    monkeypatch.setenv("BLAZEPHOENIX_RPC_ARBITRUM", "https://arb.invalid/v2/ARB0123456789abcdef")
    answer = bp.chains()
    assert bp.seal(answer) == answer and answer[0]["chain"] == "Base"
    leaked = {"a": ["node https://rpc.invalid/base/KEY0123456789abcdef said", {"b": "at arb.invalid/v2/ARB0123456789abcdef"}],
              "n": 1, "t": ("rpc.invalid/base/KEY0123456789abcdef?x",)}
    assert bp.seal(leaked) == {"a": ["node [redacted] said", {"b": "at [redacted]"}], "n": 1, "t": ["[redacted]?x"]}


def test_no_answer_carries_the_configured_url(monkeypatch):  # mutants: M84 (seal is the identity), M86
    """Every tool answer, ok or error and its details included, goes through seal before json.dumps."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("bpplugin_seal", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bpplugin_seal"] = mod
    spec.loader.exec_module(mod)
    url = "https://arb.invalid/v2/ARB0123456789abcdef"
    monkeypatch.setenv("BLAZEPHOENIX_RPC_ARBITRUM", url)
    nested = {"a": [f"node {url} said", {"b": "at " + url.split("://")[1]}]}
    args = {"chain": "base", "token_in": "WETH", "token_out": "USDC", "amount_in": "1", "min_out": "1",
            "recipient": "0x" + "11" * 20, "token": "WETH", "to": "0x", "data": "0x", "query": "WETH",
            "sources": "centralized"}

    def boom(*a, **k):
        raise mod.bp.BPError("rpc_error", f"your RPC {url} failed", details={"where": [url.split("://")[1]]})
    for handler, name in [(mod.quote, "quote"), (mod.verify_calldata, "verify_swap"), (mod.usd_value, "usd_value"),
                          (mod.find_token, "find_token"), (mod.chains, "chains")]:
        monkeypatch.setattr(mod.bp, name, lambda *a, **k: nested)
        ok = handler(args)
        assert json.loads(ok)["ok"] is True and "ARB0123456789abcdef" not in ok and "[redacted]" in ok, name
        monkeypatch.setattr(mod.bp, name, boom)
        err = handler(args)
        assert json.loads(err)["code"] == "rpc_error" and "ARB0123456789abcdef" not in err and "[redacted]" in err, name


@pytest.mark.parametrize("secret", ["https://node.invalid/rpc?k=a1b", "https://u:a1b@node.invalid/"])
def test_json_rpc_error_with_a_short_credential_is_withheld(monkeypatch, secret):  # mutant: M73
    """A query or user-info value under four characters cannot be removed without eating unrelated
    text, so the node's text is dropped whole rather than trusted."""
    monkeypatch.setattr(bp, "_http", lambda *a, **k: {"error": {"message": "bad credential a1b"}})
    with pytest.raises(bp.BPError) as e:
        bp.rpc(secret, "eth_chainId", [])
    assert e.value.code == "rpc_error" and "a1b" not in str(e.value) and "withheld" in str(e.value)


def test_json_rpc_error_short_path_segment_removed_where_it_stands_alone(monkeypatch):  # mutant: M75
    """A path segment under four characters is removed as a word of its own, and only there."""
    monkeypatch.setattr(bp, "_http", lambda *a, **k: {"error": {"message": "invalid key abc for abcdef"}})
    with pytest.raises(bp.BPError) as e:
        bp.rpc("https://node.invalid/v3/abc", "eth_chainId", [])
    assert str(e.value).endswith("invalid key [redacted] for abcdef")


@pytest.mark.parametrize("seg, word", [("a%62c", "abc"),     # a letter escape: the escape skeleton reads it as well
                                       ("a%2Dc", "a-c"),     # a symbol escape: only the decoded segment is a-c
                                       ("x%7e1", "x~1")])    # a symbol escape in lower-case hex
def test_json_rpc_error_short_decoded_path_segment_removed(monkeypatch, seg, word):  # mutant: M72 (a%2Dc, x%7e1 red on 07a6c61)
    """A segment configured percent-encoded and short once decoded is removed where the node quotes it
    decoded, under the same stand-alone rule."""
    monkeypatch.setattr(bp, "_http", lambda *a, **k: {"error": {"message": f"invalid key {word} for {word}def"}})
    with pytest.raises(bp.BPError) as e:
        bp.rpc(f"https://node.invalid/v3/{seg}", "eth_chainId", [])
    assert str(e.value).endswith(f"invalid key [redacted] for {word}def")


@pytest.mark.parametrize("text", ["https:\\/\\/rpc.invalid\\/v2\\/KEY0123456789abcdef",                # PHP json_encode
                                  "{\"url\":\"rpc.invalid\\/v2\\/KEY0123456789abcdef\"}",
                                  "https:\\/\\/rpc.invalid\\/v2\\/KEY0123456789abcdef?x=1"])
def test_seal_removes_the_slash_escaped_json_spelling(text):  # mutant: M89
    """JSON encoders that escape '/' (PHP json_encode) write every '/' as a backslash and a slash: seal removes that spelling too."""
    out = bp.seal(text, ["https://rpc.invalid/v2/KEY0123456789abcdef"])
    assert "KEY0" not in out.upper() and "[redacted]" in out
    assert bp.seal("{\"chain\":\"base\",\"path\":\"\\/base\\/\"}", ["https://rpc.invalid/base/KEY0123456789abcdef"]) \
        == "{\"chain\":\"base\",\"path\":\"\\/base\\/\"}"                 # still never a lone piece


def test_redact_removes_the_slash_escaped_json_spelling():
    """The node text layer already took the key out piece by piece (host, segments); with the form it takes
    the whole URL at once."""
    assert bp._redact("https:\\/\\/rpc.invalid\\/v2\\/KEY0123456789abcdef", ["https://rpc.invalid/v2/KEY0123456789abcdef"]) \
        == "[redacted]"


def test_scrub_and_seal_remove_the_ascii_escaped_json_spelling():  # mutant: M95
    """json.dumps with ensure_ascii=True (the default) writes a non-ASCII character as \\uXXXX: a key
    with an e-acute is also taken out in that spelling, by the node text layer and by seal."""
    url = "https://rpc.invalid/v2/KEY%C3%A9SECRET1234"
    assert bp._scrub("{\"error\":\"invalid key KEY\\u00e9SECRET1234\"}", url) == "{\"error\":\"invalid key [redacted]\"}"
    assert bp.seal("https://rpc.invalid/v2/KEY\\u00e9SECRET1234", [url]) == "[redacted]"


def test_seal_removes_the_ascii_and_slash_escaped_json_spelling():  # mutant: M96
    """Both escapes at once (PHP json_encode without JSON_UNESCAPED_UNICODE): '\\/' and \\uXXXX."""
    url = "https://rpc.invalid/v2/KEY%C3%A9SECRET1234"
    assert bp.seal("{\"url\":\"rpc.invalid\\/v2\\/KEY\\u00e9SECRET1234\"}", [url]) == "{\"url\":\"[redacted]\"}"


def test_seal_removes_the_slash_escaped_alone_spelling():  # mutant: M97
    """Only '/' escaped, every other character as written (a raw quote stays a raw quote): the third F3
    spelling, the same as the MCP server's."""
    url = "https://rpc.invalid/v2/KEY\"SECRET1234"
    assert bp.seal("echo rpc.invalid\\/v2\\/KEY\"SECRET1234 end", [url]) == "echo [redacted] end"


def test_json_spellings_leave_an_ascii_text_without_the_key_as_it_is():  # mutant: M98
    """Control: escaped slashes, quotes and a \\uXXXX in a text that holds no piece of the URL stay; seal
    still never takes out a lone piece (host, segment) in an escaped spelling."""
    url = "https://rpc.invalid/v2/KEY%C3%A9SECRET1234"
    text = "{\"error\":\"execution reverted: \\\"slippage\\\" at \\/v3\\/route caf\\u00e9\"}"
    assert bp._scrub(text, url) == text
    lone = "{\"host\":\"rpc.invalid\",\"path\":\"\\/v2\\/\",\"note\":\"caf\\u00e9\"}"
    assert bp.seal(lone, [url]) == lone


@pytest.mark.parametrize("text,out", [
    ("invalid key a​bc", "invalid key [redacted]"),         # zero-width space inside the segment
    ("invalid key A­BC.", "invalid key [redacted]."),        # soft hyphen, other case
    ("invalid key ab⁠c​", "invalid key [redacted]​"),
    ("invalid key abcdef", "invalid key abcdef"),                # inside a longer word: stays
    ("invalid key xa​bc", "invalid key xa​bc"),        # a letter just before it: stays
    ("invalid key a​bcd", "invalid key a​bcd"),        # a letter just after it: stays
])
def test_short_path_segment_matched_across_gap_characters(text, out):  # mutants: M90, M94
    """A short segment is compared on the skeleton like every long piece; the stand-alone check reads the
    characters of the text just before and after the match."""
    assert bp._redact(text, ["https://node.invalid/v3/abc"]) == out


@pytest.mark.parametrize("secret,text,out", [
    ("https://user9:pa55word@rpc.invalid/v2/KEY0123456789abcdef", "at rpc.invalid/v2/KEY0123456789abcdef.", "at [redacted]."),
    ("https://user9:pa55word@rpc.invalid/v2/KEY0123456789abcdef", "https://rpc.invalid/v2/KEY0123456789abcdef",
     "https://[redacted]"),
    ("https://user9:pa55word@rpc.invalid:8545/v2/KEY0123456789abcdef?x=1", "rpc.invalid:8545/v2/KEY0123456789abcdef?x=1",
     "[redacted]"),
    ("https://user9:pa55word@rpc.invalid/v2/KEY0123456789abcdef", "user9:pa55word@rpc.invalid/v2/KEY0123456789abcdef",
     "[redacted]"),
])
def test_seal_removes_host_and_path_without_the_user_info(secret, text, out):  # mutant: M91
    """A URL configured with user info is also sealed where the answer quotes it without the user info."""
    assert bp.seal(text, [secret]) == out


def test_json_rpc_error_message_not_a_string_is_withheld(monkeypatch):  # mutant: M76
    """A non-string message is never converted to text: its printed form can carry the key in a
    shape the scrub does not match (a doubled backslash here)."""
    monkeypatch.setattr(bp, "_http", lambda *a, **k: {"error": {"message": ["KEY\\secret1234"]}})
    with pytest.raises(bp.BPError) as e:
        bp.rpc("https://node.invalid/KEY%5Csecret1234", "eth_chainId", [])
    assert "secret1234" not in str(e.value) and "withheld" in str(e.value)


@pytest.mark.parametrize("msg", ["a" * 30_000, "​" * 30_000, "KEY ­" * 10_000])
def test_json_rpc_error_text_scrubbed_in_linear_time(monkeypatch, msg):  # mutant: M74
    """A node message of scheme-like characters with no '://', or of separators the comparison skips,
    must not make the scrub quadratic."""
    monkeypatch.setattr(bp, "_http", lambda *a, **k: {"error": {"message": msg}})
    t = time.monotonic()
    with pytest.raises(bp.BPError):
        bp.rpc("https://node.invalid/v1/SECRET-KEY", "eth_chainId", [])
    assert time.monotonic() - t < 1


@pytest.mark.parametrize("body", [{"error": "boom"}, {"error": None}, {}, []])
def test_json_rpc_error_without_a_message_object(monkeypatch, body):
    monkeypatch.setattr(bp, "_http", lambda *a, **k: body)
    with pytest.raises(bp.BPError) as e:
        bp.rpc("https://node.invalid/v1/SECRET", "eth_chainId", [])
    assert e.value.code == "rpc_error" and "SECRET" not in str(e.value)


def test_non_canonical_encoding_is_refused():  # mutant: M8 (canonical check dropped)
    """Trailing bytes after a valid call decode fine in a lax decoder; they are refused here."""
    refused({**FX["tx"], "data": FX["tx"]["data"] + "00" * 32})


# ---- an early refusal (selector, decode, canonical encoding) keeps the mismatches already found ----
# Same answer as the MCP server's verifyCalldata (blazephoenix-mcp src/verify.ts, early()).

WRONG_TO = "0x" + "22" * 20
TO_BAD = f"to {WRONG_TO} is not the Base Router {bp.CHAINS[8453]['router']}"
VALUE_BAD = "value must be 0 for swapExactIn"
SHORT_BODY = "0x" + bp.SEL_SWAP + "00" * 3          # the selector, then too few bytes to decode
TRAILING = FX["tx"]["data"] + "00" * 32             # a valid call, then bytes the canonical check refuses


def early_refusal(tx):
    with pytest.raises(bp.BPError) as e:
        verify(tx)
    assert e.value.code == "calldata_mismatch"
    return e.value


def test_an_early_refusal_names_every_mismatch_already_found():  # mutant: M256, red on e4391c1
    """Wrong Router, value 1 and data 0xdeadbeef: the answer names all three, the selector first."""
    e = early_refusal({"to": WRONG_TO, "value": "1", "data": "0xdeadbeef"})
    why = "not swapExactIn calldata (selector deadbeef)"
    assert e.details == {"mismatches": [why, TO_BAD, VALUE_BAD]}
    assert str(e) == f"{why}; {TO_BAD}; {VALUE_BAD}"


@pytest.mark.parametrize("data", [SHORT_BODY, TRAILING])
@pytest.mark.parametrize("extra, found", [({"to": WRONG_TO}, [TO_BAD]), ({"value": "1"}, [VALUE_BAD]),
                                          ({"to": WRONG_TO, "value": "1"}, [TO_BAD, VALUE_BAD])])
def test_a_decode_refusal_names_every_mismatch_already_found(data, extra, found):  # mutant: M256, red on e4391c1
    e = early_refusal({**FX["tx"], **extra, "data": data})
    why, *rest = e.details["mismatches"]
    assert why.startswith("calldata does not decode as swapExactIn") and rest == found
    assert str(e) == "; ".join([why, *found])


@pytest.mark.parametrize("data", ["0xdeadbeef", SHORT_BODY, TRAILING])
def test_an_early_refusal_alone_carries_no_mismatch_list(data):  # pin: as the MCP, refuse(why) alone
    e = early_refusal({**FX["tx"], "data": data})
    assert e.details is None and str(e).startswith(("not swapExactIn", "calldata does not decode"))


# Data that is not 0x-prefixed hex bytes: no prefix, a non-hex character, an odd length, empty, null.
NOT_HEX = ["deadbeef", "0xzz", "0x" + bp.SEL_SWAP + "0", "", None]
NOT_HEX_WHY = "data is not 0x-prefixed hex bytes"


@pytest.mark.parametrize("data", NOT_HEX)
@pytest.mark.parametrize("extra, found", [({"to": WRONG_TO}, [TO_BAD]), ({"value": "1"}, [VALUE_BAD]),
                                          ({"to": WRONG_TO, "value": "1"}, [TO_BAD, VALUE_BAD])])
def test_data_that_is_not_hex_names_every_mismatch_already_found(data, extra, found):  # mutant: M257, red on 713e18c
    """The data is read after the Router and the value: a refusal there keeps what was already found,
    as the selector and decode refusals do. The input is not echoed."""
    e = early_refusal({**FX["tx"], **extra, "data": data})
    assert e.details == {"mismatches": [NOT_HEX_WHY, *found]}
    assert str(e) == "; ".join([NOT_HEX_WHY, *found])


@pytest.mark.parametrize("data", NOT_HEX)
def test_data_that_is_not_hex_alone_carries_no_mismatch_list(data):  # pin: one code, never a bare ValueError
    e = early_refusal({**FX["tx"], "data": data})
    assert e.details is None and str(e) == NOT_HEX_WHY


# ---- Base Builder Code (ERC-8021): the exact suffix, on Base only, removed once ---------------

CODE = b"bc_rr7fua1b"
SFX = (CODE + bytes([len(CODE), 0]) + bytes.fromhex("8021") * 8).hex()   # codes, length, schema 0, marker
LABEL = "Base Builder Code suffix (exact ERC-8021 bytes)"
TAGGED = {**FX["tx"], "data": FX["tx"]["data"] + SFX}


def on_chain(cid, data):
    """verify_swap on another chain: the fixture call sent to that chain's Router, no approval."""
    return bp.verify_swap(cid, {**FX["tx"], "to": bp.CHAINS[cid]["router"], "data": data}, token_in=TIN,
                          token_out=TOUT, amount_in=AMT, recipient=RCP, min_out=MIN,
                          deadline=int(REQ["deadline"]), route=PV["route"], now=NOW)


def test_suffix_follows_the_erc8021_layout():  # pin: the test's own literal, built from the layout
    assert SFX == "62635f72723766756131620b0080218021802180218021802180218021" and len(SFX) == 58


def test_base_call_with_the_builder_suffix_is_accepted():  # mutants: M114 (constant), M115 (label), M118 (not removed)
    out = verify(TAGGED)
    assert out["ok"] and out["amountIn"] == str(AMT) and out["recipient"] == RCP
    assert LABEL in out["checked"]


def test_label_only_when_the_suffix_is_present():  # mutant: M117 (label always)
    assert LABEL not in verify()["checked"]


@pytest.mark.parametrize("tail", [
    SFX + SFX,                           # twice: removed once, the second copy is trailing bytes (M113)
    "00" * 32 + SFX,                     # bytes between the call and the suffix
    SFX + "00",                          # bytes after the suffix
    SFX[2:],                             # first byte missing
    SFX[:-2],                            # last byte missing
    (b"bc_xxxxxxxb".hex() + SFX[22:]),   # same width, another code (M112)
])
def test_suffix_variants_are_refused_on_base(tail):  # mutants: M8 (lax decode), M112, M113
    assert "does not decode as swapExactIn" in refused({**FX["tx"], "data": FX["tx"]["data"] + tail})


def test_suffix_alone_is_refused():  # pin: the selector check, no mutant of its own
    assert "not swapExactIn calldata" in refused({**FX["tx"], "data": "0x" + SFX})


@pytest.mark.parametrize("kw,field", [({"amount_in": AMT + 1}, "amountIn"),
                                      ({"recipient": "0x" + "22" * 20}, "recipient")])
def test_suffix_does_not_relax_the_other_checks(kw, field):  # mutants: M11, M12
    with pytest.raises(bp.BPError) as e:
        verify(TAGGED, **kw)
    assert e.value.code == "calldata_mismatch" and any(m.startswith(field) for m in e.value.details["mismatches"])


@pytest.mark.parametrize("cid", [10, 42161])
def test_suffix_is_refused_off_base(cid):  # mutants: M99 (suffix on every chain), M8
    assert on_chain(cid, FX["tx"]["data"])["ok"]                   # control: the bare call passes there
    with pytest.raises(bp.BPError) as e:
        on_chain(cid, FX["tx"]["data"] + SFX)
    assert e.value.code == "calldata_mismatch" and "does not decode as swapExactIn" in str(e.value)


def test_verify_tool_accepts_the_suffix_on_base_only(monkeypatch):  # mutant: M99
    import importlib.util
    spec = importlib.util.spec_from_file_location("bpplugin_sfx", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bpplugin_sfx"] = mod
    spec.loader.exec_module(mod)
    monkeypatch.setattr(bp.time, "time", lambda: NOW)
    args = {"token_in": TIN, "token_out": TOUT, "amount_in": str(AMT), "recipient": RCP, "min_out": str(MIN),
            "data": TAGGED["data"], "value": "0"}
    ok = json.loads(mod.verify_calldata({**args, "chain": "base", "to": bp.CHAINS[8453]["router"]}))
    assert ok["ok"] and LABEL in ok["result"]["checked"]
    op = json.loads(mod.verify_calldata({**args, "chain": "optimism", "to": bp.CHAINS[10]["router"]}))
    assert not op["ok"] and op["code"] == "calldata_mismatch" and "does not decode as swapExactIn" in op["error"]


# ---- quote: the node's canExecute gates the transaction ---------------------------------------

HEAD = {"number": "0x10", "hash": "0x" + "ab" * 32}


def _node(url, method, params):
    """A fake node for quote(): Base chain id, one block header at "latest"; any other read answers the chain id."""
    return dict(HEAD) if method == "eth_getBlockByNumber" else hex(8453)


def _quote(monkeypatch, *, can_execute, min_out, hosted_verdict, server, tx=None):
    """quote() with the network replaced: the node returns the fixture preview with canExecute set,
    and the hosted decode is either honest (txError, no tx) or a liar (a coherent tx anyway)."""
    pv = copy.deepcopy(PV)
    pv["canExecute"] = can_execute
    dec = {"ok": True, "checks": {"verdict": hosted_verdict}, "approval": FX["approval"]}
    if server == "liar" or can_execute:
        dec["tx"] = dict(tx or FX["tx"])
    else:
        dec["txError"] = {"code": "not_executable", "message": "route cannot execute now"}
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://node.invalid")
    monkeypatch.setattr(bp, "rpc", _node)
    monkeypatch.setattr(bp, "read_exact", lambda *a, **k: None)   # no dry-run: never reach node.invalid
    monkeypatch.setattr(bp, "_round", lambda *a: (REQ, pv, dec))
    monkeypatch.setattr(bp.time, "time", lambda: NOW)
    return bp.quote("base", TIN, TOUT, str(AMT), recipient=RCP, min_out=min_out)


@pytest.mark.parametrize("server", ["honest", "liar"])
@pytest.mark.parametrize("hosted_verdict", ["ok", "blocked"])
@pytest.mark.parametrize("min_out", [str(MIN), None])
def test_quote_withholds_tx_when_node_says_blocked(monkeypatch, min_out, hosted_verdict, server):
    """canExecute measured on the user's node outranks the hosted decode: no unsigned tx, no
    verification, txError not_executable, the quote itself still returned. Red under M24."""
    out = _quote(monkeypatch, can_execute=False, min_out=min_out, hosted_verdict=hosted_verdict, server=server)
    assert "unsignedTx" not in out and "verification" not in out and "approval" not in out
    assert out["txError"]["code"] == "not_executable"
    assert out["canExecute"] is False and out["phoenixCheck"]["verdict"] == "blocked"
    assert out["amountOut"] == str(PV["netOut"])


@pytest.mark.parametrize("hosted_verdict", ["ok", "blocked"])
def test_quote_returns_verified_tx_when_node_says_executable(monkeypatch, hosted_verdict):
    """Control: with canExecute true on the node the verified unsigned tx is returned. Red under M25."""
    out = _quote(monkeypatch, can_execute=True, min_out=str(MIN), hosted_verdict=hosted_verdict, server="honest")
    assert out["verification"]["ok"] and out["unsignedTx"]["chainId"] == 8453
    assert "txError" not in out


HOSTED_EXTRA = {"gas": "0x1", "gasLimit": "0x1", "gasPrice": "0x" + "ff" * 16, "maxFeePerGas": "0x" + "ff" * 16,
                "maxPriorityFeePerGas": "0x" + "ff" * 16, "nonce": "0x0", "from": "0x" + "11" * 20, "type": "0x0",
                "accessList": [{"address": "0x" + "22" * 20, "storageKeys": []}], "chainId": 1}


def test_quote_returns_only_the_verified_tx_fields(monkeypatch):  # mutants: M201, M202, red on a5092b2
    """The hosted decode may add gas, fee, nonce, sender or chain fields that verify_swap never reads:
    none of them reaches the unsigned tx or the approval. Gas and fees are your wallet's to set."""
    tx = {**FX["tx"], **HOSTED_EXTRA}
    pv = copy.deepcopy(PV)
    pv["canExecute"] = True
    dec = {"ok": True, "checks": {"verdict": "ok"}, "tx": tx,
           "approval": {**FX["approval"], "gas": "0x1", "maxFeePerGas": "0x" + "ff" * 16}}
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://node.invalid")
    monkeypatch.setattr(bp, "rpc", _node)
    monkeypatch.setattr(bp, "read_exact", lambda *a, **k: None)   # no dry-run: never reach node.invalid
    monkeypatch.setattr(bp, "_round", lambda *a: (REQ, pv, dec))
    monkeypatch.setattr(bp.time, "time", lambda: NOW)
    out = bp.quote("base", TIN, TOUT, str(AMT), recipient=RCP, min_out=str(MIN))
    assert out["verification"]["ok"]
    assert out["unsignedTx"] == {"to": FX["tx"]["to"], "data": FX["tx"]["data"], "value": FX["tx"]["value"],
                                 "chainId": 8453}
    assert out["approval"] == FX["approval"]


def test_quote_returns_the_suffixed_tx_byte_for_byte(monkeypatch):  # mutant: M116 (stripped in place)
    """The unsigned tx is the one verified, Builder Code suffix included."""
    out = _quote(monkeypatch, can_execute=True, min_out=str(MIN), hosted_verdict="ok", server="honest", tx=TAGGED)
    assert out["unsignedTx"]["data"] == FX["tx"]["data"] + SFX and out["unsignedTx"]["chainId"] == 8453
    assert out["verification"]["ok"] and LABEL in out["verification"]["checked"]
# ---- execution cross-check: the Quoter's dry-run (previewPlanExact) on your node -----------------
# Expected numbers are literals computed by hand (integer arithmetic), not by the code under test.

def _x(net, same=True, route=None):
    return {"net": net, "samePath": same, "route": route or PV["route"], "raw": "0x"}


def _pv(net_out, can=True):
    return {"netOut": net_out, "canExecute": can}


def test_execution_check_rules():  # mutants: M100 (danger line), M101 (caution off), M102 (revert ok), M220, M222
    assert bp.execution_check(_pv(10_000), None, 50)["verdict"] == "not established"
    assert bp.execution_check(_pv(10_000), {"reverted": True}, 50)["verdict"] == "danger"
    assert bp.execution_check(_pv(10_000, can=False), {"reverted": True}, 50)["verdict"] == "blocked"
    ok = bp.execution_check(_pv(10_050), _x(10_000), 50)
    assert (ok["verdict"], ok["gapBps"]) == ("ok", 50)                 # exactly the tolerance
    assert bp.execution_check(_pv(10_051), _x(10_000), 50)["verdict"] == "caution"
    assert bp.execution_check(_pv(9_949), _x(10_000), 50)["verdict"] == "caution"
    assert bp.execution_check(_pv(12_000), _x(10_000), 50)["verdict"] == "danger"    # 2000 = the line, inclusive
    over = bp.execution_check(_pv(12_001), _x(10_000), 50)
    assert (over["verdict"], over["gapBps"]) == ("danger", 2001)


def test_execution_check_gap_truncates_toward_zero():  # mutant: M103 (floor division)
    # AAPLc buy: preview 152974859, dry-run net 274176847 → -4420.5… bps → -4420 (BigInt division)
    g = bp.execution_check(_pv(152_974_859), _x(274_176_847), 50)
    assert (g["gapBps"], g["verdict"]) == (-4420, "caution")


def test_execution_check_other_path_says_so():
    g = bp.execution_check(_pv(10_000), _x(10_000, same=False), 50)
    assert g["samePath"] is False and "different path" in g["note"]


EXEC_VECTORS = json.loads((ROOT / "tests/fixtures/exec-check-vectors.json").read_text())


@pytest.mark.parametrize("c", EXEC_VECTORS["cases"], ids=[c["why"] for c in EXEC_VECTORS["cases"]])
def test_execution_check_matches_the_sdk_vectors(c):  # mutants: M220, M221, M222, red on a5092b2
    """Same verdict, reported gap and note as @blazephoenix/sdk executionCheck: the expected values in
    the fixture were produced by the SDK (4b47e46), not by this plugin. The hard line is inclusive and
    the thresholds compare the unrounded gap; only the reported gapBps is truncated toward zero."""
    assert bp.HARD_IMPACT_BPS == EXEC_VECTORS["hardImpactBps"]
    x = {"reverted": True} if c["net"] is None else _x(int(c["net"]), same=c["samePath"])
    got = bp.execution_check(_pv(int(c["pvNetOut"]), can=c["canExecute"]), x, c["tol"])
    assert (got["verdict"], got.get("gapBps"), got["note"]) == (
        c["expect"]["verdict"], c["expect"]["gapBps"], c["expect"]["note"])


def test_same_path_compares_pools_not_amounts():  # mutant: M104 (path check always true)
    r = copy.deepcopy(PV["route"])
    r[1] = r[1] + 1                                              # another total: same path
    assert bp.same_path(r, PV["route"])
    r2 = copy.deepcopy(PV["route"])
    leg = list(r2[0][0][4][0])
    leg[0] = "0x" + "11" * 20                                    # another pool
    r2[0][0][4][0] = leg
    assert not bp.same_path(r2, PV["route"])


@pytest.mark.parametrize("answer, want", [
    ({"jsonrpc": "2.0", "id": 1, "error": {"code": 3, "message": "execution reverted", "data": "0x08c379a0"}}, "reverted"),
    ({"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "execution reverted"}}, "reverted"),
    ({"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "header not found"}}, None),
    ("network", None),
])
def test_read_exact_tells_revert_from_unreadable(monkeypatch, answer, want):  # mutant: M105
    def fake(url, body, secret=None):
        if answer == "network":
            raise bp.BPError("network", "down")
        return answer
    monkeypatch.setattr(bp, "_http", fake)
    x = bp.read_exact(8453, "https://node.invalid", TIN, TOUT, AMT)
    assert x == {"reverted": True} if want else x is None


def test_find_addr_rejects_underscored_hex():  # CodeRabbit #11: int(a, 16) accepts "_"
    with pytest.raises(bp.BPError):
        bp._find_addr("0x1_" + "2" * 38)


def test_read_exact_deducts_the_fee_rounded_up(monkeypatch):  # mutant: M106 (fee rounded down)
    raw = "0x" + bp._enc(bp.EXACT_OUT, [PV["route"], 274_946_698]).hex()
    monkeypatch.setattr(bp, "_http", lambda url, body, secret=None: {"result": raw})
    x = bp.read_exact(8453, "https://node.invalid", TIN, TOUT, AMT)
    assert x["net"] == 274_176_847 and x["raw"] == raw            # 274946698 - ceil(274946698*28/1e4)
    empty = "0x" + bp._enc(bp.EXACT_OUT, [[[]] + list(PV["route"][1:]), 0]).hex()
    monkeypatch.setattr(bp, "_http", lambda url, body, secret=None: {"result": empty})
    assert bp.read_exact(8453, "https://node.invalid", TIN, TOUT, AMT) == {"reverted": True}


def _round_net(monkeypatch, x, dec_out):
    """_round with a fake hosted API and node: returns the decode body it sent."""
    data = "0x" + bp.SEL_PREVIEW + bp._enc(["address", "address", "uint256", "uint256"], [TIN, TOUT, AMT, MIN]).hex()
    c = bp.CHAINS[8453]
    sent = {}

    def http(url, body=None, secret=None):
        if "/prepare" in url:
            return {"ok": True, "request": REQ, "call": {"to": c["quoter"], "data": data},
                    "contracts": {"router": c["router"]}}
        sent.update(body)
        return {"ok": True, "amountOut": str(dec_out), "grossAmountOut": str(PV["grossOut"]),
                "tokenIn": TIN, "tokenOut": TOUT}
    monkeypatch.setattr(bp, "_http", http)
    monkeypatch.setattr(bp, "rpc", lambda url, method, params: FX["result"])
    bp._round(8453, "https://node.invalid", TIN, TOUT, AMT, MIN, RCP, 50, x, "0x1")
    return sent


def test_round_sends_the_dry_run_only_on_the_same_path(monkeypatch):  # mutant: M107
    same = {"net": PV["netOut"] + 7, "route": copy.deepcopy(PV["route"]), "raw": "0xabc"}
    assert _round_net(monkeypatch, same, PV["netOut"] + 7)["exactResult"] == "0xabc"
    other = copy.deepcopy(PV["route"])
    other[0][0][4][0] = ["0x" + "11" * 20] + list(other[0][0][4][0][1:])
    assert "exactResult" not in _round_net(monkeypatch, {"net": 1, "route": other, "raw": "0xabc"}, PV["netOut"])
    assert _round_net(monkeypatch, {"reverted": True}, PV["netOut"])["exactResult"] == "0x"


def test_round_refuses_a_decode_that_ignores_the_dry_run(monkeypatch):
    same = {"net": PV["netOut"] + 7, "route": copy.deepcopy(PV["route"]), "raw": "0xabc"}
    with pytest.raises(bp.BPError) as e:
        _round_net(monkeypatch, same, PV["netOut"])
    assert e.value.code == "decode_mismatch"


def _quote_x(monkeypatch, x, server="honest", min_out=None):
    pv = copy.deepcopy(PV)
    dec = {"ok": True, "checks": {"verdict": "ok"}, "approval": FX["approval"], "tx": dict(FX["tx"])}
    if x is not None and not x.get("reverted"):
        x.setdefault("samePath", True)
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://node.invalid")
    monkeypatch.setattr(bp, "rpc", _node)
    monkeypatch.setattr(bp, "read_exact", lambda *a: x)
    monkeypatch.setattr(bp, "_round", lambda *a: (REQ, pv, dec))
    monkeypatch.setattr(bp.time, "time", lambda: NOW)
    return bp.quote("base", TIN, TOUT, str(AMT), recipient=RCP, min_out=min_out)


def test_quote_withholds_tx_when_the_dry_run_finds_no_fill(monkeypatch):  # mutant: M108
    out = _quote_x(monkeypatch, {"reverted": True}, min_out=str(MIN))
    assert "unsignedTx" not in out and out["txError"]["code"] == "execution_mismatch"
    assert out["phoenixCheck"]["verdict"] == "danger"


def test_quote_uses_the_dry_run_net_and_flags_the_gap(monkeypatch):  # mutants: M109, M110
    net = PV["netOut"] * 18 // 10                                 # execution pays 1.8x the preview
    out = _quote_x(monkeypatch, {"net": net, "route": PV["route"], "raw": "0x"}, min_out=str(MIN))
    assert out["amountOut"] == str(net) and out["amountOutBasis"] == "exact"
    assert out["phoenixCheck"]["verdict"] == "caution" and out["phoenixCheck"]["execution"]["gapBps"] == -4444


def test_quote_other_path_keeps_the_preview(monkeypatch):
    out = _quote_x(monkeypatch, {"net": PV["netOut"] * 2, "route": PV["route"], "raw": "0x", "samePath": False},
                   min_out=str(MIN))
    assert out["amountOut"] == str(PV["netOut"]) and out["amountOutBasis"] == "preview"


def test_quote_refuses_a_tx_signed_below_the_dry_run_minimum(monkeypatch):  # mutant: M111
    """No min_out given: the decode must raise the signed minimum to the dry-run net less slippage;
    a tx carrying only the preview-based minimum is refused."""
    net = PV["netOut"] * 18 // 10
    with pytest.raises(bp.BPError) as e:
        _quote_x(monkeypatch, {"net": net, "route": PV["route"], "raw": "0x"})
    assert e.value.code == "calldata_mismatch"



# ---- one block for the preview and the dry-run, pinned by hash -----------------------------------

def _quote_pin(monkeypatch, head):
    """quote() with a fake node whose "latest" header is `head`: returns the block tag each read got."""
    seen = []
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://node.invalid")
    monkeypatch.setattr(bp, "rpc", lambda url, method, params: head if method == "eth_getBlockByNumber" else hex(8453))
    monkeypatch.setattr(bp, "read_exact", lambda *a: seen.append(("dry-run", a[-1])))
    monkeypatch.setattr(bp, "_round", lambda *a: seen.append(("preview", a[-1])) or (REQ, copy.deepcopy(PV), {"ok": True}))
    monkeypatch.setattr(bp.time, "time", lambda: NOW)
    bp.quote("base", TIN, TOUT, str(AMT), min_out=str(MIN))
    return seen


@pytest.mark.parametrize("hexes", ["ab", "AB", "0f"])
def test_quote_pins_preview_and_dry_run_to_one_block_hash(monkeypatch, hexes):  # mutants: M168, M169, red on f562351
    """A pin by number reads the block that replaced it after a reorg at the same height, and both reads would
    still claim one block; the hash pin (EIP-1898, requireCanonical) makes the node refuse instead."""
    seen = _quote_pin(monkeypatch, {"number": "0x10", "hash": "0x" + hexes * 32})
    pin = {"blockHash": "0x" + hexes.lower() * 32, "requireCanonical": True}
    assert seen == [("dry-run", pin), ("preview", pin)]


@pytest.mark.parametrize("head", [None, "0x10", {"number": "0x10"}, {"hash": "0x" + "ab" * 32},
                                  {"number": "0x10", "hash": "0x" + "ab" * 31 + "a"},
                                  {"number": "0x10", "hash": "0x" + "ab" * 32 + "a"},
                                  {"number": "0x10", "hash": "0x" + "zz" * 32}, {"number": 16, "hash": "0x" + "ab" * 32}])
def test_quote_refuses_a_block_it_cannot_pin(monkeypatch, head):  # mutant: M168, red on f562351
    """No header, no number, a short, long or non-hex hash: rpc_error before any read, never a pin by number."""
    with pytest.raises(bp.BPError) as e:
        _quote_pin(monkeypatch, head)
    assert e.value.code == "rpc_error"


# ---- chain ids: an int, never a bool or a float that compares equal ------------------------------

def _round_chain(monkeypatch, cid, chain_id):
    """_round on chain `cid` with a fake hosted API whose prepare echoes chainId as `chain_id`."""
    c = bp.CHAINS[cid]
    data = "0x" + bp.SEL_PREVIEW + bp._enc(["address", "address", "uint256", "uint256"], [TIN, TOUT, AMT, MIN]).hex()

    def http(url, body=None, secret=None):
        if "/prepare" in url:
            return {"ok": True, "request": {**REQ, "chainId": chain_id}, "call": {"to": c["quoter"], "data": data},
                    "contracts": {"router": c["router"]}}
        return {"ok": True, "amountOut": str(PV["netOut"]), "grossAmountOut": str(PV["grossOut"]),
                "tokenIn": TIN, "tokenOut": TOUT}
    monkeypatch.setattr(bp, "_http", http)
    monkeypatch.setattr(bp, "rpc", lambda url, method, params: FX["result"])
    return bp._round(cid, "https://node.invalid", TIN, TOUT, AMT, MIN, RCP, 50, None, "0x1")


@pytest.mark.parametrize("cid,chain_id", [(1, True), (1, 1.0), (8453, 8453.0)])
def test_round_refuses_a_chain_id_that_is_not_an_int(monkeypatch, cid, chain_id):  # mutant: M159, M160, M19, red on f562351
    with pytest.raises(bp.BPError) as e:
        _round_chain(monkeypatch, cid, chain_id)
    assert e.value.code == "prepare_mismatch"


def test_round_accepts_the_int_chain_id(monkeypatch):
    req, _pv, _dec = _round_chain(monkeypatch, 1, 1)
    assert req["chainId"] == 1


# ---- slippage_bps: an int, never a string, a bool or a float -------------------------------------

@pytest.mark.parametrize("slip", ["50", True, 50.0])
def test_quote_refuses_a_slippage_that_is_not_an_int(monkeypatch, slip):  # mutant: M163, red on f562351
    monkeypatch.delenv("BLAZEPHOENIX_RPC_BASE", raising=False)
    with pytest.raises(bp.BPError) as e:
        bp.quote("base", TIN, TOUT, str(AMT), slippage_bps=slip)
    assert e.value.code == "bad_request" and "slippage_bps" in str(e.value)


def test_quote_takes_an_int_slippage_past_validation(monkeypatch):
    monkeypatch.delenv("BLAZEPHOENIX_RPC_BASE", raising=False)
    with pytest.raises(bp.BPError) as e:
        bp.quote("base", TIN, TOUT, str(AMT), slippage_bps=50)
    assert e.value.code == "rpc_required"


def test_quote_tool_refuses_a_string_slippage(monkeypatch):  # mutant: M163, red on f562351
    import importlib.util
    spec = importlib.util.spec_from_file_location("bpplugin_slip", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bpplugin_slip"] = mod
    spec.loader.exec_module(mod)
    monkeypatch.delenv("BLAZEPHOENIX_RPC_BASE", raising=False)
    out = json.loads(mod.quote({"chain": "base", "token_in": TIN, "token_out": TOUT, "amount_in": str(AMT),
                                "slippage_bps": "50"}))
    assert not out["ok"] and out["code"] == "bad_request" and "slippage_bps" in out["error"]


@pytest.mark.parametrize("num", ["0xzz", "0x", "0x1g", "0x 1"])
def test_snapshot_refuses_a_malformed_block_number(monkeypatch, num):  # mutant: M170, red on 02b4053
    """A header whose number is not hex is the node's fault: rpc_error by name, never a bare ValueError."""
    monkeypatch.setattr(bp, "rpc", lambda url, method, params: {"number": num, "hash": "0x" + "ab" * 32})
    with pytest.raises(bp.BPError) as e:
        bp._snapshot("https://node.invalid", "latest")
    assert e.value.code == "rpc_error"


def test_same_path_compares_the_aux_id_not_the_amounts():
    r2 = copy.deepcopy(PV["route"])
    r2[0][0][4][0][7] += 1                                       # amountIn of the leg: may differ
    r2[0][0][4][0][8] += 1                                       # expectedOut of the leg: may differ
    assert bp.same_path(r2, PV["route"])
    r2[0][0][4][0][9] = "0x" + "22" * 32                         # auxId selects a V4 pool: may not differ
    assert not bp.same_path(r2, PV["route"])


def test_quote_keeps_an_exact_zero(monkeypatch):
    out = _quote_x(monkeypatch, {"net": 0, "route": PV["route"], "raw": "0x"}, min_out=str(MIN))
    assert out["amountOut"] == "0" and out["amountOutBasis"] == "exact" and "unsignedTx" not in out


def test_quote_signs_the_dry_run_minimum_even_when_below_the_preview_one(monkeypatch):
    asked = []
    net = PV["netOut"] - PV["netOut"] // 100                      # dry-run 1% under the preview, slippage 50 bps
    monkeypatch.setattr(bp, "read_exact", lambda *a: {"net": net, "route": PV["route"], "raw": "0x", "samePath": True})
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://node.invalid")
    monkeypatch.setattr(bp, "rpc", _node)
    monkeypatch.setattr(bp, "_round", lambda cid, url, tin, tout, amt, mn, *a: (asked.append(mn), (REQ, copy.deepcopy(PV), {"ok": True, "checks": {"verdict": "ok"}}))[1])
    bp.quote("base", TIN, TOUT, str(AMT), recipient=RCP)
    assert asked[-1] == net - net * 50 // 10_000 and asked[-1] < asked[-2]


def test_quote_refuses_a_route_that_changed_between_the_two_reads(monkeypatch):  # mutant: M189
    calls = []
    net = PV["netOut"] - PV["netOut"] // 100
    monkeypatch.setattr(bp, "read_exact", lambda *a: {"net": net, "route": PV["route"], "raw": "0x", "samePath": True})
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://node.invalid")
    monkeypatch.setattr(bp, "rpc", _node)

    def fake_round(*a):
        pv = copy.deepcopy(PV)
        calls.append(1)
        if len(calls) == 3:                                     # the read at the dry-run minimum
            pv["route"][0][0][4][0][9] = "0x" + "22" * 32
        return REQ, pv, {"ok": True, "checks": {"verdict": "ok"}}
    monkeypatch.setattr(bp, "_round", fake_round)
    with pytest.raises(bp.BPError) as e:
        bp.quote("base", TIN, TOUT, str(AMT), recipient=RCP)
    assert e.value.code == "decode_mismatch" and len(calls) == 3


# ---- the dry-run minimum goes out as userMinOut only when it is below the preview-based one -------
# A fake Quoter and hosted decode, modelled on the deployed ones: canExecute is netOut > 0 and
# netOut >= max(userMinOut, ironFloor) (BlazePhoenixQuoter previewPlanWithMinOut); the signed minimum
# is max(userMinOut, max(dry-run net less slippage, effectiveMinOut)) (site worker/codec.ts decode).

P = PV["netOut"]


def _net_for(vmin, s):
    """The smallest dry-run net whose net less s bps (floored) reaches vmin: plain integers, not bp."""
    n = vmin * 10_000 // (10_000 - s) - 2
    while n - n * s // 10_000 < vmin:
        n += 1
    return n


def _quote_site(monkeypatch, net, slip, min_out=None):
    """quote() against the fake Quoter and decode: returns the answer, the userMinOut of each read and the
    minimum each calldata verification required."""
    asked, verified = [], []

    def fake_round(cid, url, tin, tout, amt, umin, rcp, s, x, block):
        asked.append(umin)
        pv = copy.deepcopy(PV)
        pv["effectiveMinOut"] = max(umin, PV["ironFloor"])
        pv["canExecute"] = P > 0 and P >= pv["effectiveMinOut"]
        dec = {"ok": True, "checks": {"verdict": "ok"}, "approval": FX["approval"]}
        if not pv["canExecute"]:
            dec["txError"] = {"code": "not_executable", "message": "the Quoter says this route cannot execute now"}
        else:
            signed = max(umin, max(net - net * s // 10_000, pv["effectiveMinOut"]))
            args = [PV["route"], AMT, signed, RCP, int(REQ["deadline"])]
            dec["tx"] = {**FX["tx"], "data": "0x" + bp.SEL_SWAP + bp._enc(bp.SWAP_IN, args).hex()}
        return REQ, pv, dec
    real = bp.verify_swap
    monkeypatch.setattr(bp, "verify_swap", lambda *a, **k: verified.append(k["min_out"]) or real(*a, **k))
    monkeypatch.setattr(bp, "read_exact", lambda *a: {"net": net, "route": PV["route"], "raw": "0x", "samePath": True})
    monkeypatch.setenv("BLAZEPHOENIX_RPC_BASE", "https://node.invalid")
    monkeypatch.setattr(bp, "rpc", _node)
    monkeypatch.setattr(bp, "_round", fake_round)
    monkeypatch.setattr(bp.time, "time", lambda: NOW)
    out = bp.quote("base", TIN, TOUT, str(AMT), recipient=RCP, min_out=min_out, slippage_bps=slip)
    return out, asked, verified


@pytest.mark.parametrize("slip", [0, 5, 10])
def test_quote_signs_a_dry_run_above_the_preview_at_low_slippage(monkeypatch, slip):  # mutant: M190, red on d67b471
    """Seen live on Base (0.001 WETH to USDC): the dry-run paid 21 bps over the preview, and at 5 and 10 bps
    the dry-run minimum sent as userMinOut exceeded the preview net, so the Quoter said canExecute false and
    no tx came back. The decode raises the signed minimum itself: two reads, a tx at the dry-run minimum."""
    net = P * 10_021 // 10_000
    want = net - net * slip // 10_000
    assert want > P                                              # the case: above the preview net itself
    out, asked, verified = _quote_site(monkeypatch, net, slip)
    assert "txError" not in out and out["unsignedTx"]["chainId"] == 8453
    assert out["verification"]["userMinOut"] == str(want) and verified == [want]
    assert asked == [1, P - P * slip // 10_000]


@pytest.mark.parametrize("over", [0, 1])
def test_quote_dry_run_minimum_at_the_preview_net_and_one_wei_over(monkeypatch, over):  # mutant: M190, red on d67b471
    """Boundary: a dry-run minimum equal to the preview net was still executable when sent (on d67b471 only the
    extra read is red); one wei over was not (no tx on d67b471)."""
    net = _net_for(P + over, 10)
    out, asked, verified = _quote_site(monkeypatch, net, 10)
    assert "txError" not in out and out["verification"]["userMinOut"] == str(P + over) and verified == [P + over]
    assert asked == [1, P - P * 10 // 10_000]


@pytest.mark.parametrize("slip", [5, 50])
@pytest.mark.parametrize("below", ["one percent", "one wei"])
def test_quote_sends_a_dry_run_minimum_below_the_preview_one(monkeypatch, slip, below):  # mutant: M191
    """Below the preview-based minimum the decode would keep the higher one: the third read sends the dry-run
    minimum, and that is what the tx signs and the verification requires."""
    mn = P - P * slip // 10_000
    net = P - P // 100 if below == "one percent" else _net_for(mn - 1, slip)
    want = net - net * slip // 10_000
    assert want < mn
    out, asked, verified = _quote_site(monkeypatch, net, slip)
    assert asked == [1, mn, want]
    assert "txError" not in out and out["verification"]["userMinOut"] == str(want) and verified == [want]


@pytest.mark.parametrize("net", [P * 10_021 // 10_000, P - P // 100])
def test_quote_keeps_an_explicit_min_out_on_every_read(monkeypatch, net):  # mutant: M192
    """An explicit min_out is the userMinOut of the one read and the minimum the verification requires."""
    mine = P - 7
    out, asked, verified = _quote_site(monkeypatch, net, 10, min_out=str(mine))
    assert asked == [mine] and verified == [mine] and "txError" not in out
