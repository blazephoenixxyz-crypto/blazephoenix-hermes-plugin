# Changelog

## Unreleased

- RPC URLs: plain `http://` is accepted only for a node on this machine (`localhost`, `127.0.0.1`, `[::1]`); any other host needs `https://`, otherwise the chain answers `rpc_required`. Same rule as `@blazephoenix/sdk` `isAllowedRpcUrl`.
