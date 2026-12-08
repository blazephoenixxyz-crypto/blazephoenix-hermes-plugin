# Changelog

## Unreleased

- Phoenix Check, execution: a preview exactly 2000 bps above the dry-run is now `danger` (no transaction, `execution_mismatch`), and both the hard line and the slippage line compare the unrounded gap, as `@blazephoenix/sdk` `executionCheck`. Before, the gap was truncated first, so 2000 bps gave `caution` and 50.5 bps against a 50 bps slippage gave `ok`. The reported `gapBps` is still truncated toward zero.
