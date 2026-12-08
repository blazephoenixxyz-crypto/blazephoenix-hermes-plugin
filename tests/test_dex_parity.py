"""Cross-repo pin: the bp-dex lines vendored in tests/fixtures/router-hook-gate.json are still in bp-dex.

bp.py copies the Router's V4 hook gate (the kind table, the dispatch, the hook address bits) so the pure
verifier refuses from calldata what the Router refuses with RouterE(9); tests/test_offline.py checks that copy
against the vendored lines. This test checks the vendored lines against bp-dex itself, and turns red when the
table or the gate moves there: then re-vendor the fixture and re-copy bp.py.

BLAZEPHOENIX_DEX_SRC is a bp-dex checkout (a directory with src/) or a raw base URL, e.g.
https://raw.githubusercontent.com/blazephoenixxyz-crypto/Blaze-Phoenix-Dex/main (skipped when unset)."""

import json
import os
import pathlib
import re
import urllib.request

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = os.environ.get("BLAZEPHOENIX_DEX_SRC", "")
GATE = json.loads((ROOT / "tests/fixtures/router-hook-gate.json").read_text())

pytestmark = pytest.mark.skipif(not SRC, reason="BLAZEPHOENIX_DEX_SRC not set")


def _lines(rel):
    if SRC.startswith("https://"):
        with urllib.request.urlopen(f"{SRC.rstrip('/')}/{rel}", timeout=30) as r:
            text = r.read().decode()
    else:
        text = (pathlib.Path(SRC) / rel).read_text()
    return [re.sub(r"\s+", " ", line.strip()) for line in text.splitlines()]


@pytest.mark.parametrize("rel", sorted(GATE["files"]))
def test_vendored_lines_are_still_in_bp_dex(rel):
    text, pos = _lines(rel), -1
    for _, line in GATE["files"][rel]:
        hits = [i for i, t in enumerate(text) if t == line]
        assert hits, f"{rel} no longer has: {line}"
        if rel.endswith("Router.sol"):   # the dispatch and the gate keep their order
            later = [i for i in hits if i > pos]
            assert later, f"{rel} has it out of order: {line}"
            pos = later[0]
