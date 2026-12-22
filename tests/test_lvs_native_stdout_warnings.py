"""Native SPICE reader diagnostics must leave ``klt lvs`` stdout parseable
(issue #9083).

``kdb.NetlistSpiceReader`` writes the ``Warning: Control statement ignored:
<card>`` lines it prints for analysis cards it skips (``.op``, ``.temp``,
``.tran``, ...) straight to file descriptor 1, where no ``sys.stdout``
redirect sees them, so ``klt lvs --format json`` put them ahead of the
report. Every SPICE read on the ``klt lvs`` path now forwards fd 1 to
stderr for the duration of the read.

KLayout 0.30.13 skipped ``.option scale`` with that warning too; 0.30.14
reads it and applies the scale, so the warned cards here are ``.temp`` and
``.op``, and the scale directive has its own tests below.
"""

from __future__ import annotations

import json
import os

import klayout.db as kdb
import pytest

from helpers import lvs_runset_fixtures as fx
from klayout_tools import lvs, lvs_runset, lvs_runset_census, lvs_runset_reference
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, run_lvs
from test_lvs import (
    _INVERTER_SPICE,
    _INVERTER_SUBCKT_CALL_SKY130,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SCALE = ".option scale=1.0u"
_TEMP = ".temp 27"
_OP = ".op"

_WARNING_NAME = {_TEMP: "temp", _OP: "op"}

_REFERENCE = {
    "plain-element": _INVERTER_SPICE,
    "subckt-call": _INVERTER_SUBCKT_CALL_SKY130,
}

# The inverter as a PDK library writes it: SI-scaled sizes that rely on an
# ambient ``.option scale=1.0u`` (``w=650000u`` is 0.65 um under it).
_INVERTER_SUBCKT_CALL_LIBRARY = """
.subckt inv A Y VPWR VGND
XM1 Y A VGND VGND sky130_fd_pr__nfet_01v8 L=150000u W=650000u
XM2 Y A VPWR VPWR sky130_fd_pr__pfet_01v8 L=150000u W=1000000u
.ends
"""

_SELF_COMPARE_COUNTS = {
    "nets": {"layout": 4, "reference": 4, "matched": 4},
    "devices": {"layout": 2, "reference": 2, "matched": 2},
    "pins": {"layout": 4, "reference": 4, "matched": 4},
}


def _with_card(card: str | None, text: str = _INVERTER_SPICE) -> str:
    return f"{card}\n{text}" if card else text


def _request_path(
    tmp_path, layout_text: str, reference_text: str, form: str = "plain-element"
) -> str:
    """Write both netlists and the request comparing them."""
    return _write_request(
        tmp_path / "request.json",
        {
            "layout": {
                "netlist": _write(tmp_path / "layout.spice", layout_text),
                "top": "inv",
            },
            "reference": {
                "netlist": _write(tmp_path / "ref.spice", reference_text),
                "top": "inv",
                "form": form,
            },
        },
    )


def _run_lvs_json(request_path: str, capfd) -> tuple[int, dict, str]:
    """``(exit code, parsed report, stderr)`` for ``klt lvs --format json``.

    ``capfd`` sees file descriptor 1, so a native line ahead of the report
    fails the parse instead of slipping past a ``sys.stdout`` capture."""
    code = main(["lvs", request_path, "--format", "json"])
    captured = capfd.readouterr()
    return code, json.loads(captured.out), captured.err


@pytest.mark.parametrize(
    ("side", "form", "card"),
    [
        ("reference", "plain-element", _TEMP),
        ("reference", "plain-element", _OP),
        ("reference", "subckt-call", _TEMP),
        ("reference", "subckt-call", _OP),
        ("layout", "plain-element", _TEMP),
        ("layout", "plain-element", _OP),
    ],
)
def test_analysis_card_warning_is_forwarded_and_report_is_unchanged(
    tmp_path, capfd, side, form, card
):
    """Issue #9083: the reader's ``Warning: Control statement ignored`` line
    was written to fd 1 ahead of the report, so stdout was not JSON. It now
    lands on stderr, and the exit code and report are those of the same
    compare without the card (``_SELF_COMPARE_COUNTS`` are the clean
    self-compare's counts, as ``tests/test_lvs.py`` pins them)."""
    text = {"layout": _INVERTER_SPICE, "reference": _REFERENCE[form]}
    text[side] = _with_card(card, text[side])

    code, report, err = _run_lvs_json(
        _request_path(tmp_path, text["layout"], text["reference"], form), capfd
    )

    assert code == 0
    assert report["status"] == "match"
    assert report["mismatch_count"] == 0
    assert report["category_counts"] == {}
    assert report["mismatches"] == []
    assert report["counts"] == _SELF_COMPARE_COUNTS
    assert f"Control statement ignored: {_WARNING_NAME[card]} in" in err


def test_subckt_call_option_scale_keeps_stdout_parseable(tmp_path, capfd):
    """The reported case: a ``subckt-call`` reference carrying ``.option
    scale=1.0u``. KLayout 0.30.14 reads that card instead of skipping it, so
    there is nothing to forward; stdout is still the report alone. The
    converter has already applied the scale to the sizes and drops the card
    from the text the reader sees, so the scale counts once and the compare
    still matches (issue #9069)."""
    code, report, err = _run_lvs_json(
        _request_path(
            tmp_path,
            _INVERTER_SPICE,
            _with_card(_SCALE, _INVERTER_SUBCKT_CALL_LIBRARY),
            "subckt-call",
        ),
        capfd,
    )

    assert code == 0
    assert report["status"] == "match"
    assert "Control statement ignored" not in err


def test_plain_element_option_scale_is_read_not_warned(tmp_path, capfd):
    """A plain-element netlist reaches the reader as written, so the reader
    applies its ``.option scale``: with the card on both sides the compare is
    unchanged and nothing is warned about."""
    code, report, err = _run_lvs_json(
        _request_path(
            tmp_path,
            _with_card(_SCALE, _INVERTER_SPICE),
            _with_card(_SCALE, _INVERTER_SPICE),
        ),
        capfd,
    )

    assert code == 0
    assert report["status"] == "match"
    assert report["counts"] == _SELF_COMPARE_COUNTS
    assert "Control statement ignored" not in err


def test_layout_and_reference_warnings_are_both_forwarded(tmp_path, capfd):
    """One read on each side, so two diagnostics: neither may be lost, and
    the second read starts from a restored fd 1."""
    code, report, err = _run_lvs_json(
        _request_path(
            tmp_path,
            _with_card(_TEMP, _INVERTER_SPICE),
            _with_card(_OP, _INVERTER_SPICE),
        ),
        capfd,
    )

    assert code == 0
    assert report["status"] == "match"
    assert err.count("Control statement ignored") == 2
    assert "Control statement ignored: temp in" in err
    assert "Control statement ignored: op in" in err


def test_card_the_reader_does_not_warn_about_adds_no_warning(tmp_path, capfd):
    """``.options`` (plural) is a card KLayout reads rather than skips: it
    prints nothing, so nothing may be forwarded."""
    code, report, err = _run_lvs_json(
        _request_path(tmp_path, _INVERTER_SPICE, _with_card(".options reltol=1e-3")),
        capfd,
    )

    assert code == 0
    assert report["status"] == "match"
    assert "Control statement ignored" not in err


@pytest.mark.parametrize(
    ("layout_text", "reference_text", "message"),
    [
        ("not a spice file at all", _INVERTER_SPICE, "could not parse layout netlist"),
        (
            _INVERTER_SPICE,
            "not a spice file at all",
            "could not parse reference netlist",
        ),
    ],
)
def test_parse_error_restores_stdout_and_raises_the_same_lvs_error(
    tmp_path, capfd, layout_text, reference_text, message
):
    """The reader raises here without printing a warning first. Afterwards
    fd 1 must be the caller's stdout again, and the error must be the same
    ``LvsError`` as before."""
    request_path = _request_path(tmp_path, layout_text, reference_text)

    with pytest.raises(LvsError, match=message):
        run_lvs(request_path)
    os.write(1, b"after lvs\n")

    captured = capfd.readouterr()
    assert captured.out == "after lvs\n"


def test_line_ignored_diagnostic_leaves_stdout_empty(tmp_path, capfd):
    """The reader's other diagnostic. On malformed input it warns, returns an
    empty netlist, and ``klt lvs`` fails on that; the warning was the only
    thing on stdout. Stdout is now empty, and the warning precedes the error
    envelope on stderr."""
    reference = tmp_path / "ref.spice"
    reference.write_bytes(b"\x00\x01\x02 not spice at all \xff\xfe")
    request_path = _write_request(
        tmp_path / "request.json",
        {
            "layout": {
                "netlist": _write(tmp_path / "layout.spice", _INVERTER_SPICE),
                "top": "inv",
            },
            "reference": {"netlist": str(reference), "top": "inv"},
        },
    )

    assert main(["lvs", request_path, "--format", "json"]) == 1

    captured = capfd.readouterr()
    assert captured.out == ""
    assert "Warning: Line ignored in" in captured.err
    envelope = json.loads(captured.err[captured.err.index("{") :])
    assert envelope["error"]["command"] == "lvs"
    assert "'inv' not found in reference netlist" in envelope["error"]["message"]


def test_runset_empty_extraction_forwards_the_reference_read_warning(tmp_path, capfd):
    """The ``klayout-runset`` engine's empty-extraction verdict (issue #4081)
    re-reads the reference with the stock reader when the database carries
    none."""
    fx.make_gds(str(tmp_path / "top.gds"), 0)
    layout = kdb.Layout()
    layout.read(str(tmp_path / "top.gds"))
    l2n = kdb.LayoutVsSchematic(
        kdb.RecursiveShapeIterator(layout, layout.top_cell(), [])
    )
    l2n.extract_netlist()
    db_path = tmp_path / "empty.lvsdb"
    l2n.write(str(db_path))
    reference_path = _write(tmp_path / "ref.spice", _with_card(_TEMP))

    verdict = lvs_runset.read_lvsdb_verdict(str(db_path), reference_path)

    captured = capfd.readouterr()
    assert captured.out == ""
    assert "Control statement ignored: temp in" in captured.err
    assert verdict["status"] == "mismatch"
    assert [entry["category"] for entry in verdict["mismatches"]] == [
        "device.unmatched",
        "device.unmatched",
    ]


def _runset_inputs(tmp_path, card: str) -> tuple[str, str]:
    """``(reference, deck_file)`` for the runset reads: one NMOS behind a
    card the reader warns about, and the fixture's device-less deck."""
    deck = tmp_path / "pdk.lvs"
    deck.write_text("# runset\n")
    reference = _write(tmp_path / "ref.spice", _with_card(card, fx.SPICE_ONE))
    return reference, str(deck)


def test_runset_reference_source_census_forwards_the_warning(tmp_path, capfd):
    """The ``klayout-runset`` engine re-reads the caller's reference for its
    ``device_census.reference_source`` on every verdict (issue #6902)."""
    reference, deck = _runset_inputs(tmp_path, _TEMP)

    counts = lvs_runset_census._reference_source_census(reference, deck)

    captured = capfd.readouterr()
    assert captured.out == ""
    assert "Control statement ignored: temp in" in captured.err
    assert counts == {"NMOS": 1}


def test_runset_unresolved_call_scan_forwards_the_warning(tmp_path, capfd):
    """...and reads it once more for the ``reference.unresolved_subckt_call``
    scan (issue #4519)."""
    reference, deck = _runset_inputs(tmp_path, _OP)

    findings = lvs_runset_reference._unresolved_reference_calls(
        reference, None, {}, deck, lvs._unresolved_reference_subckt_calls
    )

    captured = capfd.readouterr()
    assert captured.out == ""
    assert "Control statement ignored: op in" in captured.err
    assert findings == []
