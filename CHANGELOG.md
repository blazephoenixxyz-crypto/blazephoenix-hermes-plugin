# Changelog

## Unreleased

- `usd_value`: a leg whose `previewPlan` route spends more than the leg amount (the first hop's `amountIn`, or the sum of its legs' `amountIn`) is `not measured` with reason `route spends more than the leg amount`, the same predicate as `overspends` in the Blaze Phoenix API (`worker/codec.ts`, applied per leg in `worker/usd.ts`).
