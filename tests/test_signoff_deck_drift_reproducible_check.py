"""Verifying a ``--reproducible`` record, and the live deck comparison the
mode leaves in place (issue #11337).

- ``klt signoff --check --reproducible`` reproduces a record committed on the
  producing host once the deck script is gone from this one;
- ``klt signoff --check`` still reads ``match`` across such hosts for a
  record committed *without* the flag, because ``deck_drift`` is excluded
  from its comparison;
- ``klt drc --check`` still compares the actual deck -- the cited bytes,
  other bytes, or none -- untouched by the signoff mode. That is where the
  live comparison lives once a record no longer states it.

Fixtures are imported from ``test_signoff_deck_drift_reproducible`` (the
cross-module pattern ``test_signoff_deck_drift_check`` uses with
``test_signoff_deck_drift``).
"""

from __future__ import annotations

import json

import pytest

from klayout_tools._digest import content_hash, content_hash_bytes
from klayout_tools.cli import main
from test_signoff_deck_drift import _write
from test_signoff_deck_drift_reproducible import (
    _CITED_HASH,
    _HOSTS,
    _STATE,
    _assert_not_recorded,
    _item,
    _klayout_report,
    _leave_deck_as,
    _manifest_path,
    _render,
)


def test_check_reproduces_a_committed_record_on_a_host_without_the_deck(
    tmp_path, capsys
):
    """Committed on the producing host under ``--reproducible``, the record
    still reproduces once the deck is gone: ``--check --reproducible`` exits
    ``0``. The deck's absence is a finding about the host, not the record."""
    report, deck = _klayout_report(tmp_path)
    manifest = _manifest_path(tmp_path, report)
    code, text = _render(manifest, "--reproducible", capsys=capsys)
    assert code == 3
    committed = tmp_path / "signoff.json"
    committed.write_text(text)

    _leave_deck_as("absent", deck)
    code, text = _render(
        manifest, "--check", str(committed), "--reproducible", capsys=capsys
    )
    payload = json.loads(text)
    assert code == 0
    assert (payload["status"], payload["drift"], payload["doc_drift"]) == (
        "match",
        [],
        False,
    )
    _assert_not_recorded(_item(payload["fresh"], 3)["citation"]["deck_drift"])


def test_check_still_matches_when_only_the_live_deck_disclosure_differs(
    tmp_path, capsys
):
    """A record committed *without* the flag on the producing host reads
    ``current``; ``--check`` on a host without the deck still matches,
    because ``deck_drift`` is left out of the comparison -- and the embedded
    ``fresh`` report still states the live ``unverifiable``."""
    report, deck = _klayout_report(tmp_path)
    manifest = _manifest_path(tmp_path, report)
    code, text = _render(manifest, capsys=capsys)
    assert code == 3
    assert _item(json.loads(text), 3)["citation"]["deck_drift"][_STATE] == "current"
    committed = tmp_path / "signoff.json"
    committed.write_text(text)

    _leave_deck_as("absent", deck)
    code, text = _render(manifest, "--check", str(committed), capsys=capsys)
    payload = json.loads(text)
    assert code == 0
    assert (payload["status"], payload["drift"]) == ("match", [])
    assert (
        _item(payload["fresh"], 3)["citation"]["deck_drift"][_STATE] == "unverifiable"
    )


@pytest.mark.parametrize("host", _HOSTS)
def test_drc_check_still_compares_the_actual_deck(tmp_path, capsys, host):
    """``klt drc --check`` is untouched by the signoff mode: the deck with
    the cited bytes verifies (``0``), other bytes are a mismatch on
    ``provenance.deck.content_hash`` (``3``) and an absent one is
    ``deck_not_found`` (``3``)."""
    report, deck = _klayout_report(tmp_path)
    layout = tmp_path / "design.gds"
    layout.write_bytes(b"\x00\x06\x00\x02layout-bytes")
    report["file"] = str(layout)
    report["provenance"]["input"]["content_hash"] = content_hash(str(layout))
    path = _write(tmp_path, "drc.json", report)
    _leave_deck_as(host, deck)

    code = main(["drc", "--check", path, "--format", "json"])
    result = json.loads(capsys.readouterr().out)

    assert code == (0 if host == "cited-bytes" else 3)
    row = next(
        check
        for check in result["checks"]
        if check["field"] == "provenance.deck.content_hash"
    )
    assert row["expected"] == report["provenance"]["deck"]["content_hash"]
    if host == "absent":
        assert (row["match"], row["actual"]) == (False, None)
        assert row["deck_not_found"]["recorded"] == deck
    else:
        assert row["match"] == (host == "cited-bytes")
        assert row["actual"] == (
            _CITED_HASH if host == "cited-bytes" else content_hash_bytes(b"# edited\n")
        )
