"""``def_pin_promotion`` on an inline-extraction ``klt lvs`` report (issue
#12590).

The compare reads the two circuits, so a DEF port that reached neither is
invisible to it: ``status`` is ``match`` and ``pin_set_difference`` is empty.
With ``layout.def_pins`` the report now carries the extraction's own
promotion block, and a port whose DEF record is named differently from its
net (``- out + NET u.out``) is promoted under the label drawn on its pad, so
it anchors by name. Lives apart from ``test_lvs.py`` to respect the file-size
ratchet.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import def_pin_record_support as support
import test_lvs as base
from klayout_tools import lvs
from klayout_tools.cli import main
from klayout_tools.lvs import rerun_lvs_report, run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CONTROL = (support.IN_RECORD, support.SAME_NAME_OUT_RECORD, support.EXTRA_RECORD)


@pytest.fixture
def design(tmp_path, monkeypatch):
    """The issue's layout, library and reference in a fresh checkout, which
    is also the working directory."""
    (tmp_path / ".git").mkdir()
    support.write_layout(tmp_path / "top.gds")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _request(design: Path, *records: str, **options: object) -> str:
    """The request text for a DEF of ``records`` (none: no ``def_pins``)."""
    if records:
        support.write_def(design / "top.def", *records)
    request = json.loads(Path(support.write_lvs_request(design)).read_text())
    if not records:
        del request["layout"]["def_pins"]
    if options:
        request["options"] = options
    return json.dumps(request)


def _anchored(report: dict) -> list[str]:
    entry = next(
        m
        for m in report["mismatches"]
        if m["category"] == "topology.top_level_pins_anchored"
    )
    return sorted(entry["details"]["pins"])


def test_record_named_differently_from_its_net_anchors_by_name(design):
    """The reported case: ``- out + NET u.out`` with the pad labelled
    ``out``. Default gate-level anchoring binds both ports, and ``OUT`` is no
    longer a reference-only pin."""
    report = run_lvs(_request(design, support.IN_RECORD, support.OUT_RECORD))

    assert report["status"] == "match"
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 2,
    }
    assert _anchored(report) == ["IN", "OUT"]
    assert report["pin_set_difference"]["reference_only_pins"] == []
    assert report["pin_set_difference"]["layout_only_pins"] == []
    assert report["def_pins"] == "top.def"
    assert report["def_pin_promotion"] == {
        "declared": 2,
        "promoted": 2,
        "unmatched": [],
        "findings": [],
        "pin_names": {"u.out": ["out"]},
    }
    base._assert_lvs_report_conforms(report)


def test_port_missing_from_both_circuits_is_named_outside_the_warnings(design):
    """The control: a third DEF record with no geometry and no reference
    port. The circuits still match with both real ports anchored, and only
    the promotion block says a declared port is absent."""
    report = run_lvs(_request(design, *_CONTROL))

    assert report["status"] == "match"
    assert report["top_level_pin_anchoring"]["anchored_pin_count"] == 2
    assert report["pin_set_difference"]["reference_only_pins"] == []
    assert report["pin_set_difference"]["layout_only_pins"] == []
    promotion = report["def_pin_promotion"]
    assert promotion == {
        "declared": 3,
        "promoted": 2,
        "unmatched": ["u.extra"],
        "findings": [],
        "pin_names": {"u.extra": ["extra"]},
    }
    # The unpromoted DEF pin by its record name, read as the docs describe.
    assert [
        pin for net in promotion["unmatched"] for pin in promotion["pin_names"][net]
    ] == ["extra"]
    assert "extra" not in json.dumps(report["warnings"])
    base._assert_lvs_report_conforms(report)


def test_report_without_def_pins_carries_no_block(design):
    report = run_lvs(_request(design))

    assert report["status"] == "match"
    assert "def_pin_promotion" not in report
    assert "def_pins" not in report


def test_resumed_extraction_reports_the_retained_block(design, monkeypatch):
    """``options.resume_extract`` skips the extraction, so the block comes
    from the checkpoint, whose identity covers both spellings."""
    first = run_lvs(_request(design, *_CONTROL, keep_extracted=True))
    sidecar = design / ".klt" / "lvs" / "top.spice.checkpoint.json"
    record = json.loads(sidecar.read_text())
    assert record["extraction"]["def_pins"] == {
        "nets": ["in", "out", "u.extra"],
        "pin_names": {"u.extra": ["extra"]},
    }

    def no_extraction(*args, **kwargs):
        raise AssertionError("the layout was extracted again")

    monkeypatch.setattr(lvs, "extract_netlist_from_layout", no_extraction)
    resumed = run_lvs(_request(design, *_CONTROL, resume_extract=True))

    assert resumed["layout_checkpoint"]["resumed"] is True
    assert resumed["def_pin_promotion"] == first["def_pin_promotion"]
    assert resumed["def_pin_promotion"]["unmatched"] == ["u.extra"]


def test_checkpoint_of_another_pin_spelling_is_not_resumed(design):
    """Same net names, a different record name: the retained extraction
    promoted by other labels, so it does not stand for this request."""
    run_lvs(
        _request(design, support.IN_RECORD, support.OUT_RECORD, keep_extracted=True)
    )
    renamed = "- y + NET u.out + DIRECTION OUTPUT + USE SIGNAL ;"

    again = run_lvs(_request(design, support.IN_RECORD, renamed, resume_extract=True))

    assert again["layout_checkpoint"]["resumed"] is False
    assert again["def_pin_promotion"]["promoted"] == 1
    assert again["def_pin_promotion"]["unmatched"] == ["u.out"]
    assert again["def_pin_promotion"]["pin_names"] == {"u.out": ["y"]}


def test_rerun_recomputes_the_block(design):
    """``--check --rerun`` replays ``layout.def_pins`` from the DEF path, so
    the block is recomputed: unchanged it is no drift, and a report committed
    before the block existed gains it without drifting."""
    committed = run_lvs(_request(design, *_CONTROL))
    report_path = design / "lvs.json"
    base._write_report(report_path, committed)

    result = rerun_lvs_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["def_pin_promotion"] == committed["def_pin_promotion"]

    del committed["def_pin_promotion"]
    base._write_report(report_path, committed)
    older = rerun_lvs_report(str(report_path))
    assert older["drift"] == []
    assert older["fresh"]["def_pin_promotion"]["unmatched"] == ["u.extra"]


def test_cli_report_carries_the_block(design, capsys):
    """``klt lvs request.json --format json`` as the issue ran it."""
    Path("request.json").write_text(_request(design, *_CONTROL))

    code = main(["lvs", "request.json", "--format", "json"])
    report = json.loads(capsys.readouterr().out)

    assert code == 0
    assert report["status"] == "match"
    assert report["def_pin_promotion"]["unmatched"] == ["u.extra"]
    assert report["def_pin_promotion"]["pin_names"] == {"u.extra": ["extra"]}
