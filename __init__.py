"""BlazePhoenix for Hermes: swap quotes measured on your own node, verified before anything is signed."""

from __future__ import annotations

import json

try:
    from . import bp
except ImportError:  # imported standalone by a test runner
    import bp

_CHAIN = {"type": "string", "description": "base (default) | eth | optimism | arbitrum | robinhood, or a chain id"}
_TOKEN = "a 0x token address, or one of the symbols WETH, USDC (not on Robinhood) or USDG (Robinhood only). BZPX: coming soon (its address is not published yet; the symbol is refused). Never guess an address for another ticker: ask the user."
_ADDR = {"type": "string", "description": "0x address"}

QUOTE = {
    "name": "blazephoenix_quote",
    "description": (
        "Quote a swap on BlazePhoenix, the on-chain DEX aggregator. The quote is an eth_call to the BlazePhoenix "
        "Quoter on the user's OWN RPC (BLAZEPHOENIX_RPC_<CHAIN>), decoded and cross-checked locally. Returns the net "
        "output after the fee, the on-chain minimum, price impact and the Phoenix Check verdict (ok / caution / "
        "danger / blocked; respect blocked). With recipient it also returns UNSIGNED Router calldata that has already "
        "been verified field by field (router, amount, recipient, minimum, deadline, route) and only when one can be built; its 'verification' field is "
        "that check, so do not re-run it by copying the calldata. Native ETH must be wrapped to WETH first. It never "
        "signs or sends."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "chain": _CHAIN,
            "token_in": {"type": "string", "description": "input token: " + _TOKEN},
            "token_out": {"type": "string", "description": "output token: " + _TOKEN},
            "amount_in": {"type": "string", "description": "input amount in base units (integer string, e.g. 1000000000000000000 for 1 WETH)"},
            "recipient": {**_ADDR, "description": "optional: who receives token_out; adds verified unsigned calldata"},
            "min_out": {"type": "string", "description": "optional: least output accepted, base units; default is the quote minus slippage_bps"},
            "slippage_bps": {"type": "integer", "minimum": 0, "maximum": 5000, "description": "default 50"},
        },
        "required": ["token_in", "token_out", "amount_in"],
        "additionalProperties": False,
    },
}

VERIFY = {
    "name": "blazephoenix_verify_calldata",
    "description": (
        "Check unsigned BlazePhoenix Router calldata that came from somewhere else (another agent, an app, a pasted "
        "transaction) before it is signed; blazephoenix_quote already verifies its own. Pure and offline: decodes the "
        "swapExactIn call and refuses it unless the target is the pinned Router, value is 0, the encoding is canonical "
        "(on Base, the exact ERC-8021 Builder Code suffix is accepted), the amount and recipient equal what the user "
        "asked for, the minimum output is not below it, the deadline is within the next hour, the route connects "
        "token_in to token_out and no leg sends the swap to a Uniswap V4 hook whose address lets it return swap "
        "deltas (the Router refuses those). Whether the Hub has paused a hook that runs in the swap is node state: "
        "the answer lists it under notChecked."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "chain": _CHAIN,
            "to": _ADDR,
            "data": {"type": "string", "description": "0x calldata"},
            "value": {"type": "string", "description": "transaction value in wei, default 0"},
            "token_in": {"type": "string", "description": _TOKEN},
            "token_out": {"type": "string", "description": _TOKEN},
            "amount_in": {"type": "string", "description": "base units"},
            "recipient": _ADDR,
            "min_out": {"type": "string", "description": "least output the user accepts, base units"},
        },
        "required": ["to", "data", "token_in", "token_out", "amount_in", "recipient", "min_out"],
        "additionalProperties": False,
    },
}

USD = {
    "name": "blazephoenix_usd_value",
    "description": (
        "What an amount of a token is worth in the chain's dollar token (USDC; USDG on Robinhood Chain, taken as "
        "1 USD), measured on the user's OWN RPC: the pinned Quoter prices the token directly and through WETH and "
        "the tokens its route touches (at most 8 vias of at most 2 hops), all in Multicall3 eth_calls pinned to one "
        "block hash. The value is the LEAST of the measured vias (net of the fee, including price impact) and the "
        "spread between vias is returned. unitPrice is the MARGINAL price, read at a small reference size of the "
        "token in the same block, not value / amount; impactBps is how far the value falls below the amount at that "
        "price. A via that fails is 'not measured', never 0; if none is measured the "
        "value is 'not measured'. Show it with its label, e.g. 'USD (via USDC)'."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "chain": _CHAIN,
            "token": {"type": "string", "description": "token to value: " + _TOKEN + " ETH is valued as WETH."},
            "amount_in": {"type": "string", "description": "amount in base units (integer string, at most 2^128 - 1)"},
            "block": {"type": "string", "description": "optional: block number to measure at (default latest)"},
        },
        "required": ["token", "amount_in"],
        "additionalProperties": False,
    },
}

FIND = {
    "name": "blazephoenix_find_token",
    "description": (
        "Candidate contract addresses for a token name or symbol, never a pick. With sources='centralized' the chain "
        "and the query (nothing else) go to blazephoenix.xyz, which asks CoinGecko and Dexscreener for proposals; "
        "each proposal (at most 10) is then read on the user's OWN RPC at one block: contract code, symbol, name, "
        "decimals, and depth (the largest USD value measured for 1, 1,000 and 1,000,000 whole tokens). Text from the "
        "node and the search is cleaned of control characters and never carries the RPC URL. Only the deepest "
        "candidate gets a label, and only when it is strictly deepest. sources='onchain' (the default) is not "
        "available in this plugin and answers onchain_discovery_unavailable. Show every address; let the user choose."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "chain": _CHAIN,
            "query": {"type": "string", "description": "token name or symbol, 1 to 100 characters"},
            "sources": {"type": "string", "enum": ["onchain", "centralized"],
                        "description": "where proposals come from (default onchain, not available here)"},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}

CHAINS = {
    "name": "blazephoenix_chains",
    "description": "List the chains BlazePhoenix quotes on, the pinned Router and Quoter addresses, known token symbols, "
                   "and whether an RPC is configured for each (the URL itself is never shown).",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}


THIRD_PARTY = {
    "name": "blazephoenix_third_party_signals",
    "description": (
        "Optional extra checks on a token by independent teams, separate from the quote: they never change a "
        "quote, the Phoenix Check or calldata. StockGuard (Base): a read-only NAV reference for tokenized stocks "
        "that shows the gap, no advice (the StockGuard web API, not our on-chain breaker); premiumBps is "
        "StockGuard's own figure. Proof of Stock (Base, Robinhood Chain): whether the address is on the issuer's "
        "own list, or imitates a listed symbol. Only the chain and the token address leave the machine (StockGuard "
        "gets no user data at all). A provider that fails or is slow gives status 'unavailable' for that signal "
        "only. Show each signal with its label 'Third-party data source' and its note."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "chain": _CHAIN,
            "address": {"type": "string", "description": "token contract address (0x + 40 hex)"},
        },
        "required": ["address"],
        "additionalProperties": False,
    },
}


def _run(fn) -> str:
    try:
        out = {"ok": True, "result": fn()}
    except bp.BPError as e:
        out = {"ok": False, "code": e.code, "error": str(e), **({"details": e.details} if e.details else {})}
    except Exception as e:  # handlers never raise; no URL is ever echoed (bp scrubs network errors)
        out = {"ok": False, "code": "error", "error": type(e).__name__}
    return json.dumps(bp.seal(out))   # last check: no answer carries a configured RPC URL


def quote(args: dict, **kwargs) -> str:
    return _run(lambda: bp.quote(args.get("chain"), args.get("token_in", ""), args.get("token_out", ""),
                                 args.get("amount_in", ""), args.get("recipient"), args.get("min_out"),
                                 args.get("slippage_bps", 50)))


def verify_calldata(args: dict, **kwargs) -> str:
    def go():
        cid = bp.resolve_chain(args.get("chain"))
        return bp.verify_swap(cid, {"to": args.get("to", ""), "data": args.get("data", ""), "value": args.get("value", "0")},
                              token_in=bp.resolve_token(cid, args.get("token_in", "")),
                              token_out=bp.resolve_token(cid, args.get("token_out", "")),
                              amount_in=bp._uint(args.get("amount_in", ""), "amount_in"),
                              recipient=bp._addr(args.get("recipient", ""), "recipient"),
                              min_out=bp._uint(args.get("min_out", ""), "min_out"))
    return _run(go)


def usd_value(args: dict, **kwargs) -> str:
    return _run(lambda: bp.usd_value(args.get("chain"), args.get("token", ""), args.get("amount_in", ""),
                                     args.get("block")))


def find_token(args: dict, **kwargs) -> str:
    return _run(lambda: bp.find_token(args.get("chain"), args.get("query", ""), args.get("sources", "onchain")))


def chains(args: dict, **kwargs) -> str:
    return _run(bp.chains)


def third_party_signals(args: dict, **kwargs) -> str:
    return _run(lambda: bp.third_party_signals(args.get("chain"), args.get("address", "")))


def register(ctx):
    ctx.register_tool(name=QUOTE["name"], toolset="blazephoenix", schema=QUOTE, handler=quote)
    ctx.register_tool(name=VERIFY["name"], toolset="blazephoenix", schema=VERIFY, handler=verify_calldata)
    ctx.register_tool(name=USD["name"], toolset="blazephoenix", schema=USD, handler=usd_value)
    ctx.register_tool(name=FIND["name"], toolset="blazephoenix", schema=FIND, handler=find_token)
    ctx.register_tool(name=CHAINS["name"], toolset="blazephoenix", schema=CHAINS, handler=chains)
    ctx.register_tool(name=THIRD_PARTY["name"], toolset="blazephoenix", schema=THIRD_PARTY,
                      handler=third_party_signals)
