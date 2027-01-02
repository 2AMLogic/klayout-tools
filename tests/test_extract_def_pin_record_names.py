"""``klt extract --def-pins`` on a DEF record named differently from its net
(issue #12590).

``- out + NET u.out`` used to declare only ``u.out``, so the pad a DEF->GDS
merge labels ``out`` was kept internal and the port vanished from the
``.SUBCKT``. Both names are now spellings of the one declaration. Lives apart
from ``test_extract.py`` to respect the file-size ratchet.
"""

from __future__ import annotations

import json

import pytest

import def_pin_record_support as support
from klayout_tools.cli import main
from klayout_tools.extract import rerun_extract_report, run_extract
from klayout_tools.place_and_route import def_pin_names

_BOTH = (support.IN_RECORD, support.OUT_RECORD)


@pytest.fixture
def tmp_path(tmp_path):
    """Seed a ``.git`` marker like ``test_extract.py``'s own override (issue
    #2659), so a report records a layout path ``--rerun`` can locate."""
    (tmp_path / ".git").mkdir()
    return tmp_path


_UNMATCHED = "matched no promoted net's label set"
_KEPT_INTERNAL = "kept 1 net(s) internal"


def _extract(
    tmp_path, records=_BOTH, *, def_net_names=True, abstract=True, **layout
) -> dict:
    gds = support.write_layout(tmp_path / "top.gds", **layout)
    declared = def_pin_names(support.write_def(tmp_path / "top.def", *records))
    report = run_extract(
        gds,
        "sg13g2",
        output=str(tmp_path / "top.spice"),
        abstract_cell_patterns=("BUF",) if abstract else (),
        def_net_names=def_net_names,
        def_pins=declared,
    )
    report["_subckt"] = next(
        line
        for line in (tmp_path / "top.spice").read_text().splitlines()
        if line.startswith(".SUBCKT top")
    )
    return report


def _pins(report: dict) -> dict[str, bool]:
    return {net["name"]: net["pin"] for net in report["nets"]}


@pytest.mark.parametrize("def_net_names", [True, False])
def test_pad_labelled_with_the_record_name_is_promoted(tmp_path, def_net_names):
    """The reported case: the pad carries ``out``, the DEF says ``- out + NET
    u.out``. Both ports reach the ``.SUBCKT`` with or without
    ``--def-net-names``, and nothing reports ``u.out`` as missing."""
    report = _extract(tmp_path, def_net_names=def_net_names)

    assert _pins(report) == {"in": True, "out": True}
    assert report["_subckt"] == ".SUBCKT top in out"
    assert report["pin_count"] == 2
    assert report["def_pins"] == ["in", "u.out"]
    assert report["def_pin_promotion"] == {
        "declared": 2,
        "promoted": 2,
        "unmatched": [],
        "findings": [],
        "pin_names": {"u.out": ["out"]},
    }
    assert not [w for w in report["warnings"] if "u.out" in w or _UNMATCHED in w]


def test_same_name_record_reports_exactly_what_it_did_before(tmp_path):
    """A record whose two names agree adds no field to the block."""
    report = _extract(tmp_path, (support.IN_RECORD, support.SAME_NAME_OUT_RECORD))

    assert report["_subckt"] == ".SUBCKT top in out"
    assert report["def_pin_promotion"] == {
        "declared": 2,
        "promoted": 2,
        "unmatched": [],
        "findings": [],
    }


@pytest.mark.parametrize(
    "layout",
    [
        pytest.param({"out_labels": ("u.out",)}, id="net-name-label"),
        pytest.param({"out_property": "u.out"}, id="def-net-name-property"),
    ],
)
def test_net_name_spelling_still_promotes(tmp_path, layout):
    """The spelling that always worked: the pad labelled by its net name, or
    named by the DEF net-name property under ``--def-net-names``."""
    report = _extract(tmp_path, **layout)

    assert report["_subckt"] == ".SUBCKT top in u_out"
    assert report["def_pin_promotion"]["promoted"] == 2
    assert report["def_pin_promotion"]["unmatched"] == []


def test_both_spellings_on_one_conductor_count_once(tmp_path):
    report = _extract(tmp_path, out_labels=("out", "u.out"), def_net_names=False)

    assert _pins(report) == {"in": True, "out|u_out": True}
    assert report["pin_count"] == 2
    assert report["def_pin_promotion"]["declared"] == 2
    assert report["def_pin_promotion"]["promoted"] == 2
    assert report["def_pin_promotion"]["unmatched"] == []


def test_record_name_matches_as_one_component_of_a_joined_label(tmp_path):
    report = _extract(tmp_path, out_labels=("out", "probe"), def_net_names=False)

    assert _pins(report) == {"in": True, "out|probe": True}
    assert report["def_pin_promotion"]["promoted"] == 2


def test_undeclared_net_stays_internal(tmp_path):
    """A labelled net that is no spelling of any record is still demoted."""
    report = _extract(tmp_path, stray_pads={"spare": 4000})

    assert report["_subckt"] == ".SUBCKT top in out"
    assert report["pin_count"] == 2
    assert [w for w in report["warnings"] if _KEPT_INTERNAL in w and "(spare)" in w]


def test_missing_port_counts_one_miss_and_names_its_record(tmp_path):
    """The control: a third record with no geometry at all. The miss is
    counted once, under the net name ``unmatched`` has always listed, and
    ``pin_names`` gives the record name beside it."""
    report = _extract(
        tmp_path,
        (support.IN_RECORD, support.SAME_NAME_OUT_RECORD, support.EXTRA_RECORD),
    )

    assert report["_subckt"] == ".SUBCKT top in out"
    assert report["def_pin_promotion"] == {
        "declared": 3,
        "promoted": 2,
        "unmatched": ["u.extra"],
        "findings": [],
        "pin_names": {"u.extra": ["extra"]},
    }
    unmatched = [w for w in report["warnings"] if _UNMATCHED in w]
    assert len(unmatched) == 1
    assert unmatched[0].endswith("in the layout: u.extra (pin extra)")


def test_spellings_on_two_disconnected_nets_are_reported_as_one_duplicate(tmp_path):
    """``out`` on the port's pad and ``u.out`` on a pad touching nothing: both
    stay pins (issue #2000) and the warning names the one declaration."""
    report = _extract(tmp_path, stray_pads={"u.out": 4000}, def_net_names=False)

    assert _pins(report) == {"in": True, "out": True, "u_out": True}
    assert report["def_pin_promotion"]["promoted"] == 2
    duplicates = [w for w in report["warnings"] if "2+ physically disconnected" in w]
    assert len(duplicates) == 1
    assert "in the layout: u.out -- " in duplicates[0]


def test_rerun_replays_the_record_names(tmp_path):
    """``def_pins`` echoes net names only; the rerun reads the record names
    back from the block, so the port does not drift to internal. Run without
    ``--abstract-cells``, which a rerun does not replay: the buffer's own pin
    label then joins the pad's, and ``Y|out`` is the port."""
    report = _extract(tmp_path, abstract=False, def_net_names=False)
    del report["_subckt"]
    assert _pins(report) == {"A|in": True, "Y|out": True}
    report_path = tmp_path / "top.extract.json"
    report_path.write_text(json.dumps(report))

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["def_pin_promotion"] == report["def_pin_promotion"]

    # The field is what carries them: the same report without it replays the
    # net names alone and loses the port.
    del report["def_pin_promotion"]["pin_names"]
    report_path.write_text(json.dumps(report))
    drifted = {
        entry["field"] for entry in rerun_extract_report(str(report_path))["drift"]
    }
    assert "def_pin_promotion.promoted" in drifted


def test_cli_def_pins_flag_reads_the_record_names(tmp_path, monkeypatch, capsys):
    """``klt extract --def-pins`` end to end, as the issue ran it."""
    support.write_layout(tmp_path / "top.gds")
    support.write_def(tmp_path / "top.def", *_BOTH)
    monkeypatch.chdir(tmp_path)

    code = main(
        [
            "extract",
            "top.gds",
            "--deck",
            "sg13g2",
            "--abstract-cells",
            "BUF",
            "--def-net-names",
            "--def-pins",
            "top.def",
            "-o",
            "top.spice",
            "--format",
            "json",
        ]
    )
    report = json.loads(capsys.readouterr().out)

    assert code == 0
    assert report["def_pin_promotion"]["promoted"] == 2
    assert report["def_pin_promotion"]["pin_names"] == {"u.out": ["out"]}
    assert ".SUBCKT top in out\n" in (tmp_path / "top.spice").read_text()
