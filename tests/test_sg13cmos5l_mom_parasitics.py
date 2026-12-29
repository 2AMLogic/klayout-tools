"""``klt extract --parasitics`` on recognised MoM capacitor geometry (issue
#11794): the default keeps the device's own metal in the interconnect RC and
says so; ``--parasitics-exclude-mom-cap-metal`` leaves it out."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools.cli import main
from klayout_tools.decks import sg13cmos5l
from klayout_tools.extract import ExtractError, rerun_extract_report, run_extract
from klayout_tools.extract_parasitics_mom_cap import attach_mom_cap_metal
from klayout_tools.extract_report_canonicalize import (
    _canonicalize_extract_report_for_rerun_diff,
)
from test_sg13cmos5l_deck import (
    _box_um,
    _make_sg13cmos5l_mom_finger_stack_layout,
)
from test_sg13g2_deck import _make_sg13g2_mom_finger_stack_layout

_EXCLUDE_FLAG = "--parasitics-exclude-mom-cap-metal"
_CLASSES = [("cap_cmomi", (99, 39)), ("cap_cmomf", (99, 40))]
_VIA_LAYERS = [(19, 0), (29, 0), (49, 0)]  # Via1..Via3
_NETS = ["MINUS_NET", "PLUS_NET"]

#: The aligned four-level stack's per-terminal ground C by level (fF) with the
#: device's metal included -- no level shields another.
_ALIGNED_C_FF = {
    "metal0": 0.775446,
    "metal1": 0.655248,
    "metal2": 0.553418,
    "metal3": 0.674360,
}


def _stacked_layout(
    marker: tuple[int, int], *, coupled: bool = False, ports: bool = True
) -> kdb.Layout:
    """The finger-stack fixture on Metal1..Metal4 with one via per terminal on
    each via layer, so each terminal's aligned fingers are one net across all
    four levels. ``coupled`` moves the Metal2 MINUS tooth onto the PLUS bar."""
    layout = _make_sg13cmos5l_mom_finger_stack_layout(
        marker=marker, levels=(1, 2, 3, 4)
    )
    top = layout.cell("TOP")
    for via in _VIA_LAYERS:
        for x, y in ((0.8, 0.5), (6.8, 2.3)):
            top.shapes(layout.layer(*via)).insert(_box_um(x, y, x + 0.19, y + 0.19))
    if coupled:
        metal2 = top.shapes(layout.layer(10, 0))
        (tooth,) = [s for s in metal2.each() if s.box == _box_um(5, 1.2, 5.4, 2.2)]
        tooth.delete()
        metal2.insert(_box_um(5, 0.8, 5.4, 1.8))
    if not ports:  # keep the net labels, drop the two port polygons
        pins = top.shapes(layout.layer(50, 2))
        for shape in [s for s in pins.each() if not s.is_text()]:
            shape.delete()
    return layout


def _extract(
    tmp_path: Path, layout: kdb.Layout, name: str = "case", **options: object
) -> dict:
    path = tmp_path / f"{name}.gds"
    layout.write(str(path))
    options.setdefault("parasitics", True)
    return run_extract(
        str(path), "sg13cmos5l", output=str(tmp_path / f"{name}.spice"), **options
    )


def _nets(report: dict) -> dict[str, dict]:
    return {entry["net"]: entry for entry in report["parasitics"]["nets"]}


def _cards(report: dict, prefix: str) -> dict[str, float]:
    """``{element name: value}`` for the SPICE cards starting with ``prefix``."""
    lines = Path(report["netlist_path"]).read_text().splitlines()
    return {
        line.split()[0]: float(line.split()[-1])
        for line in lines
        if line.startswith(prefix)
    }


def _assert_spice_matches_json(report: dict) -> None:
    nets = _nets(report)
    capacitors = _cards(report, "C")
    resistors = _cards(report, "R")
    for name, entry in nets.items():
        # In fF: `approx`'s default absolute tolerance (1e-12) would accept a
        # zero-valued capacitor written in farads.
        assert capacitors[f"C{name}"] * 1e15 == pytest.approx(
            entry["capacitance_ff"], abs=1e-6
        )
        assert resistors[f"R{name}_t0"] == pytest.approx(entry["resistance_ohm"])


def _mom_warnings(report: dict) -> list[str]:
    return [w for w in report["warnings"] if "recognised MoM capacitors" in w]


def _lead_only_rc() -> tuple[float, float]:
    """Independent R/C of one terminal's Metal4 lead outside the marker: a
    2um x 0.4um strip, so 5 squares, 0.8um^2 and 4.8um of perimeter."""
    metal4 = sg13cmos5l.PARASITICS.metals[3]
    return (
        metal4.sheet_res_ohm_sq * 5,
        0.8 * metal4.cap_area_ff_um2 + 4.8 * metal4.cap_perim_ff_um,
    )


@pytest.mark.parametrize("name, marker", _CLASSES)
def test_included_metal_is_disclosed_and_values_are_unchanged(
    tmp_path: Path, name: str, marker: tuple[int, int]
):
    report = _extract(tmp_path, _stacked_layout(marker))

    assert report["device_counts"] == {name: 1}
    nets = _nets(report)
    for entry in (nets[net] for net in _NETS):
        by_layer = {row["layer"]: row["capacitance_ff"] for row in entry["by_layer"]}
        assert by_layer == pytest.approx(_ALIGNED_C_FF)
        assert entry["capacitance_ff"] == pytest.approx(2.658472)
        assert entry["resistance_ohm"] == pytest.approx(8.03)
    assert report["parasitics"]["total_coupling_capacitance_ff"] == 0.0
    _assert_spice_matches_json(report)

    disclosure = report["parasitics"]["mom_capacitor_metal"]
    assert disclosure["treatment"] == "included"
    assert disclosure["device_counts"] == {name: 1}
    assert [n["net"] for n in disclosure["nets"]] == _NETS
    assert [n["net_id"] for n in disclosure["nets"]] == [
        nets[net]["net_id"] for net in _NETS
    ]
    (warning,) = _mom_warnings(report)
    for phrase in (
        name,
        "no inter-layer shielding",
        "series R",
        "coupling between the two terminals",
        "overlap with the device model",
        "approximations",
        _EXCLUDE_FLAG,
    ):
        assert phrase in warning


@pytest.mark.parametrize("name, marker", _CLASSES)
def test_exclusion_keeps_only_the_routing_beyond_the_marker(
    tmp_path: Path, name: str, marker: tuple[int, int]
):
    included = _extract(tmp_path, _stacked_layout(marker), "included")
    report = _extract(
        tmp_path, _stacked_layout(marker), parasitics_exclude_mom_cap_metal=True
    )

    # The device card -- class, terminals, stack range -- is untouched.
    assert report["device_counts"] == {name: 1}
    assert report["devices"] == included["devices"]
    assert (report["devices"][0]["params"]["mmin"]) == 1
    assert (report["devices"][0]["params"]["mmax"]) == 4

    r_ohm, c_ff = _lead_only_rc()
    for entry in (_nets(report)[net] for net in _NETS):
        assert [row["layer"] for row in entry["by_layer"]] == ["metal3"]
        assert entry["resistance_ohm"] == pytest.approx(r_ohm, abs=1e-4)
        assert entry["capacitance_ff"] == pytest.approx(c_ff, abs=1e-6)
        # The cut inventory is not an RC term: it still lists every via.
        assert entry["cut_landings"] == _nets(included)[entry["net"]]["cut_landings"]
    _assert_spice_matches_json(report)
    assert report["parasitics"]["mom_capacitor_metal"]["treatment"] == "excluded"
    assert _mom_warnings(report) == []
    assert report["parasitics"]["integrity"]["nets_with_findings"] == 0


@pytest.mark.parametrize("name, marker", _CLASSES)
def test_in_marker_terminal_coupling_is_disclosed_then_excluded(
    tmp_path: Path, name: str, marker: tuple[int, int]
):
    layout = _stacked_layout(marker, coupled=True)
    included = _extract(tmp_path, layout, "included")

    assert included["device_counts"] == {name: 1}
    parasitics = included["parasitics"]
    assert parasitics["total_coupling_capacitance_ff"] == pytest.approx(0.032268)
    (card_f,) = _cards(included, "Ccc_").values()
    assert card_f * 1e15 == pytest.approx(0.032268, abs=1e-6)
    assert parasitics["mom_capacitor_metal"]["treatment"] == "included"
    assert len(_mom_warnings(included)) == 1

    excluded = _extract(tmp_path, layout, parasitics_exclude_mom_cap_metal=True)
    assert excluded["device_counts"] == {name: 1}
    assert excluded["parasitics"]["total_coupling_capacitance_ff"] == 0.0
    assert _cards(excluded, "Ccc_") == {}
    _assert_spice_matches_json(excluded)


@pytest.mark.parametrize("exclude", [False, True])
@pytest.mark.parametrize("name, marker", _CLASSES)
@pytest.mark.parametrize("control", ["unmarked", "unrecognised"])
def test_controls_keep_ordinary_interconnect_extraction(
    tmp_path: Path,
    control: str,
    name: str,
    marker: tuple[int, int],
    exclude: bool,
):
    layout = _stacked_layout(marker, ports=control != "unrecognised")
    if control == "unmarked":
        layout.clear_layer(layout.layer(*marker))
    report = _extract(tmp_path, layout, parasitics_exclude_mom_cap_metal=exclude)

    assert report["device_counts"] == {}
    nets = _nets(report)
    for entry in (nets[net] for net in _NETS):
        by_layer = {row["layer"]: row["capacitance_ff"] for row in entry["by_layer"]}
        assert by_layer == pytest.approx(_ALIGNED_C_FF)
        assert entry["capacitance_ff"] == pytest.approx(2.658472)
    # An exclusion request is recorded even with nothing to exclude, so that
    # `--check --rerun` replays it.
    assert report["parasitics"]["mom_capacitor_metal"] == (
        {"treatment": "excluded", "device_counts": {}, "nets": []} if exclude else None
    )
    assert _mom_warnings(report) == []
    if control == "unrecognised":
        assert any("found 0" in warning for warning in report["warnings"])


@pytest.mark.parametrize("name, marker", _CLASSES)
def test_no_disclosure_without_parasitics(
    tmp_path: Path, name: str, marker: tuple[int, int]
):
    report = _extract(tmp_path, _stacked_layout(marker), parasitics=False)

    assert report["device_counts"] == {name: 1}
    assert report["parasitics"] is None
    assert _mom_warnings(report) == []


def test_exclusion_is_limited_to_the_stack_and_the_terminal_nets(tmp_path: Path):
    """A Metal2..Metal3 capacitor with a Metal4 route of another net across it:
    the route keeps its own R and ground C; its coupling to the excluded
    fingers goes with them (the documented approximation)."""
    layout = _make_sg13cmos5l_mom_finger_stack_layout(
        marker=(99, 40), levels=(2, 3), port_level=3
    )
    top = layout.cell("TOP")
    top.shapes(layout.layer(50, 0)).insert(_box_um(-4, 1.2, 12, 1.6))
    top.shapes(layout.layer(50, 2)).insert(kdb.Text("FLYOVER", kdb.Trans(11000, 1400)))

    included = _extract(tmp_path, layout, "included")
    excluded = _extract(tmp_path, layout, parasitics_exclude_mom_cap_metal=True)

    before, after = _nets(included)["FLYOVER"], _nets(excluded)["FLYOVER"]
    assert after["resistance_ohm"] == before["resistance_ohm"]
    assert after["capacitance_ff"] > before["capacitance_ff"]
    assert included["parasitics"]["total_coupling_capacitance_ff"] > 0.0
    assert excluded["parasitics"]["total_coupling_capacitance_ff"] == 0.0
    disclosed = excluded["parasitics"]["mom_capacitor_metal"]["nets"]
    assert [n["net"] for n in disclosed] == _NETS


def test_exclusion_keeps_terminal_metal_above_the_finger_stack(tmp_path: Path):
    """A Metal4 strap of a *terminal* net over a Metal2..Metal3 capacitor is
    routing, not the device's own metal."""
    layout = _make_sg13cmos5l_mom_finger_stack_layout(
        marker=(99, 40), levels=(2, 3), port_level=3
    )
    top = layout.cell("TOP")
    # It leaves the marker, so it is not measured as a finger level.
    top.shapes(layout.layer(50, 0)).insert(_box_um(-2, 0.4, 7.5, 0.8))
    top.shapes(layout.layer(49, 0)).insert(_box_um(0.8, 0.5, 0.99, 0.69))

    included = _extract(tmp_path, layout, "included")
    excluded = _extract(tmp_path, layout, parasitics_exclude_mom_cap_metal=True)

    def metal4(report: dict) -> dict:
        (row,) = [
            r for r in _nets(report)["PLUS_NET"]["by_layer"] if r["layer"] == "metal3"
        ]
        return row

    assert excluded["devices"][0]["params"]["mmax"] == 3
    assert metal4(excluded)["resistance_ohm"] == metal4(included)["resistance_ohm"]
    assert metal4(excluded)["capacitance_ff"] >= metal4(included)["capacitance_ff"]


def test_exclusion_applies_to_every_instance_of_a_repeated_cell(tmp_path: Path):
    layout = _stacked_layout((99, 40))
    child = layout.cell("TOP")
    parent = layout.create_cell("PARENT")
    for offset in (kdb.Vector(0, 0), kdb.Vector(30000, 20000)):
        parent.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(offset)))

    report = _extract(tmp_path, layout, parasitics_exclude_mom_cap_metal=True)

    assert report["device_counts"] == {"cap_cmomf": 2}
    entries = report["parasitics"]["nets"]
    r_ohm, c_ff = _lead_only_rc()
    assert [e["resistance_ohm"] for e in entries] == pytest.approx(
        [r_ohm] * 4, abs=1e-4
    )
    assert [e["capacitance_ff"] for e in entries] == pytest.approx([c_ff] * 4, abs=1e-6)
    disclosure = report["parasitics"]["mom_capacitor_metal"]
    assert disclosure["device_counts"] == {"cap_cmomf": 2}
    assert {n["net_id"] for n in disclosure["nets"]} == {e["net_id"] for e in entries}


def test_sg13g2_mom_capacitors_share_the_treatment(tmp_path: Path):
    path = tmp_path / "g2.gds"
    _make_sg13g2_mom_finger_stack_layout(marker=(99, 39), levels=(1, 2, 3)).write(
        str(path)
    )
    included, excluded = (
        run_extract(
            str(path),
            "sg13g2",
            parasitics=True,
            parasitics_exclude_mom_cap_metal=exclude,
            output=str(tmp_path / f"g2-{exclude}.spice"),
        )
        for exclude in (False, True)
    )

    assert included["parasitics"]["mom_capacitor_metal"]["treatment"] == "included"
    assert excluded["parasitics"]["mom_capacitor_metal"]["treatment"] == "excluded"
    assert (
        excluded["parasitics"]["total_capacitance_ff"]
        < included["parasitics"]["total_capacitance_ff"]
    )


@pytest.mark.parametrize(
    "options, message",
    [
        ({"parasitics": False}, "requires --parasitics"),
        ({"mom_net": "PLUS_NET"}, "--mom-net"),
        ({"resistance_graph": True}, "--resistance-graph"),
    ],
)
def test_exclusion_refuses_options_it_cannot_honour(
    tmp_path: Path, options: dict, message: str
):
    with pytest.raises(ExtractError, match=message):
        _extract(
            tmp_path,
            _stacked_layout((99, 40)),
            parasitics_exclude_mom_cap_metal=True,
            **options,
        )


@pytest.mark.parametrize("form", ["argv", "request"])
def test_cli_flag_and_request_field(tmp_path: Path, form: str, capsys):
    path = tmp_path / "cli.gds"
    _stacked_layout((99, 40)).write(str(path))
    output = str(tmp_path / "cli.spice")
    if form == "argv":
        argv = ["extract", str(path), "--deck", "sg13cmos5l", "-o", output]
        argv += ["--parasitics", _EXCLUDE_FLAG, "--format", "json"]
    else:
        request = {
            "file": str(path),
            "deck": "sg13cmos5l",
            "output": output,
            "parasitics": True,
            "parasitics_exclude_mom_cap_metal": True,
        }
        argv = ["extract", json.dumps(request), "--format", "json"]

    assert main(argv) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["parasitics"]["mom_capacitor_metal"]["treatment"] == "excluded"


def test_rerun_replays_the_exclusion_with_a_coefficient_file(tmp_path: Path):
    """A ``--parasitics-file`` report is the one ``--check --rerun`` replays with
    ``--parasitics``; it must replay the exclusion too, or it reads as drift."""
    # Inside a checkout, so the report records repo-relative paths to replay.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    coefficients = write_file(tmp_path, curated_document("sg13cmos5l"))
    report = _extract(
        tmp_path,
        _stacked_layout((99, 40)),
        parasitics_file=str(coefficients),
        parasitics_exclude_mom_cap_metal=True,
    )
    assert report["parasitics"]["mom_capacitor_metal"]["treatment"] == "excluded"
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))

    assert rerun_extract_report(str(committed))["status"] == "match"


def test_warning_counts_nets_without_naming_them(tmp_path: Path):
    layout = _stacked_layout((99, 40))
    child = layout.cell("TOP")
    parent = layout.create_cell("PARENT")
    for index in range(4):
        offset = kdb.Vector(30000 * index, 0)
        parent.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(offset)))
    layout.flatten(parent.cell_index(), -1, True)
    for shape in [s for s in parent.shapes(layout.layer(50, 2)).each() if s.is_text()]:
        shape.delete()  # unlabelled terminals: eight anonymous nets

    report = _extract(tmp_path, layout)

    assert len(report["parasitics"]["mom_capacitor_metal"]["nets"]) == 8
    (warning,) = _mom_warnings(report)
    assert "8 net(s)" in warning
    assert "$" not in warning  # no build-dependent anonymous net numbers


def test_rerun_comparison_ignores_anonymous_net_numbering():
    def report(first: str, second: str) -> dict:
        nets = [{"net": name, "net_id": i} for i, name in enumerate((first, second))]
        block = {
            "treatment": "included",
            "device_counts": {"cap_cmomf": 1},
            "nets": sorted_by_name(nets),
        }
        parasitics = {"mom_capacitor_metal": block}
        warnings: list[str] = []
        attach_mom_cap_metal(parasitics, warnings, exclude=False)
        assert len(warnings) == 1
        return {
            "nets": [
                {"name": name, "pin": False, "device_count": 1}
                for name in (first, second)
            ],
            "devices": [
                {"name": "$1", "class": "cap_cmomf", "nets": {"a": first, "b": second}}
            ],
            "parasitics": parasitics,
            "warnings": warnings,
        }

    def sorted_by_name(nets: list[dict]) -> list[dict]:
        return sorted(nets, key=lambda entry: entry["net"])

    # The same two terminals, numbered in opposite orders by two builds.
    assert _canonicalize_extract_report_for_rerun_diff(
        report("\\$1", "\\$2")
    ) == _canonicalize_extract_report_for_rerun_diff(report("\\$2", "\\$1"))
