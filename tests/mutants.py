"""Code mutants: each one is applied to a copy of bp.py and the suite must go red.

Run: python tests/mutants.py   (live tests join in when BLAZEPHOENIX_RPC_BASE is set)."""
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
MUTANTS = {
    "M1 array element offset": ("o + 32 + _word(d, o + 32 + 32 * i)", "o + _word(d, o + 32 + 32 * i)"),
    "M2 head size": ("return 32 if _dyn(t) or isinstance(t, str) else", "return 32 if _dyn(t) or True else"),
    "M3 preview field order": ('"netOut", "ironFloor"', '"ironFloor", "netOut"'),
    "M4 dirty address accepted": ("if w >> 160:", "if False:"),
    "M5 int range unchecked": ("if w >> bits:", "if False:"),
    "M6 swap selector": ('SEL_SWAP = "36457c51"', 'SEL_SWAP = "36457c52"'),
    "M7 route equality dropped": ("if route is not None and r != route:", "if False:"),
    "M8 canonical check dropped": ("if strict and _enc(types, v) != data:", "if False:"),
    "M9 router not checked": ("if str(tx.get(\"to\", \"\")).lower() != c[\"router\"].lower():", "if False:"),
    "M10 value not checked": ("if int(str(tx.get(\"value\", \"0\")), 0) != 0:", "if False:"),
    "M11 amount not checked": ("if amt != amount_in:", "if False:"),
    "M12 recipient not checked": ("if to != rcp:", "if False:"),
    "M13 minimum not checked": ("if mn < max(min_out, 1):", "if False:"),
    "M14 deadline not pinned": ("if deadline is not None and dl != deadline:", "if False:"),
    "M15 deadline window dropped": ("if not now < dl <= now + MAX_DEADLINE_SEC:", "if False:"),
    "M16 route shape dropped": ("if not route_consistent(r, tin, tout):", "if False:"),
    "M17 approval not checked": ("if approval is not None and (", "if False and ("),
    "M18 caution threshold": ("impact >= CAUTION_IMPACT_BPS", "impact > CAUTION_IMPACT_BPS"),
    "M19 prepare not checked": ('raise BPError("prepare_mismatch"', 'pass  # BPError("prepare_mismatch"'),
    "M20 decode not cross-checked": ('raise BPError("decode_mismatch"', 'pass  # BPError("decode_mismatch"'),
    "M22 BZPX refusal dropped": ('    if s.upper() == "BZPX":\n        raise', '    if False:\n        raise'),
    "M23 BZPX address put back": ('USDC="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913")),',
                                  'USDC="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", BZPX="0x' + "00" * 19 + '01")),'),
    "M24 node canExecute gate dropped": ('if dec.get("tx") and not pv["canExecute"]:', 'if False:'),
    "M25 node gate withholds every tx": ('if dec.get("tx") and not pv["canExecute"]:', 'if dec.get("tx"):'),
    "M26 USD max instead of min": ("usd = min(measured)", "usd = max(measured)"),
    "M27 USD leg 2 not scaled by refX": ('* pvs[1][0]["netOut"] // ref', '* pvs[1][0]["netOut"] // 10**18'),
    "M28 USD spread bps over min": ("(hi - lo) * 10_000 // hi", "(hi - lo) * 10_000 // lo"),
    "M29 USD allowFailure false": ('return [target, True, "0x" + sel', 'return [target, False, "0x" + sel'),
    "M30 USD netOut 0 counted": ('if pv["netOut"] == 0:', "if False:"),
    "M31 USD 0-hop route accepted": ('if not pv["route"][0]:', "if False:"),
    "M32 USD scaled 0 counted": ("if usd == 0:", "if False:"),
    "M33 USD trailing zeros kept": ('s[len(s) - decimals:].rstrip("0")', "s[len(s) - decimals:]"),
    # M34/M40/M64 re-anchored on purpose with the marginal price: the unit price is read from the reference ladder,
    # which needs decimals(token); the 2nd aggregate now ends with the ladder reads.
    "M34 USD unit price without token decimals": ("    if dt is None:\n        return no(", "    if False:\n        return no("),
    "M35 USD formatted without dollar decimals": ('        if dd is not None:\n            out["usd"]', '        if True:\n            out["usd"]'),
    "M36 USD uint128 cap off by one": ("if amt > MAX_USD_AMOUNT:", "if amt > MAX_USD_AMOUNT + 1:"),
    "M37 USD identity branch dropped": ("if tok == dol:   # the dollar token itself", "if False:   # the dollar token itself"),
    "M38 USD WETH via for WETH": ("if tok != weth:", "if True:"),
    "M39 USD requested block not checked": ("if n is None or (pin is not None and n != pin):", "if n is None:"),
    "M40 USD second request at latest": ("for a, b, s in lad]], at)", 'for a, b, s in lad]], "latest")'),
    "M41 USD pin of request 2 not checked": ('if _uint_result(res2[0], ["uint256"]) != n:', "if False:"),
    "M42 USD route tokens not deduplicated": ("skip.add(t)", "pass"),
    "M43 USD cap of 9 vias": ("MAX_VIAS = 8", "MAX_VIAS = 9"),
    "M44 USD previewPlan selector": ('SEL_PLAN = "49d5f197"', 'SEL_PLAN = "49d5f198"'),
    "M45 USD bytes padding": ("bytes(-len(b) % 32)", "bytes(len(b) % 32)"),
    "M46 USD bytes length unchecked": ("if n > len(d) - o - 32:", "if False:"),
    "M47 USD identity formatted without decimals": ('        if dd is not None:\n            out.update(usd=', '        if True:\n            out.update(usd='),
    "M48 USD spread bps an int": ('"bps": str((hi - lo) * 10_000 // hi)', '"bps": (hi - lo) * 10_000 // hi'),
    "M49 USD basis says maximum": ("The value is the minimum over measured vias", "The value is the maximum over measured vias"),
    "M50 USD scaledFrom only when measured": ("if len(legs) > 1:   # a two-leg via", "if len(legs) > 1 and not bad:   # a two-leg via"),
    "M51 USD leg number in the reason": ("reason=bad[0])", 'reason="leg 1: " + bad[0])'),
    "M52 USD empty revert data named": ('    if not b:\n        return "call reverted (no reason)"', '    if False:\n        return "call reverted (no reason)"'),
    "M53 USD error table selector": ('"765afc20": ("QuoterE"', '"765afc21": ("QuoterE"'),
    "M54 USD bool argument as Python word": ('str(a).lower() if t == "bool"', 'str(a) if t == "bool"'),
    "M55 USD last failing leg named": ("reason=bad[0])", "reason=bad[-1])"),
    "M56 USD undecodable answer worded apart": ('return None, "undecodable Quoter result"', 'return None, "answer does not decode"'),
    "M57 USD leg route shape not checked": ('if not route_consistent(pv["route"], tin, tout):', "if False:"),
    "M58 USD refX above the Router cap kept": ("if 0 < ref <= MAX_USD_AMOUNT:", "if ref:"),
    "M59 USD refX cap off by one": ("if 0 < ref <= MAX_USD_AMOUNT:", "if 0 < ref < MAX_USD_AMOUNT:"),
    "M60 USD short error payload raises": ('        except BPError:\n            pass\n    return f"call reverted', '        except ZeroDivisionError:\n            pass\n    return f"call reverted'),
    "M61 USD block from Multicall3 on Arbitrum": ("if cid in ARBSYS_BLOCK_CHAINS else", "if False else"),
    "M62 USD Robinhood left out of ArbSys": ("ARBSYS_BLOCK_CHAINS = (42161, 4663)", "ARBSYS_BLOCK_CHAINS = (42161,)"),
    "M63 USD ArbSys on every chain": ("if cid in ARBSYS_BLOCK_CHAINS else", "if True else"),
    "M64 USD second aggregate pinned by number": ("for a, b, s in lad]], at)", "for a, b, s in lad]], hex(n))"),
    "M65 USD lost hash not retried": ("SNAPSHOT_TRIES = 2", "SNAPSHOT_TRIES = 1"),
    "M65b USD lost hash retried twice": ("SNAPSHOT_TRIES = 2", "SNAPSHOT_TRIES = 3"),
    "M66 USD both aggregates pinned by number": ('return int(num, 16), {"blockHash": bh.lower(), "requireCanonical": True}',
                                                 "return int(num, 16), num"),
    "M67 USD header read at latest": ("n, at = _snapshot(url, tag)", 'n, at = _snapshot(url, "latest")'),
    "M68 USD header number not checked against the pin": ("if pin is not None and n != pin:", "if False:"),
    "M21 URL echoed in errors": ("{'your RPC' if secret else urllib.parse.urlsplit(url).netloc}", "{url}"),
    "M69 node error text not scrubbed": ("clean = _scrub(msg, url) if isinstance(msg, str) else None", "clean = msg if isinstance(msg, str) else None"),
    "M70 key pieces not removed": ("text = _cut(text, _order(longs))", "pass"),
    "M71 bare hostname not removed": ('p["netloc"], p["host"], p["path"]', 'p["netloc"], "", p["path"]'),
    "M72 decoded path segments not removed": ("segs += [urllib.parse.unquote(s) for s in segs]", "pass"),
    "M73 short credential trusted": ("if any(len(_skel(c)[0]) < _SHORT for c in creds):", "if False:"),
    "M74 quadratic URL pattern": ('_URL = re.compile(r"://[^\\s\'\\"<>]+")', '_URL = re.compile(r"([a-z][a-z0-9+.-]*://)[^\\s\'\\"<>]+", re.I)'),
    "M75 short path segments kept": ("text = _alone(text, _skel(p)[0])", "pass"),
    "M76 non-string message printed": ("clean = _scrub(msg, url) if isinstance(msg, str) else None", "clean = _scrub(str(msg), url)"),
    "M77 percent-encoded form missing": ('lambda a: [urllib.parse.quote(urllib.parse.unquote(a), safe="!\'()*~-._")],', "lambda a: [],"),
    "M78 JSON-escaped form missing": ("lambda a: [j for x in (a, urllib.parse.unquote(a)) for j in _json(x)],", "lambda a: [],"),
    "M79 HTML-escaped form missing": ("lambda a: [_html(x) for x in (a, urllib.parse.unquote(a))],", "lambda a: [],"),
    "M80 base64 user info missing": ("longs |= {_skel(basic)[0]}", "pass"),
    "M81 fragment not removed": ('creds += [p["user"], p["pw"], p["frag"]]', 'creds += [p["user"], p["pw"]]'),
    "M82 raw text compared": ('return c.isspace() or unicodedata.category(c) in ("Cc", "Cf", "Cs") or any(a <= ord(c) <= b for a, b in _IGNORABLE)', "return False"),
    "M83 via revert text not scrubbed": ('clean = _scrub(v["reason"], url)', 'clean = v["reason"]'),
    "M84 answers not sealed": ("for url in _secrets() if secrets is None else secrets:", "for url in []:"),
    "M85 seal removes lone pieces": ("longs |= _longs([np, *(", 'longs |= _longs([np, *np.split("/"), *('),
    "M86 one chain's RPC sealed": ("for cid in CHAINS) if u]", "for cid in list(CHAINS)[:1]) if u]"),
    "M87 short threshold lowered": ("_SHORT = 4 ", "_SHORT = 3 "),
    "M88 revert text cut before the scrub": ('decode("utf-8", "replace") if t == "string"', 'decode("utf-8", "replace")[:200] if t == "string"'),
    "M89 slash-escaped JSON form missing": (r'forms += [j, j.replace("/", "\\/")]', "forms += [j]"),
    "M90 short segments compared on raw text": ("sk, where = _skel(text)\n    out, last, i = [], 0, sk.find(k)",
                                                "sk, where = text.lower(), list(range(len(text)))\n    out, last, i = [], 0, sk.find(k)"),
    "M91 seal needs the user info": ('for np in (p["netloc"] + p["path"], p["netloc"].rpartition("@")[2] + p["path"]):', 'for np in (p["netloc"] + p["path"],):'),
    "M92 revert text not cut": ('v["reason"] = _capped(clean) if clean', 'v["reason"] = clean if clean'),
    "M93 revert text not cut once the frame is scrubbed": ("return reason[:len(_ERROR_HEAD) + REVERT_TEXT + 1]", "return reason"),
    "M94 short segment removed inside a word": ("if not any(0 <= j < len(text) and text[j].isascii() and text[j].isalnum() for j in (a - 1, b)):", "if True:"),
    "M95 ASCII-escaped JSON form missing": ("for ascii_only in (False, True):", "for ascii_only in (False, False):"),
    "M96 ASCII- and slash-escaped JSON form missing": (r'forms += [j, j.replace("/", "\\/")]',
                                                       r'forms += [j, j if ascii_only else j.replace("/", "\\/")]'),
    "M97 slash escaped alone missing": (r'return forms + [s.replace("/", "\\/")]', "return forms"),
    "M98 slash-escaped form cut into lone pieces": (r'return forms + [s.replace("/", "\\/")]',
                                                    r'return forms + [s.replace("/", "\\/"), *s.split("/")]'),
    "M99 builder suffix accepted on every chain": ('sfx = BUILDER_SUFFIX.get(cid, b"")', "sfx = BUILDER_SUFFIX[8453]"),
    "M112 any tail of the suffix width removed": ("tagged = bool(sfx) and data.endswith(sfx)", "tagged = bool(sfx) and len(data) > len(sfx)"),
    "M113 suffix removed wherever it appears": ("data = data[:-len(sfx)]", 'data = data.replace(sfx, b"")'),
    "M114 builder suffix constant altered": ('bytes.fromhex("62635f72', 'bytes.fromhex("63635f72'),
    "M115 suffix label omitted": ('(["Base Builder Code suffix (exact ERC-8021 bytes)"] if tagged else [])', "[]"),
    "M116 suffix stripped from the caller's tx in place": ("data = data[:-len(sfx)]", 'data = data[:-len(sfx)]; tx["data"] = "0x" + data.hex()'),
    "M117 suffix label always present": ('ERC-8021 bytes)"] if tagged else [])', 'ERC-8021 bytes)"] if True else [])'),
    "M118 suffix not removed": ("    if tagged:   #", "    if False:   #"),
    "M100 execution danger line": ('"danger" if gap > HARD_IMPACT_BPS', '"danger" if gap > 10 * HARD_IMPACT_BPS'),
    "M101 execution caution off": ('"caution" if abs(gap) > tol else "ok"', '"ok"'),
    "M102 dry-run revert treated ok": ('out["verdict"] = "danger" if pv["canExecute"] else "blocked"', 'out["verdict"] = "ok"'),
    "M103 gap floor division": ("gap = abs(d) * 10_000 // net * (1 if d >= 0 else -1)", "gap = d * 10_000 // net"),
    "M104 path check always true": ("    return key(a) == key(b)", "    return True"),
    "M105 every error read as revert": ('revert = err.get("code") == 3 or', 'revert = True or'),
    "M106 fee rounded down": ('"net": out - (out * FEE_BPS + 9_999) // 10_000', '"net": out - (out * FEE_BPS) // 10_000'),
    "M107 dry-run sent on any path": ('send = x is not None and (x.get("reverted") or same_path(x["route"], pv["route"]))', 'send = x is not None'),
    "M108 execution gate dropped": ('elif xc["verdict"] in ("danger", "blocked"):', 'elif False:'),
    "M109 quote ignores the dry-run": ('"amountOut": str(exact_net or pv["netOut"])', '"amountOut": str(pv["netOut"])'),
    "M110 verdict ignores execution": ('max(impact, xv, key=RANK.get)', 'impact'),
    "M111 tx minimum not raised": ("verify_min = max(mn, exact_net - exact_net * slip // 10_000) if exact_net else mn", "verify_min = mn"),
    # find_token (tests/test_find.py)
    "M119 find omitted warning always": ("    if omitted:\n        warnings.append", "    if True:\n        warnings.append"),
    "M120 find getCode at latest": ('rpc(url, "eth_getCode", [a, at])', 'rpc(url, "eth_getCode", [a, "latest"])'),
    "M121 find rungs at latest": ("str(amt), block=n, ladder=False)", "str(amt), ladder=False)"),
    "M122 find metadata at latest": ("for s in (SEL_SYMBOL, SEL_NAME, SEL_DECIMALS)], at)",
                                     'for s in (SEL_SYMBOL, SEL_NAME, SEL_DECIMALS)], "latest")'),
    "M123 find smallest rung kept": ("int(got) > int(best[0])", "int(got) < int(best[0])"),
    "M124 find rungs at 18 decimals": ("amt = 10**d * k", "amt = 10**18 * k"),
    "M125 find decimals None measured": ('    if d is None:\n        return {**out, "reason": "decimals()',
                                         '    if False:\n        return {**out, "reason": "decimals()'),
    "M126 find label without a measurement": ('if c["depth"]["status"] == "measured" and (len(dm) < 2', "if (len(dm) < 2"),
    "M127 find dollar token as its own depth": ("if tok == dollar_token(cid)[1]:", "if False:"),
    "M128 find code not checked": ('has, why = isinstance(code, str) and code.lower() not in ("0x", "0x0", ""), None',
                                   "has, why = True, None"),
    "M129 find codeError not scrubbed": ("has, why = None, _find_text(str(e), REVERT_TEXT)", "has, why = None, str(e)"),
    "M130 find rung reason not scrubbed": ('**({"reason": _find_text(why, REVERT_TEXT)} if why else {})',
                                           '**({"reason": why} if why else {})'),
    "M131 find strip off": ("if unicodedata.category(c) not in FIND_STRIP)", "if unicodedata.category(c) not in ())"),
    "M132 find no redaction": ("    s = _redact(s, _secrets())\n    return FIND_WITHHELD", "    s = s\n    return FIND_WITHHELD"),
    "M133 find URL kept": ('else _URL.sub("://[redacted]", s)[:cap]', "else s[:cap]"),
    "M134 find cut before the scrub": ("    s = _redact(s, _secrets())\n    return FIND_WITHHELD",
                                       "    s = _redact(s[:cap], _secrets())\n    return FIND_WITHHELD"),
    "M135 find text cap 65": ("FIND_TEXT = 64 ", "FIND_TEXT = 65 "),
    "M136 find tie labelled": ("dm[0] > dm[1]", "dm[0] >= dm[1]"),
    "M137 find every candidate may be labelled": ("for c in ranked[:1]:", "for c in ranked:"),
    "M138 find ranked ascending": ('(0, -int(c["depth"]["usdValue"]))', '(0, int(c["depth"]["usdValue"]))'),
    "M139 find not measured ranked first": ('== "measured" else (1, 0))', '== "measured" else (-1, 0))'),
    "M140 find cap 11": ("FIND_MAX = 10 ", "FIND_MAX = 11 "),
    "M141 find excess not counted": ('api["omitted"] + len(excess)', 'api["omitted"]'),
    "M142 find excess not in omittedNotMeasured": ("nm = excess + nm ", "nm = nm "),
    "M143 find omittedNotMeasured always": ('{"omittedNotMeasured": nm} if nm is not None else {}',
                                            '{"omittedNotMeasured": nm} if True else {}'),
    "M144 find empty omittedNotMeasured dropped": ('{"omittedNotMeasured": nm} if nm is not None else {}',
                                                   '{"omittedNotMeasured": nm} if nm else {}'),
    "M145 find query not trimmed": ("q = query.strip() if isinstance(query, str)", "q = query if isinstance(query, str)"),
    "M146 find 100-character query refused": ("0 < len(q) <= FIND_QUERY_MAX", "0 < len(q) < FIND_QUERY_MAX"),
    "M147 find empty query sent": ("0 < len(q) <= FIND_QUERY_MAX", "0 <= len(q) <= FIND_QUERY_MAX"),
    "M148 find onchain falls through": ("if src in FIND_ONCHAIN:", "if False:"),
    "M149 find sources case-sensitive": ('else "onchain").strip().lower()', 'else "onchain").strip()'),
    "M150 find any source read as centralized": ('if src != "centralized":', "if False:"),
    "M151 find node chain not checked": (
        "!= cid:\n        raise BPError(\"rpc_wrong_chain\", f\"your RPC for {CHAINS[cid]['name']} serves another chain\")\n"
        "    api = _find_api(cid, q)",
        "!= cid and False:\n        raise BPError(\"rpc_wrong_chain\", f\"your RPC for {CHAINS[cid]['name']} serves another chain\")\n"
        "    api = _find_api(cid, q)"),
    "M152 find answer chain not checked": ('if r.get("chainId") != cid:', "if False:"),
    "M153 find candidate chain not checked": ('if c.get("chainId") != cid:\n            raise BPError("source_mismatch", "the search proposed a token',
                                              'if False:\n            raise BPError("source_mismatch", "the search proposed a token'),
    "M154 find duplicate accepted": ('if a in seen:\n            raise BPError("source_mismatch", "the search proposed the same',
                                     'if False:\n            raise BPError("source_mismatch", "the search proposed the same'),
    "M155 find search error not scrubbed": ('err = _find_text(r.get("error"), REVERT_TEXT)', 'err = r.get("error")'),
    "M156 find failed source silent": ('[FIND_QUERY_SEEN] + [f"source {s} failed: its proposals are missing" for s in api["failed"]]',
                                       "[FIND_QUERY_SEEN]"),
    "M157 find source error not scrubbed": ('{"error": _find_text(s["error"], REVERT_TEXT)}', '{"error": s["error"]}'),
    "M158 find bad UTF-8 decoded with replacement": ('return bytes.fromhex(b[2:]).decode("utf-8")',
                                                     'return bytes.fromhex(b[2:]).decode("utf-8", "replace")'),
    # USD marginal price: the reference ladder (usd_reference_sizes, _reference, _marginal_at, _measure)
    "M159 USD marginal := usdValue / amountIn": ('size, ref_usd = int(g["amountIn"]), int(g["usdValue"])',
                                                  "size, ref_usd = amt, usd"),
    "M160 USD final rung needs more than STEP": (">= USD_LADDER_STEP), None)", "> USD_LADDER_STEP), None)"),
    "M161 USD reference size not capped at the amount": ("size = min(raw, amt)", "size = raw"),
    "M162 USD reference sizes not checked": ("if [s for s, _ in rungs] != want:", "if False:"),
    "M163 USD a rung that rounds to 0 ends the ladder": ("if raw <= 0:\n            continue", "if raw <= 0:\n            break"),
    "M164 USD decimals outside uint8 accepted": ("not 0 <= dt <= 255", "False"),
    "M165 USD rung value is the max over its vias": ("str(min(got)) if got", "str(max(got)) if got"),
    "M166 USD impact floored": ("int(Fraction((amt * ref_usd - usd * size) * 10_000, amt * ref_usd))",
                                "(amt * ref_usd - usd * size) * 10_000 // (amt * ref_usd)"),
    "M167 USD no final rung takes the lowest measured": ("for i in range(len(rows) - 1, -1, -1):", "for i in range(len(rows)):"),
    "M168 USD rung leg size not checked": ('v["legs"][0]["amountIn"] != str(size) or ', "False or "),
    "M169 USD rung leg token not checked": (' or v["legs"][0]["tokenIn"].lower() != tok:', ":"),
    "M170 USD rung without its WETH via": ("if len(base) == 2:", "if False:"),
    "M171 USD rung revert text not scrubbed": ("for v in vias + [v for _, rv in rungs for v in rv]:", "for v in vias:"),
    # find_token's depth is the usdValue of each rung: usd_value's reference ladder is not read for it
    "M185 find reads the reference ladder": ("block=n, ladder=False)", "block=n, ladder=True)"),
    "M186 vias not read again without a ladder": ("    if found or sizes:", "    if sizes:"),
    "M187 USD ladder off by default": ("*, ladder=True) -> dict:", "*, ladder=False) -> dict:"),
}

# Known survivors: these two also survive on main. Kept here so CI fails only on a NEW survivor.
# Remove an entry once a test kills it (the run reports it below when that happens).
KNOWN_ALIVE = {"M19 prepare not checked"}

# Baseline: the unmutated suite must be green, otherwise every mutant would look "killed".
base = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", str(ROOT / "tests")], cwd=ROOT,
                      capture_output=True, text=True)
if base.returncode != 0:
    print(base.stdout[-2000:] + base.stderr[-2000:])
    sys.exit("baseline suite is red: mutants not meaningful")

src = (ROOT / "bp.py").read_text()
alive = []
for name, (old, new) in MUTANTS.items():
    assert src.count(old) == 1, f"{name}: anchor not found exactly once"
    with tempfile.TemporaryDirectory() as d:
        dst = pathlib.Path(d) / "plugin"
        shutil.copytree(ROOT, dst, ignore=shutil.ignore_patterns(".venv", ".git", "__pycache__"))
        (dst / "bp.py").write_text(src.replace(old, new))
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", str(dst / "tests")], cwd=dst,
                           capture_output=True, text=True)
        red = r.returncode != 0
        print(f"{'KILLED' if red else 'ALIVE '}  {name}")
        if not red:
            alive.append(name)
        elif name in KNOWN_ALIVE:
            print(f"NOTE  {name} is now killed: drop it from KNOWN_ALIVE")
new = [n for n in alive if n not in KNOWN_ALIVE]
if new:
    print("NEW SURVIVORS:", *new, sep="\n  ")
sys.exit(1 if new else 0)
