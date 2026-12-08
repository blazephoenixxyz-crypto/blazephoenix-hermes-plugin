# Changelog

## Unreleased

- StockGuard NAV reference: a board without a list of rows (absent, null, an object, a string, a number) is now "unavailable" with nothing of the board shown, as in the SDK (before: "no_nav" with the board's disclaimer and time). An empty list is still an answer: "no_nav".
