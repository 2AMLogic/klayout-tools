"""A ``label_layers`` override for a metal role the layout never routes on
names its cause instead of going silent (issue #11715).

``metal<i>`` counts from the level ``contact`` lands on, so on a layout
routed on that first level alone an override spelled ``metal1`` re-points a
role whose conductor the stream does not carry. Every name on the
overridden purpose then goes unread, and the override also silences the "no
text on the deck's pin label layers" notice, because the overridden layer
joins the set that notice scans. Both verbs now say so in ``warnings[]``,
and a report committed before the diagnostic existed still reruns clean.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.evidence_canonicalize import canonicalize
from klayout_tools.extract import rerun_extract_report, run_extract
from klayout_tools.extract_label_scope import (
    conductor_is_drawn,
    dangling_label_override_warnings,
    is_dangling_label_override_warning,
    strip_dangling_label_override_warnings,
)
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from test_lvs import (
    _label_layers_fixture,
    _label_layers_request,
    _layout_named_nets,
    _write_report,
)
from test_lvs_label_coverage import _stream

#: sky130 ``met1.drawing``/``met2.drawing``: the conductors behind ``metal1``
#: and ``metal2``. The fixture layout routes on ``li1.drawing`` (``metal0``)
#: alone, so neither is in its stream.
_MET1 = (68, 20)
_MET2 = (69, 20)

#: The issue's spelling: the names sit on the unread li1 purpose ``67/10``,
#: and the request re-points the *second* metal level's role at them.
_WRONG_ROLE = {"metal1": [67, 10]}


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a ``.git`` marker so a committed report's ``file`` is
    repo-scoped and ``--rerun`` can locate it."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _lvs(gds: str, reference: str, mapping: dict | None) -> dict:
    return run_lvs(json.dumps(_label_layers_request(gds, reference, mapping)))


def _extract(gds: str, mapping: dict | None) -> dict:
    overrides = {
        role: tuple(pair) if pair is not None else None
        for role, pair in (mapping or {}).items()
    }
    return run_extract(
        gds,
        "sky130",
        output=str(Path(gds).with_suffix(".spice")),
        label_layers=overrides or None,
    )


def _dangling(report: dict) -> list[str]:
    return [
        warning
        for warning in report["warnings"]
        if is_dangling_label_override_warning(warning)
    ]


def _with_met1_in_a_child(gds: Path) -> str:
    """``gds`` with a sub-cell under ``TOP`` that draws one ``met1`` box."""
    layout = kdb.Layout()
    layout.read(str(gds))
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(*_MET1)).insert(kdb.Box(0, 0, 100, 100))
    layout.cell("TOP").insert(
        kdb.CellInstArray(child.cell_index(), kdb.Trans(5000, 5000))
    )
    path = gds.with_name("child_met1.gds")
    layout.write(str(path))
    return str(path)


# --------------------------------------------------------------------------- #
# Both verbs name the role, the override and the absent conductor
# --------------------------------------------------------------------------- #


def test_wrong_index_role_is_named_for_both_verbs(tmp_path):
    """The issue's reproduction: one entry per report naming the role, the
    override pair and the conductor the layout never draws, with each verb's
    own spelling of the setting. The verdict, the pin count and the pin names
    are exactly those of clearing the role -- the names are still unread, as
    they were before the diagnostic existed."""
    moved, reference = _label_layers_fixture(tmp_path)

    lvs = _lvs(moved, reference, _WRONG_ROLE)
    extract = _extract(moved, _WRONG_ROLE)

    (lvs_entry,) = _dangling(lvs)
    (extract_entry,) = _dangling(extract)
    for token in (
        "label role 'metal1' to 67/10",
        "conductor 68/20 draws no shape under 'TOP'",
        "metal0 is 67/20 on this deck",
        "(issue #11715)",
    ):
        assert token in lvs_entry, token
        assert token in extract_entry, token
    assert lvs_entry.startswith("layout.label_layers re-points")
    assert extract_entry.startswith("--label-layer re-points")

    cleared = _lvs(moved, reference, {"metal1": None})
    assert lvs["status"] == cleared["status"] == "match"
    assert lvs["counts"] == cleared["counts"]
    assert _layout_named_nets(lvs) == _layout_named_nets(cleared)
    assert not {"A", "Y", "VPWR", "VGND"} & _layout_named_nets(lvs)


def test_the_wrong_override_no_longer_suppresses_the_cause(tmp_path):
    """The issue's table: with no override the top-cell notice fires; the
    wrong override used to silence it *and* say nothing, because the
    overridden layer joined the set the notice scans. It still silences the
    notice -- the text is now on a scanned layer -- but names itself."""
    moved, reference = _stream(tmp_path, other_text=True, child_text=False)

    (notice,) = _lvs(moved, reference, None)["warnings"]
    assert "no text on the deck's pin label layers" in notice

    report = _lvs(moved, reference, _WRONG_ROLE)
    assert not any(
        "no text on the deck's pin label layers" in warning
        for warning in report["warnings"]
    )
    (entry,) = _dangling(report)
    assert "label role 'metal1' to 67/10" in entry


def test_extract_cli_reports_the_cause(tmp_path, capsys):
    moved, _reference = _label_layers_fixture(tmp_path)

    capsys.readouterr()
    code = main(
        [
            "extract",
            moved,
            "--deck",
            "sky130",
            "-o",
            str(tmp_path / "out.spice"),
            "--label-layer",
            "metal1=67/10",
            "--format",
            "json",
        ]
    )
    out = json.loads(capsys.readouterr().out)

    assert code == 0
    assert out["label_layers"] == {"metal1": [67, 10]}
    (entry,) = _dangling(out)
    assert "conductor 68/20 draws no shape under 'TOP'" in entry


# --------------------------------------------------------------------------- #
# Quiet wherever the override can take effect, or none was given
# --------------------------------------------------------------------------- #


def test_conductor_drawn_only_in_a_sub_cell_is_quiet(tmp_path):
    """A conductor instanced below the top cell is part of the flat region
    the label binds to, so the override can take effect."""
    moved, reference = _label_layers_fixture(tmp_path)
    routed = _with_met1_in_a_child(Path(moved))

    assert _dangling(_lvs(routed, reference, _WRONG_ROLE)) == []
    assert _dangling(_extract(routed, _WRONG_ROLE)) == []


@pytest.mark.parametrize(
    "mapping",
    [
        None,
        {},
        {"metal1": None},
        {"metal0": [67, 10]},
        {"metal0": [67, 10], "metal1": None},
        {"well": None, "poly": [66, 5]},
    ],
)
def test_no_entry_for_a_drawn_role_a_cleared_role_or_no_override(tmp_path, mapping):
    """The right role, a role cleared with ``null``, a non-metal role and no
    override at all: nothing can dangle, so nothing is said."""
    moved, reference = _label_layers_fixture(tmp_path)

    assert _dangling(_lvs(moved, reference, mapping)) == []
    assert _dangling(_extract(moved, mapping)) == []


# --------------------------------------------------------------------------- #
# A report committed before the diagnostic still reruns clean
# --------------------------------------------------------------------------- #


def test_a_report_committed_before_the_diagnostic_reruns_clean(tmp_path):
    """A pre-#11715 report of this request is the fresh one minus the new
    entry; it reruns as ``match`` for both verbs while the embedded
    ``fresh`` report still shows the diagnostic. The canonical views drop the
    entry and nothing else."""
    moved, reference = _label_layers_fixture(tmp_path)
    lvs = _lvs(moved, reference, _WRONG_ROLE)
    extract = _extract(moved, _WRONG_ROLE)
    assert len(extract["warnings"]) > len(_dangling(extract))

    lvs_path = _write_report(
        tmp_path / "lvs.json", strip_dangling_label_override_warnings(lvs)
    )
    lvs_rerun = rerun_lvs_report(lvs_path, layout_path=moved, reference_path=reference)
    assert lvs_rerun["status"] == "match", lvs_rerun["drift"]
    assert _dangling(lvs_rerun["fresh"]) == _dangling(lvs)

    extract_path = tmp_path / "extract.json"
    extract_path.write_text(json.dumps(strip_dangling_label_override_warnings(extract)))
    extract_rerun = rerun_extract_report(str(extract_path))
    assert extract_rerun["status"] == "match", extract_rerun["drift"]
    assert _dangling(extract_rerun["fresh"]) == _dangling(extract)

    assert canonicalize(lvs, "lvs")["warnings"] == []
    assert (
        canonicalize(extract, "extract")["warnings"]
        == (strip_dangling_label_override_warnings(extract)["warnings"])
    )
    assert canonicalize(extract, "extract")["warnings"]


# --------------------------------------------------------------------------- #
# The helpers
# --------------------------------------------------------------------------- #


def test_conductor_is_drawn_mirrors_the_flat_region():
    """``True`` exactly when ``kdb.Region(top.begin_shapes_rec(...))`` would
    hold a polygon: not for an absent layer, not for text alone, not for a
    shape outside the analysed hierarchy."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    child = layout.create_cell("CHILD")
    orphan = layout.create_cell("ORPHAN")
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(0, 0)))

    assert conductor_is_drawn(layout, top, _MET1) is False
    met1 = layout.layer(*_MET1)
    child.shapes(met1).insert(kdb.Text("not metal", 0, 0))
    assert conductor_is_drawn(layout, top, _MET1) is False
    orphan.shapes(met1).insert(kdb.Box(0, 0, 1, 1))
    assert conductor_is_drawn(layout, top, _MET1) is False
    child.shapes(met1).insert(kdb.Box(0, 0, 1, 1))
    assert conductor_is_drawn(layout, top, _MET1) is True


def test_entries_follow_the_metal_index_and_skip_what_cannot_dangle():
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(67, 20)).insert(kdb.Box(0, 0, 1, 1))
    deck = get_extraction_deck("sky130")

    def entries(mapping):
        return dangling_label_override_warnings(layout, top, deck, mapping)

    assert entries(None) == []
    assert entries({}) == []
    assert entries({"metal0": (67, 10), "metal1": None, "well": None}) == []
    assert entries({"metalx": (67, 10), "metal7": (67, 10), "metal": (67, 10)}) == []

    two = entries({"metal2": (69, 5), "metal1": (67, 10), "well": (64, 5)})
    assert [entry.split("'")[1] for entry in two] == ["metal1", "metal2"]
    assert "'metal1' to 67/10" in two[0] and "conductor 68/20" in two[0]
    assert "'metal2' to 69/5" in two[1] and "conductor 69/20" in two[1]
    assert "--label-layer re-points" in two[0]
    assert all(is_dangling_label_override_warning(entry) for entry in two)
    assert not is_dangling_label_override_warning(
        "Top cell 'TOP' has no text on the deck's pin label layers."
    )
    assert not is_dangling_label_override_warning(None)


def test_strip_leaves_the_input_and_every_other_entry_alone():
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    (entry,) = dangling_label_override_warnings(
        layout, top, get_extraction_deck("sky130"), {"metal1": (67, 10)}
    )
    report = {"status": "match", "warnings": ["other", entry, 3, None]}

    assert strip_dangling_label_override_warnings(report) == {
        "status": "match",
        "warnings": ["other", 3, None],
    }
    assert report["warnings"] == ["other", entry, 3, None]
    untouched = {"warnings": ["other"]}
    assert strip_dangling_label_override_warnings(untouched) is untouched
    malformed = {"warnings": "not a list"}
    assert strip_dangling_label_override_warnings(malformed) is malformed
