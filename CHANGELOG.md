# Changelog

## Unreleased

- `find_token`: each depth rung is read in the block of the candidate's metadata and code by its hash (EIP-1898), no longer by its number, so a reorg at the same height mid-call cannot mix two blocks in one answer. A node that stops serving that hash leaves the rung `not measured` with reason `your RPC stopped serving the block the probe is pinned to`, as `@blazephoenix/sdk` `find` does for its sizes.
