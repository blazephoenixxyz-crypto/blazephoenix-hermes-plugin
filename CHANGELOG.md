# Changelog

## Unreleased

- Redaction: the Basic-auth form of RPC userinfo is now also redacted unpadded, as base64url, and in its percent-encoded, JSON-escaped and HTML-escaped spellings (before: only padded standard base64, as sent).
