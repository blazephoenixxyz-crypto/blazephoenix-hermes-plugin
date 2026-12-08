# Changelog

## Unreleased

- `verify_calldata` and `quote`: a route leg that the Router sends to Uniswap V4 with a hook whose address bits let it return swap deltas is refused (`calldata_mismatch`), as the Router refuses it (`RouterE(9)`). The answer gains `notChecked`: a V4 hook that runs in the swap is listed there, because the Router also refuses it while the Hub has it paused, which calldata cannot show. The copied kind table and hook bits are pinned to bp-dex (`tests/fixtures/router-hook-gate.json`, `tests/test_dex_parity.py`).
