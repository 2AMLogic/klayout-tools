"""``klt extract --probe`` on a FinFET deck (issue #10828).

``floating_gate_allowed`` excuses a floating gate whose whole reported bbox
lies in one declared box, so before declaring one a caller has to classify
each reported gate: a dummy, a device gate wired only through the
middle-of-line layers, or a real floating gate. ``klt erc`` reads the raw gate
layer, where one column of fingers across abutting rows is a single gate. The
connectivity itself (gate cut subtracted, ``LIG`` landing on the gate,
``LIG``/``LISD`` overlap conducting) exists only in the extractor ``klt lvs``
compares with, so the probe reads that model. These tests pin what it reports
for each class, and that the rows are the planar ones.

Split out of ``tests/test_asap7_finfet.py`` (at its 1627-line ratchet
ceiling) like the orphan-net and params-marker pins next door.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.extract import (
    ExtractError,
    extract_netlist_from_layout,
    run_extract,
)
from test_asap7_finfet import (
    ACTIVE,
    DBU,
    FIN,
    GATE,
    GATE_PIN,
    GCUT,
    LIG,
    LISD,
    M1,
    M1_PIN,
    NSEL,
    SDT,
    _Canvas,
    _draw_device,
    _write,
)

M2, V1 = (20, 0), (21, 0)
_ROW_KEYS = {"name", "layer", "x_um", "y_um", "found", "net", "cluster_id"}


def _probe(name: str, layer: str, x: int, y: int) -> dict:
    """One probe at a position given in database units."""
    return {"name": name, "layer": layer, "x": x * DBU, "y": y * DBU}


def _run(tmp_path, layout, probes, **kwargs) -> dict:
    return run_extract(
        _write(layout, tmp_path),
        "asap7",
        output=str(tmp_path / "o.spice"),
        probes=probes,
        **kwargs,
    )


def _by_name(report: dict) -> dict:
    return {entry["name"]: entry for entry in report["probes"]}


def _net(report: dict, entry: dict) -> dict:
    """The ``nets[]`` row of a found probe, by the ``net_id`` it reported."""
    (row,) = [net for net in report["nets"] if net["net_id"] == entry["cluster_id"]]
    return row


def _lig_wired_gate() -> kdb.Layout:
    """One nFET whose gate reaches its source only through the middle of
    line: ``LIG`` lands on the gate finger and overlaps the source's ``LISD``,
    with no ``V0`` and no metal on that path. The gate's ``G`` label is
    removed so the joined net has the one name ``S`` to compare."""
    layout = _draw_device(fins=2)
    top = layout.cell("TOP")
    top.shapes(layout.layer(*GATE_PIN)).clear()
    top.shapes(layout.layer(*LIG)).insert(kdb.Box(200, 20, 330, 90))
    return layout


def _two_row_column(*, upper_channel: bool = True) -> kdb.Layout:
    """Two rows of nFET whose gate fingers share one column, the way a cell
    draws them: the lower finger runs up into the row above and the upper
    finger down into the row below, so the raw ``7/0`` is one polygon and
    only the ``GCut`` across the row boundary separates the two conductors."""
    c = _Canvas(DBU)
    for k in range(11):
        c.box(FIN, 0, 40 + k * 108, 1000, 68 + k * 108)
    c.box(NSEL, 0, -300, 1000, 1400)
    for bottom, top in ((108, 324), (756, 972)):
        if not upper_channel and bottom == 756:
            continue
        c.box(ACTIVE, 184, bottom, 464, top)
        for left in (168, 384):
            c.box(SDT, left, bottom, left + 96, top)
            c.box(LISD, left, bottom, left + 96, top)
    c.box(GATE, 284, -20, 364, 800)
    c.box(GATE, 284, 700, 364, 1100)
    c.box(GCUT, 264, 640, 384, 700)
    return c.layout


def _with_dummy_gate(*, label: str | None = None) -> kdb.Layout:
    """The fixture nFET plus a gate strip over no active, unwired."""
    layout = _draw_device(fins=2)
    top = layout.cell("TOP")
    top.shapes(layout.layer(*GATE)).insert(kdb.Box(1000, 0, 1080, 500))
    if label is not None:
        top.shapes(layout.layer(*GATE_PIN)).insert(kdb.Text(label, 1010, 250))
    return layout


def test_probes_absent_reports_an_empty_array(tmp_path):
    assert _run(tmp_path, _draw_device(fins=2), [])["probes"] == []


def test_cli_flag_and_request_document_return_planar_probe_rows(tmp_path, capsys):
    path = _write(_lig_wired_gate(), tmp_path)
    output = tmp_path / "w.spice"
    gate = "name=gate,layer=poly,x=0.081,y=0.0375"
    source = "name=source,layer=metal0,x=0.054,y=-0.03125"

    capsys.readouterr()
    argv_code = main(
        [
            "extract",
            path,
            "--deck",
            "asap7",
            "-o",
            str(output),
            "--probe",
            gate,
            "--probe",
            source,
            "--format",
            "json",
        ]
    )
    argv_report = json.loads(capsys.readouterr().out)

    request_path = tmp_path / "extract.request.json"
    request_path.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": path,
                "deck": "asap7",
                "output": str(output),
                "probes": [
                    {"name": "gate", "layer": "poly", "x": 0.081, "y": 0.0375},
                    source,
                ],
            }
        )
    )
    request_code = main(["extract", str(request_path), "--format", "json"])
    request_report = json.loads(capsys.readouterr().out)

    assert argv_code == request_code == 0
    assert [entry["name"] for entry in argv_report["probes"]] == ["gate", "source"]
    for entry in argv_report["probes"]:
        assert set(entry) == _ROW_KEYS
    assert argv_report["probes"][0]["found"] is True
    assert argv_report["probes"][0]["net"] == "S"
    assert argv_report["probes"][1] == {
        "name": "source",
        "layer": "metal0",
        "x_um": 0.054,
        "y_um": -0.03125,
        "found": True,
        "net": "S",
        "cluster_id": argv_report["probes"][0]["cluster_id"],
    }
    argv_report.pop("timing"), request_report.pop("timing")
    assert request_report == argv_report

    rc = main(["extract", path, "--deck", "asap7", "-o", str(output), "--probe", gate])
    out = capsys.readouterr().out
    assert rc == 0
    assert "probe gate: poly (0.081, 0.0375) -> S" in out


def test_probes_without_a_results_list_still_extract(tmp_path):
    """The library entry point defaults ``probe_results`` to ``None``: rows
    are then simply not reported, and nothing fails."""
    path = _write(_draw_device(fins=2), tmp_path)
    extract_netlist_from_layout(
        path, "asap7", probes=[_probe("gate", "poly", 324, 150)]
    )


def test_unknown_probe_role_lists_the_decks_roles(tmp_path):
    """``LIG`` and ``LISD`` carry connectivity but are not roles: a probe
    addresses the gate (``poly``) or a metal they join."""
    with pytest.raises(ExtractError, match="deck has no layer role 'lig'") as excinfo:
        _run(tmp_path, _draw_device(fins=2), [_probe("x", "lig", 250, 50)])
    assert "available: well, poly, metal0, metal1" in str(excinfo.value)


def test_gate_wired_to_its_source_only_through_lig_and_lisd_is_that_net(tmp_path):
    """The finger probed over its channel and at its far end, and the
    source's M1 pad, are one net; the drain is another."""
    report = _run(
        tmp_path,
        _lig_wired_gate(),
        [
            _probe("gate", "poly", 324, 150),
            _probe("gate_end", "poly", 324, 440),
            _probe("source", "metal0", 216, -125),
            _probe("drain", "metal0", 432, 500),
        ],
    )
    probes = _by_name(report)
    assert probes["gate"]["found"] and probes["source"]["found"]
    assert probes["gate"]["net"] == probes["source"]["net"] == "S"
    assert probes["gate"]["cluster_id"] == probes["source"]["cluster_id"]
    assert probes["gate_end"]["cluster_id"] == probes["source"]["cluster_id"]
    assert probes["drain"]["net"] == "D"
    assert probes["drain"]["cluster_id"] != probes["source"]["cluster_id"]
    (device,) = report["devices"]
    assert device["nets"] == {"s": "S", "g": "S", "d": "D", "b": "vsubs"}


@pytest.mark.parametrize("labelled", [False, True])
def test_gate_with_a_channel_and_nothing_on_it_is_found_on_a_gate_only_net(
    tmp_path, labelled
):
    layout = _draw_device(fins=2)
    if not labelled:
        layout.cell("TOP").shapes(layout.layer(*GATE_PIN)).clear()
    report = _run(
        tmp_path,
        layout,
        [
            _probe("gate", "poly", 324, 150),
            _probe("source", "metal0", 216, -125),
        ],
    )
    gate, source = report["probes"]
    assert gate["found"] is True
    assert source["net"] == "S"
    assert gate["cluster_id"] != source["cluster_id"]
    net = _net(report, gate)
    assert net["name"] == gate["net"]
    if labelled:
        assert gate["net"] == "G"
    else:
        assert gate["net"].startswith("\\$")
    (device,) = report["devices"]
    assert device["nets"]["g"] == gate["net"]
    assert gate["net"] not in (
        device["nets"]["s"],
        device["nets"]["d"],
        device["nets"]["b"],
    )


def test_unwired_dummy_gate_without_a_channel_reads_like_empty_space(tmp_path):
    """A drawn dummy has no device terminal and no name, so the purge
    removes it: ``found: false`` is the same answer empty space gets, and
    cannot by itself separate a dummy from nothing drawn there."""
    report = _run(
        tmp_path,
        _with_dummy_gate(),
        [_probe("dummy", "poly", 1040, 250), _probe("empty", "poly", 1040, 600)],
    )
    assert report["probes"] == [
        {
            "name": "dummy",
            "layer": "poly",
            "x_um": 0.26,
            "y_um": 0.0625,
            "found": False,
            "net": None,
            "cluster_id": None,
        },
        {
            "name": "empty",
            "layer": "poly",
            "x_um": 0.26,
            "y_um": 0.15,
            "found": False,
            "net": None,
            "cluster_id": None,
        },
    ]


def test_labelled_dummy_gate_is_found_by_its_label(tmp_path):
    """A label keeps the dummy's net through the purge: the probe finds a
    named net with no device on it."""
    report = _run(
        tmp_path, _with_dummy_gate(label="DUM"), [_probe("dummy", "poly", 1040, 250)]
    )
    (dummy,) = report["probes"]
    assert dummy["found"] is True and dummy["net"] == "DUM"
    net = _net(report, dummy)
    assert net["name"] == "DUM" and net["device_count"] == 0


def test_fingers_one_column_shares_across_rows_are_two_nets(tmp_path):
    """``klt erc`` reports this column as one gate; the probe sees the
    ``GCut`` and finds one net per finger."""
    report = _run(
        tmp_path,
        _two_row_column(),
        [
            _probe("lower", "poly", 324, 500),
            _probe("lower_channel", "poly", 324, 200),
            _probe("upper", "poly", 324, 860),
            _probe("cut", "poly", 324, 670),
        ],
    )
    probes = _by_name(report)
    assert probes["lower"]["found"] and probes["upper"]["found"]
    assert probes["lower"]["cluster_id"] == probes["lower_channel"]["cluster_id"]
    assert probes["lower"]["cluster_id"] != probes["upper"]["cluster_id"]
    assert probes["cut"]["found"] is False
    assert {device["nets"]["g"] for device in report["devices"]} == {
        probes["lower"]["net"],
        probes["upper"]["net"],
    }


def test_finger_of_the_column_whose_row_draws_no_channel_is_not_found(tmp_path):
    report = _run(
        tmp_path,
        _two_row_column(upper_channel=False),
        [_probe("lower", "poly", 324, 500), _probe("upper", "poly", 324, 860)],
    )
    probes = _by_name(report)
    assert probes["lower"]["found"] is True
    assert probes["upper"]["found"] is False
    assert probes["upper"]["net"] is probes["upper"]["cluster_id"] is None


def test_well_and_metal_roles_address_the_decks_own_conductors(tmp_path):
    """The n-well behind ``well``, and a drain carried from ``M1`` to ``M2``
    through ``V1`` behind ``metal0`` and ``metal1``."""
    layout = _draw_device(polarity="p", fins=2)
    top = layout.cell("TOP")
    top.shapes(layout.layer(*V1)).insert(kdb.Box(410, 600, 454, 644))
    top.shapes(layout.layer(*M2)).insert(kdb.Box(400, 620, 464, 700))
    report = _run(
        tmp_path,
        layout,
        [
            _probe("well", "well", 600, 200),
            _probe("drain_m1", "metal0", 432, 500),
            _probe("drain_m2", "metal1", 432, 660),
            _probe("gate", "poly", 324, 150),
        ],
        parasitics=True,
    )
    probes = _by_name(report)
    assert probes["well"]["net"] == "VB"
    assert probes["drain_m1"]["net"] == probes["drain_m2"]["net"] == "D"
    assert probes["drain_m1"]["cluster_id"] == probes["drain_m2"]["cluster_id"]
    assert probes["gate"]["net"] == "G"


def test_a_role_also_answers_for_the_layers_connected_to_its_conductor(tmp_path):
    """What ``docs/cli/extract.md`` warns about: ``LIG`` behind ``poly`` (also
    where it crosses a ``GCut``), N-diffusion behind ``well`` and a ``V0``
    with no ``M1`` behind ``metal0``, and a match 1 dbu outside a finger."""
    layout = _draw_device(fins=2)
    top = layout.cell("TOP")
    top.shapes(layout.layer(*LIG)).insert(kdb.Box(0, 20, 230, 90))
    top.shapes(layout.layer(*LIG)).insert(kdb.Box(0, 20, 40, 900))
    top.shapes(layout.layer(*GCUT)).insert(kdb.Box(0, 600, 120, 700))
    top.shapes(layout.layer(*M1)).clear()
    top.shapes(layout.layer(*M1_PIN)).clear()
    report = _run(
        tmp_path,
        layout,
        [
            _probe("lig", "poly", 20, 800),
            _probe("lig_in_cut", "poly", 20, 650),
            _probe("diffusion", "well", 216, 150),
            _probe("via", "metal0", 216, -125),
            _probe("one_dbu_out", "poly", 365, 150),
            _probe("two_dbu_out", "poly", 366, 150),
        ],
    )
    probes = _by_name(report)
    source = report["devices"][0]["nets"]["s"]
    for name in ("lig", "lig_in_cut", "diffusion", "via"):
        assert probes[name]["net"] == source, name
    assert probes["one_dbu_out"]["found"] is True
    assert probes["two_dbu_out"]["found"] is False


@pytest.mark.parametrize(
    ("kwargs", "flag"),
    [
        ({"critical_nets": ["probe:gate"]}, "--critical-net"),
        ({"parasitics_nets": ["probe:gate"]}, "--parasitics-net"),
        ({"critical_nets": ["S"]}, "--critical-net"),
        ({"mom_net": "S"}, "--mom-net"),
        ({"top_cell_pins_only": True}, "--top-cell-pins"),
        ({"label_scope": "top"}, "--label-scope"),
    ],
)
def test_other_finfet_refusals_still_name_their_option_beside_a_probe(
    tmp_path, kwargs, flag
):
    """``--probe`` is the one refusal lifted; every planar-only option
    around it still fails the run, naming itself and not ``--probe``."""
    with pytest.raises(ExtractError, match="FinFET extraction deck") as excinfo:
        _run(
            tmp_path,
            _draw_device(fins=2),
            [_probe("gate", "poly", 324, 150)],
            parasitics=True,
            **kwargs,
        )
    assert f"{flag} is not supported" in str(excinfo.value)
    assert "--probe" not in str(excinfo.value)


def test_cli_probe_with_a_still_refused_option_exits_one(tmp_path, capsys):
    path = _write(_draw_device(fins=2), tmp_path)
    capsys.readouterr()
    rc = main(
        [
            "extract",
            path,
            "--deck",
            "asap7",
            "-o",
            str(tmp_path / "o.spice"),
            "--parasitics",
            "--probe",
            "name=gate,layer=poly,x=0.081,y=0.0375",
            "--critical-net",
            "probe:gate",
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert "--critical-net" in json.loads(captured.err)["error"]["message"]
