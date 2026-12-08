# Changelog

## Unreleased

- RPC URLs: plain `http://` is accepted only for a node on this machine (`localhost`, `127.0.0.1`, `[::1]`); any other host needs `https://`, otherwise the chain answers `rpc_required`. Same rule as `@blazephoenix/sdk` `isAllowedRpcUrl`.
- `verify_calldata` and `quote`: calldata paying the zero address is refused (`calldata_mismatch`), whatever recipient was asked for.
- `quote`: `unsignedTx` carries only the verified fields (`to`, `data`, `value`) plus `chainId`, and `approval` only `token`, `spender` and `amount`. Gas, fee, nonce or sender fields from the hosted decode are no longer passed on; your wallet sets gas and fees.
- Phoenix Check, execution: a preview exactly 2000 bps above the dry-run is now `danger` (no transaction, `execution_mismatch`), and both the hard line and the slippage line compare the unrounded gap, as `@blazephoenix/sdk` `executionCheck`. Before, the gap was truncated first, so 2000 bps gave `caution` and 50.5 bps against a 50 bps slippage gave `ok`. The reported `gapBps` is still truncated toward zero.
- Redaction: the Basic-auth form of RPC userinfo is now also redacted unpadded, as base64url, and in its percent-encoded, JSON-escaped and HTML-escaped spellings (before: only padded standard base64, as sent).
