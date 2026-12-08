# BlazePhoenix for Hermes Agent

Swap quotes from [BlazePhoenix](https://blazephoenix.xyz), the fully on-chain DEX aggregator, measured on **your own node** and verified locally before anything is signed.

- The quote is an `eth_call` to the BlazePhoenix Quoter, run on the RPC URL you configure. BlazePhoenix never sees your node and runs no RPC for you.
- The plugin decodes the raw result itself and refuses a hosted decode whose net output, gross output or tokens differ from what your node returned.
- Unsigned Router calldata is checked field by field (router address, canonical encoding (on Base, the exact ERC-8021 Base Builder Code suffix is accepted), amount, recipient, minimum output, deadline, approval, the route your node previewed, and no Uniswap V4 hook that can return swap deltas, which the Router refuses) before it is shown as ready to sign. What calldata cannot show is listed under `notChecked`: a V4 hook that runs in the swap is also refused while the Hub has it paused, and that is state on your node.
- It never signs, never sends a transaction and never handles a private key. Standard library only, no Python dependencies.

## Tools

| Tool | What it does | Network |
|---|---|---|
| `blazephoenix_quote` | Net output after the fee, on-chain minimum, price impact, Phoenix Check verdict (`ok` / `caution` / `danger` / `blocked`). With `recipient`, also verified unsigned calldata and the exact ERC-20 approval, only when your node measures the route as executable (`canExecute`). When the plugin withholds a hosted transaction for that reason, it returns `txError` `not_executable`; otherwise any `txError` is the hosted one. | your RPC + blazephoenix.xyz |
| `blazephoenix_verify_calldata` | Checks `swapExactIn` calldata from any source: pinned Router, canonical encoding (on Base, the exact ERC-8021 Base Builder Code suffix is accepted), `value` 0, and amount and recipient equal to what the user asked for, minimum output not below it, deadline within the next hour, route connecting the two tokens. It checks the calldata against your request; limits the Router enforces on-chain (amount cap, hop continuity, a minimum above the quote) are left to the Router, which reverts. Pure and offline. | none |
| `blazephoenix_usd_value` | What an amount of a token is worth in the chain's dollar token (USDC; USDG on Robinhood Chain), which is taken as exactly 1 USD. The pinned Quoter (`previewPlan`) prices the token directly and through WETH and through the tokens its direct route touches (at most 8 vias, each at most 2 token hops), all inside Multicall3 `aggregate3` eth_calls pinned to one block hash (the first reads the direct and via-WETH quotes; a second at the same hash reads every via again, the tokens the route adds and the reference ladder below; a lost hash restarts once, then `not measured`, as does a node that rejects `blockHash`; a node that ignores it and answers at another block gives `rpc_error`). The value is the least of the measured vias: the net output actually received for the amount after the 0.28% fee, including price impact; a leg X -> dollar is priced at the amount of X the route moves (`scaledFrom`) and scaled linearly, so its impact is the impact at that amount. A via that fails, routes nothing or returns 0 is `not measured`, never 0; with no measured via the value is `not measured`. `unitPrice` (= `marginalUnitPrice`) is the price per whole token at a small reference size, not `usdValue / amountIn`: a ladder of 1/10,000 of one token times 1,000^r (r = 0..3, capped at the amount), read on the direct and the via-WETH legs in the same block; the first rung worth at least 1,000 dollar base units is used, else the highest that measured. `marginalUsdValue` is the amount at that price, rounded down; `impactBps` = (1 - usdValue / m) × 10,000, where m is that same value unrounded (m = amountIn × the chosen rung's usdValue / the rung's amountIn), signed and truncated toward zero; both values are after the same fee. Without a reference reading these fields are `not measured` / `null`, never 0. Returns the label (e.g. `USD (via USDC)`), block, every via with its legs, the marginal price and its `reference` rungs, and the spread between vias (`bps`), with no threshold or verdict. | your RPC only |
| `blazephoenix_find_token` | Candidate contract addresses for a token name or symbol, never a pick. With `sources: centralized`, a search proposes up to 10 addresses; each is then read on your node at one block pinned by hash: contract code, `symbol`, `name`, `decimals`, and depth (the largest `blazephoenix_usd_value` measured for 1, 1,000 and 1,000,000 whole tokens). Absent is not zero: a read that fails is `not measured`. Only the deepest candidate gets a label, and only when it is strictly deepest; candidates past 10 are listed in `omittedAddresses`, never dropped. `sources: onchain` (the default) is not available in this plugin and answers `onchain_discovery_unavailable`. | `blazephoenix.xyz` (chain and query only), then your RPC |
| `blazephoenix_chains` | Chains, pinned Router and Quoter addresses, token symbols, and whether an RPC is set (the URL is never shown). | none |
| `blazephoenix_third_party_signals` | Optional extra checks on a token by independent teams, each shown with the label "Third-party data source" and its note. StockGuard (Base): a read-only NAV reference for tokenized stocks that shows the gap, no advice (the StockGuard web API, not our on-chain breaker); `premiumBps` is StockGuard's own figure. Proof of Stock (Base, Robinhood Chain): whether the address is on the issuer's own list, or imitates a listed symbol. Separate from the quote: it never changes a quote, the Phoenix Check or calldata. A provider that fails, sends a short body, answers after 4 s, or still has two earlier requests open gives `unavailable` for that signal only. | stockguard.dev + proofofstock.com |

Chains: Base, Ethereum, Optimism, Arbitrum, Robinhood Chain (protocol 1.0.0). Amounts are in base units. Native ETH: wrap to WETH first (the 1.0.0 Router trades ERC-20 tokens).

## Setup

```bash
hermes plugins install blazephoenix
# prompted for BLAZEPHOENIX_RPC_BASE: your own Base node URL (any provider)
```

Optional, one per chain: `BLAZEPHOENIX_RPC_ETHEREUM`, `BLAZEPHOENIX_RPC_OPTIMISM`, `BLAZEPHOENIX_RPC_ARBITRUM`, `BLAZEPHOENIX_RPC_ROBINHOOD`. A chain without an RPC answers `rpc_required`; nothing falls back to a shared node. The URL is read through Hermes's secret scope and never appears in tool output or errors. Use an `https://` URL; `http://` is meant for a node on your own machine (localhost).

Then ask, for example: *"Quote 0.1 WETH to USDC on Base for 0x… and verify the calldata before I sign."*

## How a quote is made

1. The plugin asks your node for `eth_chainId` and refuses a node that serves another chain.
2. `GET https://blazephoenix.xyz/api/quote/prepare` returns the request (deadline, slippage) and the `eth_call` it expects. The plugin re-encodes that call itself and refuses any difference in target, bytes, request fields or Router address. The Router and Quoter addresses are pinned in `bp.py`; a new deployment reaches you only through a reviewed release of this plugin.
3. Your node runs `previewPlanWithMinOut` on the pinned Quoter, and its dry-run of the same request (`previewPlanExact`), both in the same block.
4. `POST https://blazephoenix.xyz/api/quote/decode` (pure, no RPC) returns the quote, the Phoenix Check and the unsigned calldata. The dry-run goes with it when it priced the same pools as the preview (or found no fill).
5. The plugin decodes your node's results locally and refuses a hosted decode whose net output, gross output or tokens differ from them. It recomputes the Phoenix Check itself: the verdict returned is the local one, and `phoenixCheck.agree` reports whether the hosted verdict matches. `phoenixCheck.execution` compares the preview with the dry-run: no fill in the dry-run while the preview executes, or a preview above it by 2000 bps or more, is `danger` and no transaction is returned (`execution_mismatch`); a gap beyond your slippage is `caution`. Both lines compare the exact, unrounded gap (as `@blazephoenix/sdk` `executionCheck`); only the reported `gapBps` is truncated toward zero. If the dry-run cannot be read, `phoenixCheck.execution` is `not established`: the quote can still include a transaction, with the preview-based minimum, so a returned transaction does not mean the comparison passed. On the same pools, `amountOut` comes from the dry-run net output. The calldata's minimum is checked against a lower bound: without an explicit `min_out`, the dry-run net less your slippage; with one, your value (the hosted decode signs the larger of it and that dry-run floor). Calldata below the bound is refused, a higher minimum is accepted, and the minimum actually encoded is `verification.userMinOut`. The calldata is verified against the request and your node's route.

The Router also enforces the minimum output on-chain: a worse fill reverts.

## What the plugin does on your machine

- Network: HTTPS to `blazephoenix.xyz` (prepare and decode: token addresses, amount, recipient, minimum; never your RPC URL) and JSON-RPC `eth_chainId` / `eth_call` to the RPC URL you set (`blazephoenix_usd_value` calls the Quoter through Multicall3 `0xcA11bde05977b3631167028862bE2a173976CA11` on your node and nothing else). `blazephoenix_find_token` with `sources: centralized` sends the chain and the query, and nothing else, to `GET https://blazephoenix.xyz/api/token/find`, which asks CoinGecko and Dexscreener for proposals; every fact about each proposal is then read on your node. Only when you call `blazephoenix_third_party_signals`: one GET of StockGuard's public board (`https://stockguard.dev/api/board?client=blazephoenix`, no wallet and no token) and one GET to `https://proofofstock.com/verify` with the chain name and the token address only (never a wallet, amount, side, RPC URL or key; one header, `User-Agent: BlazePhoenix/1.1.0 (hermes)`; redirects not followed). Both are direct connections, so each provider sees the public IP address the request comes from, as any website does. Nothing else.
- Node text and every answer are checked against the RPC URL you configured, piece by piece and in every written form of a piece (percent-encoded, JSON- or HTML-escaped, base64 of the user info, broken by white space or invisible characters); a piece too short to remove safely drops the node text.
- No shell commands, no background processes, no files read or written, no telemetry, no stored credentials beyond the RPC URL you give Hermes.

## Tests

```bash
python -m pytest            # 736 offline tests: ABI codec vs eth-abi, selectors, verification, Phoenix Check, USD value, token search
BLAZEPHOENIX_RPC_BASE=<your Base node> python -m pytest   # + 12 live tests on Base, including a lying-server suite
python tests/mutants.py     # 198 code mutants, each must turn the suite red
```

Offline tests need the test-only pins in `tests/requirements.txt` (`pytest`, plus `eth-abi` and `pycryptodome` for the differential codec and selector tests, which skip when they are missing). The Hermes host module `agent.secret_scope` is stubbed in `tests/conftest.py` when no host is installed.

## Links

- Site: https://blazephoenix.xyz
- SDK (MIT): https://github.com/blazephoenixxyz-crypto/SDK
- MCP server (MIT): https://github.com/blazephoenixxyz-crypto/blazephoenix-mcp
- Author: Mitra ([x.com/sigmacrit](https://x.com/sigmacrit)) · contact@blazephoenix.xyz

MIT License.
