# Changelog

## Unreleased

- RPC URLs: plain `http://` is accepted only for a node on this machine (`localhost`, `127.0.0.1`, `[::1]`); any other host needs `https://`, otherwise the chain answers `rpc_required`. Same rule as `@blazephoenix/sdk` `isAllowedRpcUrl`.
- `verify_calldata` and `quote`: calldata paying the zero address is refused (`calldata_mismatch`), whatever recipient was asked for.
- `quote`: `unsignedTx` carries only the verified fields (`to`, `data`, `value`) plus `chainId`, and `approval` only `token`, `spender` and `amount`. Gas, fee, nonce or sender fields from the hosted decode are no longer passed on; your wallet sets gas and fees.
