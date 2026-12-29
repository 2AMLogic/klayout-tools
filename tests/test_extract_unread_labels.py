"""A zero-label run names the text it skipped, and never predicts zero pins
beside a nonzero ``pin_count`` (issue #11864).

``klt place-and-route`` for IHP writes pin and net text on datatype 25, which
the ``sg13cmos5l`` deck does not read. Every layout here is synthetic: no PDK.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.evidence_canonicalize import canonicalize
from klayout_tools.extract import rerun_extract_report, run_extract
from klayout_tools.extract_unread_labels import (
    reconcile_zero_label_warnings,
    restore_original_label_warnings,
    unread_label_purpose_warning,
)

_METAL1 = (8, 0)
_PIN_TEXT = (8, 2)
_ROUTER_TEXT = (8, 25)

#: The issue #1385 entry as it read before #11864, byte for byte.
_ORIGINAL_ZERO_LABEL = (
    "found 0 pin-name label(s) on any of this deck's label layers (31/2, 5/2, "
    "8/2, 10/2, 30/2, 50/2, 126/2) anywhere in 'TOP' -- no net can be named, so "
    "0 top-level pins will be promoted below and `klt lvs` will have no "
    "net/device anchor to seed a match against a reference netlist. Compare the "
    "layers `klt layers` reports for this GDS against the list above; for a "
    "`klt place-and-route` layout in particular, check that "
    "request.io.layer_h/layer_v chose a layer this --deck actually scans for pin "
    "labels (issue #1385)"
)


def _text(layout, cell, pair, string, x=0, y=0):
    cell.shapes(layout.layer(*pair)).insert(kdb.Text(string, x, y))


def _wire_layout(text_pair=_ROUTER_TEXT):
    """One routed Metal1 shape named ``A``: by text and by DEF property 1."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    wire = top.shapes(layout.layer(*_METAL1)).insert(kdb.Box(-500, -100, 500, 100))
    wire.set_property(1, "A")
    _text(layout, top, text_pair, "A")
    return layout


def _write(layout, path: Path) -> str:
    layout.write(str(path))
    return str(path)


def _extract(tmp_path, layout, name="run", **options):
    gds = _write(layout, tmp_path / f"{name}.gds")
    return run_extract(
        gds, "sg13cmos5l", output=str(tmp_path / f"{name}.spice"), **options
    )


def _pins(report):
    return sorted(net["name"] for net in report["nets"] if net["pin"])


def _starting(report, prefix):
    return [w for w in report["warnings"] if w.startswith(prefix)]


def _zero(report):
    return _starting(report, "found 0 pin-name label(s)")


def _unread(report):
    return _starting(report, "text on datatype(s) this deck does not read")


def _claims_no_pins(report):
    return any(
        "0 top-level pins" in w or "no label-named net will be promoted" in w
        for w in report["warnings"]
    )


def test_default_names_the_unread_datatype_and_the_option(tmp_path):
    report = _extract(tmp_path, _wire_layout())

    assert report["pin_count"] == 0
    assert _zero(report) == [_ORIGINAL_ZERO_LABEL]
    (unread,) = _unread(report)
    assert "8/25 (label role 'metal0', read from 8/2)" in unread
    assert "`--label-layer metal0=8/25`" in unread
    assert "--def-net-names" in unread


def test_def_net_names_pins_are_not_reported_as_zero(tmp_path):
    report = _extract(tmp_path, _wire_layout(), def_net_names=True)

    assert report["pin_count"] == 1
    assert _pins(report) == ["A"]
    assert not _claims_no_pins(report)
    (zero,) = _zero(report)
    assert "take their names from another source (`--def-net-names`" in zero


def test_the_suggested_option_reads_the_names(tmp_path, capsys):
    """Run the CLI with exactly the options the warning printed."""
    (unread,) = _unread(_extract(tmp_path, _wire_layout()))
    (options,) = re.findall(r"`(--label-layer [^`]*)`", unread)

    argv = ["extract", str(tmp_path / "run.gds"), "--deck", "sg13cmos5l"]
    argv += ["-o", str(tmp_path / "cli.spice"), *options.split(), "--format", "json"]
    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["pin_count"] == 1
    assert _pins(report) == ["A"]
    assert not _zero(report) and not _unread(report)


def test_pin_purpose_labels_extract_without_either_entry(tmp_path):
    report = _extract(tmp_path, _wire_layout(_PIN_TEXT))

    assert _pins(report) == ["A"]
    assert not _zero(report) and not _unread(report)


def test_def_net_names_that_name_nothing_still_warns_of_zero_pins(tmp_path):
    layout = _wire_layout()
    metal = layout.layer(*_METAL1)
    top = layout.top_cell()
    top.shapes(metal).clear()
    top.shapes(metal).insert(kdb.Box(-500, -100, 500, 100))

    report = _extract(tmp_path, layout, def_net_names=True)

    assert report["pin_count"] == 0
    assert _zero(report) == [_ORIGINAL_ZERO_LABEL]
    assert any("0 top-level pins are promoted" in w for w in report["warnings"])


def test_each_role_suggests_the_datatype_with_the_most_names(tmp_path):
    layout = _wire_layout()
    top = layout.top_cell()
    _text(layout, top, _ROUTER_TEXT, "B", 100)
    _text(layout, top, _METAL1, "note")
    _text(layout, top, (10, 25), "C")
    _text(layout, top, (63, 0), "cell title")  # no label role uses layer 63

    (unread,) = _unread(_extract(tmp_path, layout))

    assert "8/0, 8/25 (label role 'metal0', read from 8/2)" in unread
    assert "10/25 (label role 'metal1', read from 10/2)" in unread
    assert "`--label-layer metal0=8/25 --label-layer metal1=10/25`" in unread
    assert "63/0" not in unread


def test_unread_text_follows_the_label_scope_and_override(tmp_path):
    layout = _wire_layout(_METAL1)
    top = layout.top_cell()
    top.shapes(layout.layer(*_METAL1)).clear()
    child = layout.create_cell("CHILD")
    _text(layout, child, _ROUTER_TEXT, "Y")
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    top_cell = layout.top_cell()
    deck = get_extraction_deck("sg13cmos5l")

    assert unread_label_purpose_warning(layout, top_cell, deck)
    assert unread_label_purpose_warning(layout, top_cell, deck, top_only=True) == []
    # A role with no label layer at all is judged by its conductor's number.
    cleared = get_extraction_deck("sg13cmos5l", label_layers={"metal0": None})
    (entry,) = unread_label_purpose_warning(layout, top_cell, cleared)
    assert "read from no layer" in entry


def test_top_scope_reports_its_own_unread_text(tmp_path):
    report = _extract(tmp_path, _wire_layout(), label_scope="top")

    (unread,) = _unread(report)
    assert "metal0=8/25" in unread
    named = _extract(
        tmp_path, _wire_layout(), "named", label_scope="top", def_net_names=True
    )
    assert _pins(named) == ["A"]
    assert not _claims_no_pins(named)
    assert "from label text under this scope" in _zero(named)[0]


# --------------------------------------------------------------------------- #
# Abstracted standard cells (`klt place-and-route`'s own stream)
# --------------------------------------------------------------------------- #

_LEF_PIN = """  PIN {name}
    DIRECTION {direction} ;
    PORT
      LAYER Metal1 ;
        RECT {left} -0.1 {right} 0.1 ;
    END
  END {name}
"""


def _routed_block(tmp_path):
    """One ``buf`` cell with ``A``/``X`` pin text, routed out to ``IN``/``OUT``,
    all text on 8/25."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    cell = layout.create_cell("sg13cmos5l_buf_1")
    metal = layout.layer(*_METAL1)
    for name, x in (("A", 0), ("X", 2000)):
        cell.shapes(metal).insert(kdb.Box(x - 100, -100, x + 100, 100))
        _text(layout, cell, _ROUTER_TEXT, name, x)
    top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans()))
    for name, left, right, at in (("IN", -3000, 0, -3000), ("OUT", 2000, 5000, 5000)):
        wire = top.shapes(metal).insert(kdb.Box(left - 100, -100, right + 100, 100))
        wire.set_property(1, name)
        _text(layout, top, _ROUTER_TEXT, name, at)
    lef = tmp_path / "buf.lef"
    pins = _LEF_PIN.format(name="A", direction="INPUT", left=-0.1, right=0.1)
    pins += _LEF_PIN.format(name="X", direction="OUTPUT", left=1.9, right=2.1)
    lef.write_text(
        "VERSION 5.8 ;\nMACRO sg13cmos5l_buf_1\n  CLASS CORE ;\n  ORIGIN 0 0 ;\n"
        f"  SIZE 2.0 BY 1.0 ;\n{pins}END sg13cmos5l_buf_1\nEND LIBRARY\n"
    )
    return layout, str(lef)


@pytest.mark.parametrize(
    "options",
    [{"def_net_names": True}, {"label_layers": {"metal0": _ROUTER_TEXT}}],
    ids=["def-net-names", "label-layer"],
)
def test_abstracted_cell_pins_stay_bound(tmp_path, options):
    layout, lef = _routed_block(tmp_path)

    report = _extract(
        tmp_path,
        layout,
        abstract_cell_patterns=("sg13cmos5l_*",),
        abstract_cell_lef_paths=(lef,),
        **options,
    )

    assert _pins(report) == ["IN", "OUT"]
    assert not _claims_no_pins(report)
    netlist = Path(report["netlist_path"]).read_text()
    assert "IN OUT sg13cmos5l_buf_1" in netlist


# --------------------------------------------------------------------------- #
# `--check --rerun` against a report committed before these entries
# --------------------------------------------------------------------------- #


def test_a_report_with_the_original_wording_reruns_as_match(tmp_path):
    """A device puts the synthesized substrate global on a pin, so the fresh
    entry is reworded while an older report carries the original."""
    from test_sg13cmos5l_deck import _make_nfet_layout_labelled_on_the_text_purpose

    (tmp_path / ".git").mkdir()  # repo-scopes `file`, so `--rerun` finds it
    fresh = _extract(tmp_path, _make_nfet_layout_labelled_on_the_text_purpose())
    assert fresh["pin_count"] == 1
    assert not _claims_no_pins(fresh)
    assert _unread(fresh)

    (zero,) = _zero(fresh)
    (unread,) = _unread(fresh)
    older = dict(fresh)
    older["warnings"] = [
        _ORIGINAL_ZERO_LABEL if w == zero else w
        for w in fresh["warnings"]
        if w != unread
    ]
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(older))

    rerun = rerun_extract_report(str(committed))

    assert rerun["status"] == "match", rerun["drift"]
    assert _zero(rerun["fresh"]) == [zero]
    # The canonical view of the older report is untouched, so its hash holds.
    assert restore_original_label_warnings(older) is older
    assert (
        canonicalize(fresh, "extract")["warnings"]
        == (canonicalize(older, "extract")["warnings"])
    )


def test_helpers_leave_other_reports_alone():
    warnings = ["other", _ORIGINAL_ZERO_LABEL]
    assert reconcile_zero_label_warnings(warnings, [{"pin": False}]) is warnings
    assert reconcile_zero_label_warnings(warnings, []) is warnings
    reworded = reconcile_zero_label_warnings(warnings, [{"pin": True}])
    assert reworded[0] == "other" and "0 top-level pins" not in reworded[1]

    malformed = {"warnings": "not a list"}
    assert restore_original_label_warnings(malformed) is malformed
    report = {"warnings": [*reworded, 3]}
    assert restore_original_label_warnings(report) == {"warnings": [*warnings, 3]}
