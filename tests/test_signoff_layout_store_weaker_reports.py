"""Offline item 2 takes only a completed, re-hashed store verification (issue
#12599).

``klt artifact verify`` now has two outputs that are weaker than the store
verification ``klt signoff`` accepts for a store-held layout (#12439): the
report of a ``--presence`` check, which compared keys and sizes and re-hashed
nothing, and the error of a run that stopped early, whose ``partial`` block
lists the entries it had checked. Neither may stand in for the full report,
even when every row it carries says ``ok``. The fixture and helpers are those
of ``test_signoff_layout_store``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools.cli import main
from test_artifact_verify import _entry
from test_signoff_layout_store import (
    GRADE,
    MANIFEST,
    REPORT,
    VERIFY,
    _cli,
    _item,
    _read,
    _refused,
    _write,
)
from test_signoff_layout_store import layout as layout
from test_signoff_layout_stream import _row


def _graded_item(capsys) -> dict:
    """Item 2 as ``klt signoff --manifest`` grades it (exit 3: the other items
    of the tier have no evidence)."""
    return _row(_cli(capsys, GRADE, code=3), 2)


def _stop_after_the_layout(layout, monkeypatch) -> None:
    """Add a second entry to the manifest and make the broker refuse it, so a
    verify checks the layout (``ok``) and then stops."""
    manifest = _read(MANIFEST)
    manifest["entries"].append({**_entry("0" * 64, 1), "name": "later.bin"})
    _write(MANIFEST, manifest)
    real = layout.presign

    def refusing(op, kind, repo, sha256, size=None):
        if sha256 == "0" * 64:
            raise store.ArtifactError("refused", "broker_refused")
        return real(op, kind, repo, sha256, size)

    monkeypatch.setattr(layout, "presign", refusing)
    monkeypatch.setattr(store, "resolve_broker", lambda _: layout)


def test_a_presence_report_is_not_store_verification(layout, monkeypatch, capsys):
    """The layout is in the store and the presence check says ``ok``, but no
    byte of it was re-hashed: ``klt signoff`` rejects the report as
    ``artifact_verification``."""
    assert _graded_item(capsys)["status"] == "met", "the full report is accepted"
    monkeypatch.setattr(store, "resolve_broker", lambda _: layout)

    report = _cli(capsys, [*VERIFY, "--presence"])

    assert report["status"] == "ok"
    assert [row["status"] for row in report["entries"]] == ["ok"]
    assert report["mode"] == "presence"
    assert report["mode"] not in ("store", "local")
    assert report["rehashed"] is False
    _write(REPORT, report)
    item = _graded_item(capsys)
    _refused(item)
    assert "no matching store verification in verify.json" in json.dumps(item)
    _refused(_item())


def test_a_presence_report_relabelled_as_store_is_still_refused(
    layout, monkeypatch, capsys
):
    """``mode`` is the first thing checked, and not the only one: the report
    still says its contents were not re-hashed."""
    monkeypatch.setattr(store, "resolve_broker", lambda _: layout)
    report = _cli(capsys, [*VERIFY, "--presence"])

    _write(REPORT, {**report, "mode": "store"})

    _refused(_item())


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_stopped_run_is_not_store_verification(layout, monkeypatch, capsys, fmt):
    """The layout was checked and is ``ok``; the run then stopped on the next
    entry. What it wrote is an error, and is rejected whichever stream a
    caller saved."""
    _stop_after_the_layout(layout, monkeypatch)

    assert main([*VERIFY, "--format", fmt]) == 1

    out, err = capsys.readouterr()
    assert out == ""
    if fmt == "json":
        partial = json.loads(err)["error"]["partial"]
        assert partial["incomplete"] is True
        assert (partial["entry_count"], partial["checked_count"]) == (2, 1)
        assert [row["status"] for row in partial["entries"]] == ["ok"]
    for saved in (out, err):
        REPORT.write_text(saved)
        _refused(_item())
    REPORT.write_text(err)
    _refused(_graded_item(capsys))


def _stopped_partial(layout, monkeypatch, capsys) -> dict:
    """The ``partial`` block of a run that checked the layout (``ok``) and was
    stopped on a second entry."""
    _stop_after_the_layout(layout, monkeypatch)
    assert main([*VERIFY, "--format", "json"]) == 1
    return json.loads(capsys.readouterr().err)["error"]["partial"]


@pytest.mark.parametrize("entry_count", ["total", "checked"])
def test_partial_results_dressed_as_a_report_are_refused(
    layout, monkeypatch, capsys, entry_count
):
    """A caller that lifts ``error.partial`` into the shape of a store report
    gets nowhere, even with every checked entry ``ok`` and the count made to
    agree with the rows: the block says it is incomplete."""
    partial = _stopped_partial(layout, monkeypatch, capsys)
    assert {row["status"] for row in partial["entries"]} == {"ok"}
    dressed = {
        "schema_version": 1,
        "manifest": str(MANIFEST),
        "mode": "store",
        "status": "ok",
        **partial,
    }
    if entry_count == "checked":
        dressed["entry_count"] = len(dressed["entries"])

    _write(REPORT, dressed)

    _refused(_item())


@pytest.mark.parametrize(
    "marker",
    [
        {"rehashed": False},
        {"incomplete": True},
        {"incomplete": False},
        {"checked_count": 1},
        {"partial": {}},
    ],
)
def test_a_marker_of_a_weaker_check_refuses_a_store_report(layout, marker):
    """Each field that a presence report or a stopped run's results carry is
    enough on its own, whatever ``mode`` the document claims."""
    assert _item()["status"] == "met"
    report = _read(REPORT)
    assert report["mode"] == "store"

    _write(REPORT, {**report, **marker})

    _refused(_item())
