"""Code mutants: each one is applied to a copy of bp.py (MUTANTS) or of the named files (FILE_MUTANTS)
and the suite must go red.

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
    "M20 decode not cross-checked": ('raise BPError("decode_mismatch", "the hosted', 'pass  # BPError("decode_mismatch", "the hosted'),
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
    "M70 key pieces not removed": ("        _cut(st, longs, esc, spans)\n", "        pass\n"),
    "M71 bare hostname not removed": ('p["netloc"], p["host"], p["path"]', 'p["netloc"], "", p["path"]'),
    "M72 decoded path segments not removed": ("segs += [urllib.parse.unquote(s) for s in segs]", "pass"),
    "M73 short credential trusted": ("if any(len(_skel(c)[0]) < _SHORT for c in creds):", "if False:"),
    "M74 quadratic URL pattern": ('_URL = re.compile(r"://[^\\s\'\\"<>]+")', '_URL = re.compile(r"([a-z][a-z0-9+.-]*://)[^\\s\'\\"<>]+", re.I)'),
    "M75 short path segments kept": ("            _alone(st, k, esc, spans)\n", "            pass\n"),
    "M76 non-string message printed": ("clean = _scrub(msg, url) if isinstance(msg, str) else None", "clean = _scrub(str(msg), url)"),
    "M77 percent-encoded form missing": ('lambda a: [urllib.parse.quote(urllib.parse.unquote(a), safe="!\'()*~-._")],', "lambda a: [],"),
    "M78 JSON-escaped form missing": ("lambda a: [j for x in (a, urllib.parse.unquote(a)) for j in _json(x)],", "lambda a: [],"),
    "M79 HTML-escaped form missing": ("lambda a: [_html(x) for x in (a, urllib.parse.unquote(a))],", "lambda a: [],"),
    "M80 base64 user info missing": ('longs[esc] |= _longs(basics + [b.rstrip("=") for b in basics], esc)', "pass"),
    "M81 fragment not removed": ('creds += [p["user"], p["pw"], p["frag"]]', 'creds += [p["user"], p["pw"]]'),
    "M82 raw text compared": ('return c.isspace() or unicodedata.category(c) in ("Cc", "Cf", "Cs") or any(a <= ord(c) <= b for a, b in _IGNORABLE)', "return False"),
    "M255 U+2065 not skipped when text is compared": ("(0x2065, 0x2065), ", ""),
    "M256 early refusal drops the mismatches already found": (
        '"; ".join([why, *bad]), {"mismatches": [why, *bad]} if bad else None)', 'why)'),
    "M257 data that is not hex drops the mismatches already found": (
        'raise early("data is not 0x-prefixed hex bytes") from None', "raise"),
    "M83 via revert text not scrubbed": ('clean = _scrub(v["reason"], url)', 'clean = v["reason"]'),
    "M84 answers not sealed": ("for url in _secrets() if secrets is None else secrets:", "for url in []:"),
    "M85 seal removes lone pieces": ("pieces += [np, *(", 'pieces += [np, *np.split("/"), *('),
    "M86 one chain's RPC sealed": ("for cid in CHAINS) if u]", "for cid in list(CHAINS)[:1]) if u]"),
    "M87 short threshold lowered": ("_SHORT = 4 ", "_SHORT = 3 "),
    "M88 revert text cut before the scrub": ('decode("utf-8", "replace") if t == "string"', 'decode("utf-8", "replace")[:200] if t == "string"'),
    "M89 slash-escaped JSON form missing": (r'forms += [j, j.replace("/", "\\/")]', "forms += [j]"),
    "M90 short segments compared on raw text": ("sk, where, end = _skel(text, esc)\n    hits, i = [], sk.find(k)",
                                                "sk, where, end = text.lower(), list(range(len(text))), list(range(1, len(text) + 1))\n"
                                                "    hits, i = [], sk.find(k)"),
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
    "M100 execution danger line": ("at_hard_line = scaled >= HARD_IMPACT_BPS * net", "at_hard_line = scaled >= 10 * HARD_IMPACT_BPS * net"),
    "M101 execution caution off": ('"caution" if above or below else "ok"', '"ok"'),
    "M102 dry-run revert treated ok": ('out["verdict"] = "danger" if pv["canExecute"] else "blocked"', 'out["verdict"] = "ok"'),
    "M103 gap floor division": ("gap = abs(d) * 10_000 // net * (1 if d >= 0 else -1)", "gap = d * 10_000 // net"),
    "M104 path check always true": ("    return key(a) == key(b)", "    return True"),
    "M105 every error read as revert": ('revert = err.get("code") == 3 or', 'revert = True or'),
    "M106 fee rounded down": ('"net": out - (out * FEE_BPS + 9_999) // 10_000', '"net": out - (out * FEE_BPS) // 10_000'),
    "M107 dry-run sent on any path": ('send = x is not None and (x.get("reverted") or same_path(x["route"], pv["route"]))', 'send = x is not None'),
    "M108 execution gate dropped": ('elif xc["verdict"] in ("danger", "blocked"):', 'elif False:'),
    "M109 quote ignores the dry-run": ('"amountOut": str(pv["netOut"] if exact_net is None else exact_net)', '"amountOut": str(pv["netOut"])'),
    "M110 verdict ignores execution": ('max(impact, xv, key=RANK.get)', 'impact'),
    "M111 tx minimum not raised": ("verify_min = max(exact_net - exact_net * slip // 10_000, 1)", "verify_min = mn"),
    # find_token (tests/test_find.py)
    "M119 find omitted warning always": ("    if omitted:\n        warnings.append", "    if True:\n        warnings.append"),
    "M120 find getCode at latest": ('rpc(url, "eth_getCode", [a, at])', 'rpc(url, "eth_getCode", [a, "latest"])'),
    # M121 re-anchored on purpose (7377.8): the rungs now pass the find's own pin by hash, not its number
    "M121 find rungs at latest": ("str(amt), ladder=False, pinned=(n, at))", "str(amt), ladder=False)"),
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
    "M152 find answer chain not checked": ('if not _same_chain(r.get("chainId"), cid):', "if False:"),
    "M153 find candidate chain not checked": ('if not _same_chain(c.get("chainId"), cid):\n            raise BPError("source_mismatch", "the search proposed a token',
                                              'if False:\n            raise BPError("source_mismatch", "the search proposed a token'),
    "M154 find duplicate accepted": ('if a in seen:\n            raise BPError("source_mismatch", "the search proposed the same',
                                     'if False:\n            raise BPError("source_mismatch", "the search proposed the same'),
    "M155 find search error not scrubbed": ('err = _find_text(r.get("error"), REVERT_TEXT)', 'err = r.get("error")'),
    "M156 find failed source silent": ('[FIND_QUERY_SEEN] + [f"source {s} failed: its proposals are missing" for s in api["failed"]]',
                                       "[FIND_QUERY_SEEN]"),
    "M157 find source error not scrubbed": ('{"error": _find_text(s["error"], REVERT_TEXT)}', '{"error": s["error"]}'),
    "M158 find bad UTF-8 decoded with replacement": ('return bytes.fromhex(b[2:]).decode("utf-8")',
                                                     'return bytes.fromhex(b[2:]).decode("utf-8", "replace")'),
    "M159 chain id compared by value only": ("return type(v) is int and v == cid", "return v == cid"),
    "M160 prepare chain id type not checked": ('got != want or not _same_chain(req.get("chainId"), cid)\n', "got != want\n"),
    "M161 find answer chain id type not checked": ('if not _same_chain(r.get("chainId"), cid):', 'if r.get("chainId") != cid:'),
    "M162 find candidate chain id type not checked": ('if not _same_chain(c.get("chainId"), cid):', 'if c.get("chainId") != cid:'),
    "M163 slippage type not checked": ("if type(slippage_bps) is not int:", "if False:"),
    "M164 redirect followed (default opener)": ("with _OPENER.open(req, timeout=TIMEOUT) as r:", "with urllib.request.urlopen(req, timeout=TIMEOUT) as r:"),
    "M165 redirect handler follows": ("return None   # no new request: the 3xx is raised as it came", "return super().redirect_request(req, fp, code, msg, headers, newurl)"),
    "M166 no total deadline": ("t.join(TIMEOUT)", "t.join()"),
    "M167 timeout not reported as such": ("if t.is_alive():", "if False:"),
    "M168 quote pinned by number": ('_n, block = _snapshot(url, "latest")', 'block = rpc(url, "eth_blockNumber", [])'),
    "M169 quote pinned by the snapshot number": ('_n, block = _snapshot(url, "latest")', 'block = hex(_snapshot(url, "latest")[0])'),
    "M170 header number not checked as hex": ('re.fullmatch(r"0x[0-9a-fA-F]+", num)', 'num.startswith("0x")'),
    "M171 worker reads past the deadline": ("if time.monotonic() > deadline:   # nobody waits any more", "if False:   # nobody waits any more"),
    # USD marginal price: the reference ladder (usd_reference_sizes, _reference, _marginal_at, _measure)
    "M172 USD marginal := usdValue / amountIn": ('size, ref_usd = int(g["amountIn"]), int(g["usdValue"])',
                                                  "size, ref_usd = amt, usd"),
    "M173 USD final rung needs more than STEP": (">= USD_LADDER_STEP), None)", "> USD_LADDER_STEP), None)"),
    "M174 USD reference size not capped at the amount": ("size = min(raw, amt)", "size = raw"),
    "M175 USD reference sizes not checked": ("if [s for s, _ in rungs] != want:", "if False:"),
    "M176 USD a rung that rounds to 0 ends the ladder": ("if raw <= 0:\n            continue", "if raw <= 0:\n            break"),
    "M177 USD decimals outside uint8 accepted": ("not 0 <= dt <= 255", "False"),
    "M178 USD rung value is the max over its vias": ("str(min(got)) if got", "str(max(got)) if got"),
    "M179 USD impact floored": ("int(Fraction((amt * ref_usd - usd * size) * 10_000, amt * ref_usd))",
                                "(amt * ref_usd - usd * size) * 10_000 // (amt * ref_usd)"),
    "M180 USD no final rung takes the lowest measured": ("for i in range(len(rows) - 1, -1, -1):", "for i in range(len(rows)):"),
    "M181 USD rung leg size not checked": ('v["legs"][0]["amountIn"] != str(size) or ', "False or "),
    "M182 USD rung leg token not checked": (' or v["legs"][0]["tokenIn"].lower() != tok:', ":"),
    "M183 USD rung without its WETH via": ("if len(base) == 2:", "if False:"),
    "M184 USD rung revert text not scrubbed": ("for v in vias + [v for _, rv in rungs for v in rv]:", "for v in vias:"),
    # find_token's depth is the usdValue of each rung: usd_value's reference ladder is not read for it
    # M185 and M187 re-anchored on purpose (7377.8): the rung call and usd_value's signature gained the pin by hash
    "M185 find reads the reference ladder": ("str(amt), ladder=False, pinned=", "str(amt), ladder=True, pinned="),
    "M186 vias not read again without a ladder": ("    if found or sizes:", "    if sizes:"),
    "M187 USD ladder off by default": ("*, ladder=True, pinned=None) -> dict:", "*, ladder=False, pinned=None) -> dict:"),
    # the impact is read against the unrounded marginal value (what the docs say), not against the rounded marginalUsdValue
    "M188 USD impact against the rounded marginal value": ("int(Fraction((amt * ref_usd - usd * size) * 10_000, amt * ref_usd))",
                                                          "int(Fraction((mv - usd) * 10_000, mv))"),
    "M189 route change between the two reads accepted": ('raise BPError("decode_mismatch", "your node', 'pass  # BPError("decode_mismatch", "your node'),
    # the dry-run minimum goes out as userMinOut only below the preview-based one; an explicit min_out is kept
    "M190 dry-run minimum re-sent when higher": ("if verify_min < mn:", "if verify_min != mn:"),
    "M191 dry-run minimum never sent": ("if verify_min < mn:", "if False:"),
    "M192 explicit min_out replaced by the preview-based one": ('if rcp and mn is None and pv["canExecute"]:', 'if rcp and pv["canExecute"]:'),
    "M193 plain http to a remote node accepted": ('    return scheme == "http" and host in _LOCAL_HOSTS\n', '    return scheme == "http"\n'),
    "M194 local http node refused": ('_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")', '_LOCAL_HOSTS = ()'),
    "M195 unparsable RPC URL escapes as a raw error": ("    except ValueError:\n        return False\n    scheme", "    except KeyError:\n        return False\n    scheme"),
    "M196 https without a host accepted": ("        return bool(host)\n", "        return True\n"),
    "M200 zero recipient accepted": ("    if int(to, 16) == 0:\n", "    if False:\n"),
    "M201 hosted tx fields passed on unverified": ('out["unsignedTx"] = {"to": dec["tx"]["to"],', 'out["unsignedTx"] = {**dec["tx"], "to": dec["tx"]["to"],'),
    "M202 hosted approval fields passed on unverified": (
        'out["approval"] = {k: ap[k] for k in ("token", "spender", "amount")} if ap is not None else None',
        'out["approval"] = ap'),
    "M220 execution hard line exclusive": ("at_hard_line = scaled >= HARD_IMPACT_BPS * net", "at_hard_line = scaled > HARD_IMPACT_BPS * net"),
    "M221 execution tolerance on the truncated gap": ("above, below = scaled > tol * net, scaled < -tol * net",
                                                       "above, below = gap > tol, gap < -tol"),
    "M222 execution hard line on the truncated gap": ("at_hard_line = scaled >= HARD_IMPACT_BPS * net", "at_hard_line = gap > HARD_IMPACT_BPS"),
    "M210 base64 user info only padded": ('_longs(basics + [b.rstrip("=") for b in basics], esc)', "_longs(basics, esc)"),
    "M211 base64url user info missing": ('basics = b64s + [b.replace("+", "-").replace("/", "_") for b in b64s]', 'basics = b64s'),
    "M212 base64 user info outside _FORMS": ('longs[esc] |= _longs(basics + [b.rstrip("=") for b in basics], esc)',
                                             'longs[esc] |= {_skel(b, esc)[0] for b in basics + [b.rstrip("=") for b in basics]}'),
    # an escaped ASCII letter or digit (%HH, \uHHHH, &#D;, &#xH;) is read as itself when text is compared (_esc)
    "M259 escaped letters compared as written": ('        if esc and c in "%\\\\&":\n', "        if False:\n"),
    "M260 percent-escaped letters compared as written": ('    if s.startswith("%", i):\n', "    if False:\n"),
    "M261 unicode-escaped letters compared as written": ('    elif s.startswith("\\\\u", i):\n', "    elif False:\n"),
    "M262 numeric html entities compared as written": ('    elif s.startswith("&#", i):\n', "    elif False:\n"),
    "M263 upper-case hex digits not read": ('_HEX, _DEC = frozenset("0123456789abcdefABCDEF")', '_HEX, _DEC = frozenset("0123456789abcdef")'),
    "M264 hex html entity read as decimal": ('hexa = s[i + 2:i + 3] in ("x", "X")', "hexa = False"),
    "M265 match ends where its last escape starts": ("hits.append((where[i], end[i + len(f) - 1]))",
                                                     "hits.append((where[i], where[i + len(f) - 1] + 1))"),
    # what the literal skeleton (gap and case only) finds is cut too, and escapes are read through _gap characters (_hide, _esc)
    "M267 literal path dropped": ("    for esc, (longs, shorts) in keys.items():\n", "    for esc, (longs, shorts) in [kv for kv in keys.items() if kv[0]]:\n"),
    "M268 escape not read through invisible characters": ("        elif not _gap(s[k]):\n            break\n", "        else:\n            break\n"),
    "M269 spans of the two paths not joined": ("        if x < b:\n", "        if False:\n"),
    "M270 spans that only touch joined": ("        if x < b:\n", "        if x <= b:\n"),
    # the Router's V4 hook gate (RouterE(9)), copied from bp-dex and pinned by tests/fixtures/router-hook-gate.json
    "M240 V4 hook that returns deltas accepted": ("        if int(hook, 16) & HOOK_DELTA_FLAGS:\n", "        if False:\n"),
    "M241 hook gate on every kind": ("if int(leg[1], 16) != 0 and runs_v4(leg[2])]", "if int(leg[1], 16) != 0]"),
    "M242 dispatch without the reserves branch": ("    return (not _kind_has(kind, A_RESERVES) and not (", "    return (not ("),
    "M243 hook gate on kind 4 only": ("and runs_v4(leg[2])]", "and leg[2] == 4]"),
    "M244 delta flags without 1<<2": ("HOOK_DELTA_FLAGS = (1 << 3) | (1 << 2)", "HOOK_DELTA_FLAGS = (1 << 3)"),
    "M245 Hub-gated hook never listed as not checked": ("for i, j, hook in hooked if int(hook, 16) & HOOK_SWAP_FLAGS]",
                                                        "for i, j, hook in hooked if False]"),
    "M246 every V4 hook listed as not checked": ("for i, j, hook in hooked if int(hook, 16) & HOOK_SWAP_FLAGS]",
                                                 "for i, j, hook in hooked]"),
    "M247 kind table nibble (kind 8) lost": ("THETA_ATTR = 0x040A9400A9", "THETA_ATTR = 0x000A9400A9"),
    "M248 dispatch without the external branch": ("(_kind_has(kind, A_CONC_POOL) or kind == KIND_EXTERNAL)", "_kind_has(kind, A_CONC_POOL)"),
    "M249 dispatch without the pool-concentrated branch": ("(_kind_has(kind, A_CONC_POOL) or kind == KIND_EXTERNAL)", "(kind == KIND_EXTERNAL)"),
    # the gate reads every leg of every hop, as the Router does per leg in _execScaled
    "M253 hook gate reads only the last leg": ("for j, leg in enumerate(hop[4])", "for j, leg in list(enumerate(hop[4]))[-1:]"),
    "M254 hook gate reads only the last hop": ("for i, hop in enumerate(route[0])", "for i, hop in list(enumerate(route[0]))[-1:]"),
    # a previewPlan route that spends more than the leg amount is not measured (Blaze-Phoenix-API worker/codec.ts overspends)
    "M230 USD leg overspend not checked": ("if h0[2] > amt or sum(leg[7] for leg in h0[4]) > amt:", "if False:"),
    "M231 USD leg overspend on the first hop only": ("h0[2] > amt or sum(leg[7] for leg in h0[4]) > amt:", "h0[2] > amt:"),
    "M232 USD leg overspend on the legs' sum only": ("if h0[2] > amt or sum(", "if sum("),
    "M233 USD first hop spending exactly the leg amount refused": ("h0[2] > amt or", "h0[2] >= amt or"),
    "M234 USD legs summing to exactly the leg amount refused": ("for leg in h0[4]) > amt:", "for leg in h0[4]) >= amt:"),
    "M235 USD every via leg checked against the first leg's amount": ("pvs.append(_preview(results[k], a, b, amt))",
                                                                       "pvs.append(_preview(results[k], a, b, legs[0][2]))"),
    "M236 USD overspend read on the last hop": ('h0 = pv["route"][0][0]', 'h0 = pv["route"][0][-1]'),
    # find_token's depth rungs read the block of its metadata and code by hash (EIP-1898), never by number (7377.8)
    "M250 find rungs pinned by number": ("str(amt), ladder=False, pinned=(n, at))", "str(amt), block=n, ladder=False)"),
    "M251 find lost pin read as no via measured": ('if pinned is not None:\n                raise BPError("rpc_error", PIN_LOST)',
                                                   'if False:\n                raise BPError("rpc_error", PIN_LOST)'),
    "M252 find lost pin retried on a new snapshot by number": (
        'if pinned is not None:\n                raise BPError("rpc_error", PIN_LOST) from None',
        'if pinned is not None:\n                pinned, tag = None, hex(n)\n                continue'),
    # Basic credentials in every byte sequence a client sends, and the Authorization value whatever it holds
    # (_basic, _cred_bytes; the MCP server's SCR-8, SCR-33, SCR-48..58): red in the shared scrub vectors
    "M275 basic: no credential bytes": ('raws = _cred_bytes([p["user"], p["pw"]]) if p["at"] else []', 'raws = []'),
    "M276 basic: base64url maps '+' only": ('b.replace("+", "-").replace("/", "_") for b in b64s]', 'b.replace("+", "-") for b in b64s]'),
    "M277 basic: no latin-1 form": ('        return s.encode("latin-1")\n', '        return None\n'),
    "M278 basic: run check ignores the known user": ('or any(b.startswith(u + b":") for u in users))', 'or False)'),
    "M279 basic: run check ignores the known credential": ('(b in creds or any(', '(False or any('),
    "M280 basic: authorization value kept": ('    spans = [m.span(4) for m in _AUTH.finditer(text)]\n', '    spans = []\n'),
    "M281 basic: authorization name case-sensitive": ('|{_C})", re.A | re.I)', '|{_C})", re.A)'),
    "M282 basic: basic word case-sensitive": ('([A-Za-z0-9+/_-]+=*)", re.A | re.I)', '([A-Za-z0-9+/_-]+=*)", re.A)'),
    "M283 basic: any token after basic": ('if b":" in (_unbase64(m.group(3)) or b"")', 'if _unbase64(m.group(3)) is not None'),
    "M284 basic: digest auth-params read as one token": ('rf"({_P}(?:[ \\t]*,[ \\t]*{_P})*(?:{_C})?|{_C})"', 'rf"({_C})"'),
    "M285 basic: user info as written not encoded": ('list(parts)] + ([[q[0]', '] + ([[q[0]'),
    "M286 basic: user info percent-encoded not encoded": (' + ([[q[0] for q in enc]] if all(len(q) == 1 for q in enc) else [])', ''),
    "M287 basic: an auth-param list needs two": ('{_P})*(?:{_C})?|{_C})"', '{_P})+(?:{_C})?|{_C})"'),
    "M288 basic: no spaces around '='": (']+(?:[ \\t]+=[ \\t]*|=(?:[ \\t]+(?=\\\\?"))?)(?:', ']+=(?:'),
    "M289 basic: JSON-escaped quoted value not read": ('|\\\\"(?:[^"\\\\\\r\\n]|\\\\[^"\\r\\n])*\\\\"|', '|'),
    "M290 basic: quoted pair not read": ('(?:"(?:[^"\\\\\\r\\n]|\\\\[^\\r\\n])*"|', '(?:"(?:[^"\\\\\\r\\n])*"|'),
    "M291 basic: nothing after the auth-param list": ('{_P})*(?:{_C})?|{_C})"', '{_P})*|{_C})"'),
    "M292 basic: scheme followed by '='": ('(?=[^ \\t\\r\\n=]))?', '(?=[^ \\t\\r\\n]))?'),
    "M293 basic: token after basic up to the next gap": ('(basic[ \\t]+)([A-Za-z0-9+/_-]+=*)"', '(basic[ \\t]+)([^ \\t\\r\\n]+)"'),
    "M294 basic: spans found after the cut": ('        _basic_spans(text, basic_creds, basic_users)), basic_creds, basic_users)', '        []), basic_creds, basic_users)'),
    "M296 basic: the header pass once, not again on the joined text": ('    return _basic(_hide(text, {esc:', '    return (lambda t, c, u: t)(_hide(text, {esc:'),
    "M295 basic: any space after '='": (']+(?:[ \\t]+=[ \\t]*|=(?:[ \\t]+(?=\\\\?"))?)(?:', ']+[ \\t]*=[ \\t]*(?:'),
}

# The optional third-party signals (thirdparty.py and the bp.py tool around it): each is red in
# tests/test_thirdparty.py (its header names the test). Each entry: [(file, old, new), ...].
_TP_GUARD = '    except Exception:  # a provider failure stays inside the signal: status "unavailable"\n'
_TP_ROUND = "    a = abs(x)\n    n = math.floor(a)\n    if a - n >= 0.5:\n        n += 1\n    return -n if x < 0 else n\n"
_TP_ROWS = ('    if board is None or not isinstance(board.get("rows"), list):'
            '   # no rows list: no answer about any token\n        return out\n')
_TP_BOARD_FIELDS = ('    out["providerDisclaimer"] = _str(board.get("disclaimer"))\n'
                    '    out["checkedAt"] = _iso_ms(board.get("generatedAt"))\n')

FILE_MUTANTS = {
    "TP1 signal merged into the quote object": [("bp.py",
        "        \"measuredOn\": f\"your RPC (BLAZEPHOENIX_RPC_{CHAINS[cid]['key']}), Quoter {CHAINS[cid]['quoter']}\",\n",
        "        \"measuredOn\": f\"your RPC (BLAZEPHOENIX_RPC_{CHAINS[cid]['key']}), Quoter {CHAINS[cid]['quoter']}\",\n"
        "        \"thirdParty\": third_party_signals(chain, token_out),\n")],
    "TP2 provider failure propagated": [("thirdparty.py", _TP_GUARD, "    except ZeroDivisionError:\n")],
    "TP3 NAV row looked up by the impostor's symbol": [("bp.py",
        "    nav = tp.stockguard_nav(cid, address, fetch=fetch)\n",
        "    nav = tp.stockguard_nav(cid, address, fetch=fetch)\n"
        "    if nav[\"status\"] == \"no_nav\" and issuer.get(\"imitatesSymbol\"):\n"
        "        board = tp._fetch_json(fetch or tp.http_get, tp.STOCKGUARD_BOARD, tp.DEFAULT_TIMEOUT_MS) or {}\n"
        "        for row in board.get(\"rows\") or []:\n"
        "            if row.get(\"symbol\") == issuer[\"imitatesSymbol\"]:\n"
        "                nav = tp.stockguard_nav(cid, row[\"address\"], fetch=fetch)\n")],
    "TP4 unavailable cached per URL": [
        ("thirdparty.py", "    try:\n        status, body = _within(fetch, url, timeout_ms)\n",
         "    if url in globals().setdefault(\"_MEMO\", {}):\n        return _MEMO[url]\n"
         "    try:\n        status, body = _within(fetch, url, timeout_ms)\n"),
        ("thirdparty.py", "        if status != 200:\n            return None\n",
         "        if status != 200:\n            _MEMO[url] = None\n            return None\n")],
    "TP5 provider grade exposed": [("thirdparty.py", "        thinLiquidity=FLAG_THIN_LIQUIDITY in flags,\n",
        "        thinLiquidity=FLAG_THIN_LIQUIDITY in flags,\n        grade=row.get(\"grade\"),\n")],
    "TP6 nav gap rounded half-to-even": [("thirdparty.py", _TP_ROUND, "    return int(round(x))\n")],
    "TP7 nav gap rounded half-up": [("thirdparty.py", _TP_ROUND, "    return int(math.floor(x + 0.5))\n")],
    "TP8 redirect followed": [("thirdparty.py",
        "    def redirect_request(self, req, fp, code, msg, headers, newurl):\n        return None\n",
        "    def redirect_request(self, req, fp, code, msg, headers, newurl):\n"
        "        return super().redirect_request(req, fp, code, msg, headers, newurl)\n")],
    "TP9 non-boolean listed taken as truthy": [("thirdparty.py",
        "    if not isinstance(listed, bool):\n        return out\n",
        "    if listed is None:\n        return out\n")],
    "TP10 User-Agent header dropped": [("thirdparty.py",
        '                box["value"] = fetch(url, {"User-Agent": USER_AGENT}, timeout_s)\n',
        '                box["value"] = fetch(url, {}, timeout_s)\n')],
    "TP11 http_get drops the caller's headers": [("thirdparty.py",
        '    req = urllib.request.Request(url, headers=dict(headers), method="GET")\n',
        '    req = urllib.request.Request(url, headers={}, method="GET")\n')],
    "TP12 User-Agent version drift": [("thirdparty.py",
        'USER_AGENT = "BlazePhoenix/1.1.0 (hermes)"', 'USER_AGENT = "BlazePhoenix/1.0.0 (hermes)"')],
    "TP13 identity checked only for a listed answer": [("thirdparty.py",
        'if body.get("chain") != chain or not isinstance(answered, str) or answered.lower() != address.lower():',
        'if listed and (body.get("chain") != chain or not isinstance(answered, str) or answered.lower() != address.lower()):')],
    "TP14 identity check skips the chain": [("thirdparty.py",
        '    if body.get("chain") != chain or not', '    if not')],
    "TP15 fixture byte changed": [("tests/fixtures/thirdparty-golden.json",
        '"generated": "2026-11-30"', '"generated": "2026-11-31"')],
    # the redaction vectors are the MCP server's bytes, pinned by the same sha256 in both repositories
    "M258 scrub fixture byte changed": [("tests/fixtures/scrub-vectors.json",
        '"_doc": "Shared redaction vectors:', '"_doc": "Shared redaction vectors;')],
    # the bp-dex parity check reads the network: on a schedule or by hand, never on a pull request
    "M271 dex-parity back on pull requests": [(".github/workflows/dex-parity.yml",
        "  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request:\n")],
    "M272 dex-parity schedule dropped": [(".github/workflows/dex-parity.yml",
        '  schedule:\n    - cron: "23 5 * * *"\n', "")],
    "M273 offline job also runs the parity check": [(".github/workflows/ci.yml",
        "tests/test_offline.py tests/test_find.py tests/test_thirdparty.py",
        "tests/test_offline.py tests/test_find.py tests/test_thirdparty.py tests/test_dex_parity.py")],
    "M274 offline jobs dropped from pull requests": [(".github/workflows/ci.yml", "  pull_request:\n", "")],
    "TP16 nav gap as (p / nav - 1) * 1e4": [("thirdparty.py",
        "        x = (p - nav) * 1e4 / nav\n", "        x = (p / nav - 1) * 1e4\n")],
    "TP17 nav gap adds 0.5 before the boundary test": [("thirdparty.py", _TP_ROUND,
        "    return int(math.copysign(math.floor(abs(x) + 0.5), x))\n")],
    "TP18 body shorter than its Content-Length accepted": [("thirdparty.py",
        "    if expected is not None and len(body) < expected:\n", "    if False:\n")],
    "TP19 body without a Content-Length rejected": [("thirdparty.py",
        "    if expected is not None and len(body) < expected:\n", "    if expected is None or len(body) < expected:\n")],
    "TP20 transfer deadline dropped": [("thirdparty.py",
        "                if time.monotonic() > deadline:", "                if False:")],
    "TP21 in-flight cap dropped": [("thirdparty.py",
        "    if not slots.acquire(blocking=False):\n", "    if not (slots.acquire(blocking=False) or True):\n")],
    "TP22 slot freed when the caller stops waiting": [
        ("thirdparty.py", "        finally:\n            slots.release()   # the worker exits: its slot is free again\n",
         "        finally:\n            pass\n"),
        ("thirdparty.py", "    t.join(timeout_s)\n", "    t.join(timeout_s)\n    slots.release()\n")],
    "TP23 slot never freed": [("thirdparty.py",
        "        finally:\n            slots.release()   # the worker exits: its slot is free again\n",
        "        finally:\n            pass\n")],
    "TP24 one slot pool for both providers": [("thirdparty.py",
        "    slots = _SLOTS.get(urllib.parse.urlsplit(url).hostname, _OTHER_SLOTS)\n", "    slots = _OTHER_SLOTS\n")],
    "TP25 listed symbol taken without a type check": [("thirdparty.py",
        '        symbol=_str(body.get("symbol")),\n', '        symbol=body.get("symbol"),\n')],
    "TP26 impostor kinds iterated without a list check": [("thirdparty.py",
        "        strong = isinstance(kinds, list) and any(", "        strong = any(")],
    "TP27 provider text shown raw": [("thirdparty.py",
        '    return "".join(c for c in v if unicodedata.category(c) not in _bp.FIND_STRIP)\n', "    return v\n")],
    "TP28 format (bidi) characters kept in provider text": [("thirdparty.py",
        "not in _bp.FIND_STRIP)", 'not in ("Cc", "Cs", "Zl", "Zp"))')],
    "TP29 impostor verdict gated on the cleaned symbol": [("thirdparty.py",
        "        if strong and isinstance(claimed, str) and claimed:\n", "        if strong and sym:\n")],
    "TP33 empty imitated symbol in the headline": [("thirdparty.py",
        'headline=f"Imitates {sym}" if sym else', 'headline=f"Imitates {sym}" if True else')],
    "TP34 every impostor headline without its symbol": [("thirdparty.py",
        'headline=f"Imitates {sym}" if sym else', 'headline=f"Imitates {sym}" if False else')],
    "TP30 malformed board read as a board with no rows": [("thirdparty.py", _TP_ROWS,
        "    if board is None:\n        return out\n"
        "    if not isinstance(board.get(\"rows\"), list):\n        board = dict(board, rows=[])\n")],
    "TP31 board fields shown before the rows check": [("thirdparty.py", _TP_ROWS + _TP_BOARD_FIELDS,
        "    if board is None:\n        return out\n" + _TP_BOARD_FIELDS
        + "    if not isinstance(board.get(\"rows\"), list):\n        return out\n")],
    "TP32 empty rows list taken as malformed": [("thirdparty.py",
        'if board is None or not isinstance(board.get("rows"), list):', 'if board is None or not board.get("rows"):')],
}

# Known survivors: none today, every mutant above is killed. A name listed here would not fail CI.
# Remove an entry once a test kills it (the run reports it below when that happens).
KNOWN_ALIVE = set()

# Baseline: the unmutated suite must be green, otherwise every mutant would look "killed".
base = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", str(ROOT / "tests")], cwd=ROOT,
                      capture_output=True, text=True)
if base.returncode != 0:
    print(base.stdout[-2000:] + base.stderr[-2000:])
    sys.exit("baseline suite is red: mutants not meaningful")

ALL = {name: [("bp.py", old, new)] for name, (old, new) in MUTANTS.items()} | FILE_MUTANTS
alive = []
for name, edits in ALL.items():
    srcs = {}
    for f, old, new in edits:
        srcs.setdefault(f, (ROOT / f).read_text())
        assert srcs[f].count(old) == 1, f"{name}: anchor not found exactly once in {f}"
        srcs[f] = srcs[f].replace(old, new)
    with tempfile.TemporaryDirectory() as d:
        dst = pathlib.Path(d) / "plugin"
        shutil.copytree(ROOT, dst, ignore=shutil.ignore_patterns(".venv", ".git", "__pycache__"))
        for f, text in srcs.items():
            (dst / f).write_text(text)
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
