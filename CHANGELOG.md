# Changelog

## Unreleased

- Third-party signals: every string a provider chose (disclaimer, symbol, name, issuer, passport, timestamps, imitated symbol) is now shown without control, format (bidi), surrogate and separator characters, the same list as for a token's own text (before: shown as sent). The impostor verdict still reads the symbol as sent, so a symbol made only of such characters keeps its warning.
- Proof of Stock: an impostor verdict whose imitated symbol is only hidden characters reads `Imitates a listed symbol`, not `Imitates ` with nothing after it.
