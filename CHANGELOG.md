# Changelog

## Unreleased

- RPC URLs: plain `http://` is accepted only for a node on this machine (`localhost`, `127.0.0.1`, `[::1]`); any other host needs `https://`, otherwise the chain answers `rpc_required`. Same rule as `@blazephoenix/sdk` `isAllowedRpcUrl`.
- `verify_calldata` and `quote`: calldata paying the zero address is refused (`calldata_mismatch`), whatever recipient was asked for.
- `quote`: `unsignedTx` carries only the verified fields (`to`, `data`, `value`) plus `chainId`, and `approval` only `token`, `spender` and `amount`. Gas, fee, nonce or sender fields from the hosted decode are no longer passed on; your wallet sets gas and fees.
- Phoenix Check, execution: a preview exactly 2000 bps above the dry-run is now `danger` (no transaction, `execution_mismatch`), and both the hard line and the slippage line compare the unrounded gap, as `@blazephoenix/sdk` `executionCheck`. Before, the gap was truncated first, so 2000 bps gave `caution` and 50.5 bps against a 50 bps slippage gave `ok`. The reported `gapBps` is still truncated toward zero.
- Redaction: the Basic-auth form of RPC userinfo is now also redacted unpadded, as base64url, and in its percent-encoded, JSON-escaped and HTML-escaped spellings (before: only padded standard base64, as sent).
- Third-party signals: every string a provider chose (disclaimer, symbol, name, issuer, passport, timestamps, imitated symbol) is now shown without control, format (bidi), surrogate and separator characters, the same list as for a token's own text (before: shown as sent). The impostor verdict still reads the symbol as sent, so a symbol made only of such characters keeps its warning.
- Proof of Stock: an impostor verdict whose imitated symbol is only hidden characters reads `Imitates a listed symbol`, not `Imitates ` with nothing after it.
- StockGuard NAV reference: a board without a list of rows (absent, null, an object, a string, a number) is now "unavailable" with nothing of the board shown, as in the SDK (before: "no_nav" with the board's disclaimer and time). An empty list is still an answer: "no_nav".
