"""A user-supplied parasitic coefficient file: ``--parasitics-file`` on
``klt extract`` (issue #11236), and the loader behind it.

Every expected R and C below is hand-computed from the fixture file's own
numbers with the first-order model ``docs/cli/extract.md`` documents: a
conductor's series R is its square count times ``sheet_res_ohm_sq``, its
ground C is area x ``cap_area_ff_um2`` + perimeter x ``cap_perim_ff_um``
(minus the overlapped area when another net's conductor sits over it), an
adjacent-level overlap couples at ``metal_overlaps[i]`` fF/um^2, a lateral
(sidewall) pair couples at facing-edge length x ``metal_sidewalls[i]``, and
the terminal-aware resistance graph prices each inter-level landing at its
cut's ``nominal_ohm``.

The fixtures live in ``tests/helpers/parasitics_file_fixtures.py`; the
loader's validation is in ``tests/test_parasitics_file_schema.py``, the CLI
surface in ``tests/test_parasitics_file_cli.py`` and the ``klt pex`` half in
``tests/test_parasitics_file_pex.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.parasitics_file_fixtures import (
    document,
    make_wiring_layout,
    nets,
    run_wiring,
    sky130_document,
    write_file,
)
from klayout_tools.extract import check_extract_report, run_extract
from test_extract import (
    _make_inverter_layout,
    _make_lateral_coupling_layout,
    _make_two_level_series_layout,
    _write_gds,
)

# --------------------------------------------------------------------------- #
# A deck-less run: the file is the deck, and its numbers are the result
# --------------------------------------------------------------------------- #


def test_deckless_file_gives_the_rc_its_numbers_imply(tmp_path):
    """On a wiring layout with invented layer numbers, a file with no
    ``--deck`` gives the ground C, series R, overlap C and (with
    ``--critical-net``) sidewall C its numbers imply."""
    report = run_wiring(tmp_path, document(), critical_nets=["VIC"])
    assert report["deck"] is None
    assert report["device_count"] == 0
    # A wiring-only file declares no active layer for diffusion.
    assert report["parasitics"]["conductors_without_capacitance_coefficient"] == []
    by_net = nets(report)

    # S: metal0 4/0.17 squares x 1.0 ohm/sq, metal1 2/0.17 x 0.5.
    assert by_net["S"]["resistance_ohm"] == pytest.approx(
        1.0 * 4000 / 170 + 0.5 * 2000 / 170, rel=1e-5
    )
    # B claims 1 x 0.17 um^2 of S's metal0: that area term moves to the
    # coupling capacitor, the fringe term is untouched.
    s_cap = (4 * 0.17 - 1 * 0.17) * 0.05 + 2 * (4 + 0.17) * 0.04
    s_cap += 2 * 0.17 * 0.03 + 2 * (2 + 0.17) * 0.03
    assert by_net["S"]["capacitance_ff"] == pytest.approx(s_cap, rel=1e-5)
    assert by_net["S"]["coupled"] == [
        {
            "net": "B",
            "net_id": by_net["B"]["net_id"],
            "capacitance_ff": pytest.approx(1 * 0.17 * 0.02),
            "levels": [[0, 1]],
            "lateral_levels": [],
        }
    ]
    assert by_net["B"]["resistance_ohm"] == pytest.approx(0.5, rel=1e-5)
    assert by_net["B"]["capacitance_ff"] == pytest.approx(
        (1 - 0.17) * 0.03 + 4 * 0.03, rel=1e-5
    )
    # Sidewall: a 1 um facing edge at metal0's 0.06 fF/um, only because VIC
    # is critical; FAR is outside the 0.2 um lookback.
    for name in ("AGR", "VIC", "FAR"):
        assert by_net[name]["resistance_ohm"] == pytest.approx(2.0, rel=1e-5)
        assert by_net[name]["capacitance_ff"] == pytest.approx(
            2 * 0.05 + 6 * 0.04, rel=1e-5
        )
    assert [c["capacitance_ff"] for c in by_net["VIC"]["coupled"]] == [
        pytest.approx(0.06)
    ]
    assert by_net["VIC"]["coupled"][0]["lateral_levels"] == [0]
    assert by_net["FAR"]["coupled"] == []
    assert report["parasitics"]["cc_count"] == 2
    # Without a critical net the lateral pass never runs.
    plain = run_wiring(tmp_path / "plain", document())
    assert nets(plain)["VIC"]["coupled"] == []


def test_deckless_cut_resistance_prices_the_landing(tmp_path):
    """Via R (``cuts[].nominal_ohm``) enters the terminal-aware graph: the
    pair resistance between the contact landing and the open V2 landing is
    both bars' sheet resistance plus exactly one V1 cut, and raising the
    cut's ohms in the file raises it by the same amount."""
    (graph,) = [
        n["resistance_graph"]
        for n in run_wiring(tmp_path, document(), resistance_graph=True)["parasitics"][
            "nets"
        ]
        if n["net"] == "S"
    ]
    assert graph["status"] == "ok"
    expected = 1.0 * 4000 / 170 + 0.5 * 2000 / 170 + 5.0
    assert graph["pair_resistance_ohm"][0][1] == pytest.approx(expected, rel=1e-5)

    raised = document()
    raised["cuts"][0]["nominal_ohm"] = 9.0
    (graph,) = [
        n["resistance_graph"]
        for n in run_wiring(tmp_path / "raised", raised, resistance_graph=True)[
            "parasitics"
        ]["nets"]
        if n["net"] == "S"
    ]
    assert graph["pair_resistance_ohm"][0][1] == pytest.approx(expected + 4.0, rel=1e-5)


def test_unknown_metal_sheet_keeps_the_graph_geometry_and_via(tmp_path):
    doc = document()
    doc["metals"][0] = None
    signal = nets(run_wiring(tmp_path, doc, resistance_graph=True))["S"]
    graph = signal["resistance_graph"]
    assert graph["status"] == "unsupported"
    assert graph["resistance_source"] == "legacy"
    assert "sheet_resistance_unknown" in {d["code"] for d in graph["diagnostics"]}
    assert graph["pair_resistance_ohm"] == []
    assert signal["cut_landings"] == [
        {
            "lower_role": "metal0",
            "upper_role": "metal1",
            "cut_count": 1,
            "ohm_per_cut": 5,
        }
    ]


@pytest.mark.parametrize("graph", [False, True])
def test_via_only_resistance_keeps_the_net(tmp_path, graph):
    doc = document()
    for rc in [doc["poly"], *doc["metals"]]:
        for key in rc:
            rc[key] = 0
    doc["metal_overlaps"] = [0, 0]
    by_net = nets(run_wiring(tmp_path, doc, resistance_graph=graph))
    # FAR is an isolated conductor with zero coefficients.
    assert by_net["FAR"]["capacitance_ff"] == by_net["FAR"]["resistance_ohm"] == 0
    assert ("resistance_graph" in by_net["FAR"]) == graph
    signal = by_net["S"]
    assert signal["capacitance_ff"] == signal["resistance_ohm"] == 0
    assert signal["cut_landings"][0]["ohm_per_cut"] == 5
    if graph:
        matrix = signal["resistance_graph"]
        assert matrix["status"] == "ok"
        assert matrix["selected_resistance_ohm"] == pytest.approx(5)


def test_unknown_sheet_wire_membership_is_independent_of_graph(tmp_path):
    doc = document()
    doc["metals"][0] = None
    plain = nets(run_wiring(tmp_path / "plain", doc))
    with_graph = nets(run_wiring(tmp_path / "graph", doc, resistance_graph=True))
    assert set(plain) == set(with_graph) == {"AGR", "B", "FAR", "S", "VIC"}
    wire = plain["FAR"]
    assert wire["resistance_ohm"] == wire["capacitance_ff"] == 0
    assert wire["coupled"] == wire["cut_landings"] == []
    assert wire["unlisted_cut_count"] == 0
    assert "resistance_graph" not in wire
    assert with_graph["FAR"]["resistance_graph"]["status"] == "unsupported"


def test_deckless_report_and_netlist_name_the_file(tmp_path):
    (tmp_path / ".git").mkdir()
    path = _write_gds(make_wiring_layout(), tmp_path / "w.gds")
    file = write_file(tmp_path, document())
    report = run_extract(
        path,
        None,
        output=str(tmp_path / "w.spice"),
        parasitics=True,
        parasitics_file=str(file),
    )
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    assert report["parasitics"]["coefficient_file"] == {
        "name": "coeff.json",
        "path": {"path": "coeff.json", "scope": "repo"},
        "sha256": digest,
    }
    # Without --deck the file *is* the deck: provenance pins it the way the
    # runset engine pins its runset.
    assert report["provenance"]["deck"] == {
        "name": "coeff.json",
        "content_hash": f"sha256:{digest}",
        "released": None,
    }
    # The netlist header names the file by basename and digest only, never by
    # its host path: the header is inside the bytes `netlist_sha256` covers.
    text = (tmp_path / "w.spice").read_text()
    assert text.startswith("* extracted by klt extract --parasitics-file coeff.json\n")
    assert (
        f"* parasitic coefficients from --parasitics-file coeff.json (sha256 {digest})"
        in text
    )
    assert str(tmp_path) not in text


# --------------------------------------------------------------------------- #
# With --deck: the curated deck's devices and layers, the file's numbers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", ["inv", "lateral"])
def test_sky130_file_reproduces_the_curated_run(tmp_path, name):
    """A file carrying sky130's own tables changes nothing: devices, the
    written netlist and the parasitics block match the no-file run."""
    layout = {
        "inv": _make_inverter_layout,
        "lateral": _make_lateral_coupling_layout,
    }[name]()
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    plain = run_extract(
        path, "sky130", output=str(tmp_path / f"{name}.spice"), parasitics=True
    )
    filed = run_extract(
        path,
        "sky130",
        output=str(tmp_path / f"{name}.filed.spice"),
        parasitics=True,
        parasitics_file=str(write_file(tmp_path, sky130_document())),
    )
    assert filed["devices"] == plain["devices"]
    assert filed["provenance"]["deck"] == plain["provenance"]["deck"]

    # The netlists differ only in the two header lines naming the file: every
    # device and RC card matches.
    def body(path: str) -> list[str]:
        return [
            line
            for line in Path(path).read_text().splitlines()
            if "--parasitics-file" not in line
            and not line.startswith("* extracted by klt extract")
        ]

    assert filed["netlist_path"] != plain["netlist_path"]
    assert body(filed["netlist_path"]) == body(plain["netlist_path"])
    assert filed["parasitics"].pop("coefficient_file")["name"] == "coeff.json"
    assert filed["parasitics"] == plain["parasitics"]


@pytest.mark.parametrize(
    ("key", "value", "field", "expected"),
    [
        ("sheet_res_ohm_sq", 0.25, "resistance_ohm", 2 * 0.25),
        ("cap_area_ff_um2", 0.05, "capacitance_ff", 2 * 0.05 + 6 * 0.04057),
    ],
)
def test_sky130_file_value_changes_the_matching_rc(
    tmp_path, key, value, field, expected
):
    """Met1 is metals[1]: doubling its sheet resistance or its area
    capacitance moves VIC's (a 2 x 1 um met1 bar) R or C as computed."""
    doc = sky130_document()
    doc["metals"][1][key] = value
    path = _write_gds(_make_lateral_coupling_layout(), tmp_path / "lat.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "lat.spice"),
        parasitics=True,
        parasitics_file=str(write_file(tmp_path, doc)),
    )
    assert nets(report)["VIC"][field] == pytest.approx(expected, rel=1e-5)
    assert report["devices"] == []


def test_sky130_file_cut_resistance_changes_the_graph(tmp_path):
    """mcon (``cuts[0]``) at 19.3 ohm instead of 9.3 raises the two-level
    series resistance by exactly ten ohms."""
    path = _write_gds(_make_two_level_series_layout(), tmp_path / "f5.gds")
    doc = sky130_document()
    doc["cuts"][0]["nominal_ohm"] += 10.0
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "f5.spice"),
        parasitics=True,
        resistance_graph=True,
        parasitics_file=str(write_file(tmp_path, doc)),
    )
    (entry,) = report["parasitics"]["nets"]
    expected = 12.8 * 4000 / 170 + 0.125 * 2000 / 170 + 19.3
    assert entry["resistance_graph"]["selected_resistance_ohm"] == pytest.approx(
        expected, rel=1e-5
    )


def test_a_null_role_stays_in_the_gap_reports_and_names_the_file(tmp_path):
    """``null`` is how a file says a role is not modelled, and it shows up in
    the existing gap report and its warning, which names the file."""
    doc = sky130_document()
    doc["metals"][3] = None
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "inv.spice"),
        parasitics=True,
        parasitics_file=str(write_file(tmp_path, doc, "myrc.json")),
    )
    assert report["parasitics"]["metals_without_coefficient"] == [
        {"metal_index": 3, "layer": 70, "datatype": 20}
    ]
    assert any(
        "'myrc.json' deck's PARASITICS.metals has no R/C coefficient for Metal4"
        in warning
        for warning in report["warnings"]
    )


# --------------------------------------------------------------------------- #
# --check: the report pins the file, and a changed file is drift
# --------------------------------------------------------------------------- #


def _commit(tmp_path: Path, report: dict) -> str:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return str(path)


def _rows(result: dict) -> dict[str, dict]:
    return {row["field"]: row for row in result["checks"]}


def test_check_detects_a_changed_or_missing_file(tmp_path):
    (tmp_path / ".git").mkdir()
    path = _write_gds(make_wiring_layout(), tmp_path / "w.gds")
    file = write_file(tmp_path, document())
    report = run_extract(
        path,
        None,
        output=str(tmp_path / "w.spice"),
        parasitics=True,
        parasitics_file=str(file),
    )
    committed = _commit(tmp_path, report)
    assert check_extract_report(committed)["status"] == "match"
    assert set(_rows(check_extract_report(committed))) == {
        "provenance.input.content_hash",
        "provenance.deck.content_hash",
        "netlist_sha256",
        "parasitics.coefficient_file.sha256",
    }

    file.write_text(json.dumps(document() | {"metal_overlaps": [0.03, 0.01]}))
    drifted = check_extract_report(committed)
    assert drifted["status"] == "drifted"
    rows = _rows(drifted)
    assert rows["parasitics.coefficient_file.sha256"]["match"] is False
    # The file was also the deck, so the deck row is the same comparison.
    assert rows["provenance.deck.content_hash"]["match"] is False

    file.unlink()
    rows = _rows(check_extract_report(committed))
    assert rows["parasitics.coefficient_file.sha256"]["status"] == "unverifiable"


def test_check_of_a_deck_plus_file_report_hashes_both(tmp_path):
    (tmp_path / ".git").mkdir()
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    file = write_file(tmp_path, sky130_document())
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "inv.spice"),
        parasitics=True,
        parasitics_file=str(file),
    )
    committed = _commit(tmp_path, report)
    assert check_extract_report(committed)["status"] == "match"
    file.write_text(json.dumps(sky130_document(poly=None)))
    rows = _rows(check_extract_report(committed))
    assert rows["parasitics.coefficient_file.sha256"]["match"] is False
    assert rows["provenance.deck.content_hash"]["match"] is True


def test_report_without_a_file_is_unchanged(tmp_path):
    """A run without ``--parasitics-file`` carries no ``coefficient_file``
    key and the same ``--check`` rows as before."""
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    report = run_extract(
        path, "sky130", output=str(tmp_path / "inv.spice"), parasitics=True
    )
    assert "coefficient_file" not in report["parasitics"]
    assert list(_rows(check_extract_report(_commit(tmp_path, report)))) == [
        "provenance.input.content_hash",
        "provenance.deck.content_hash",
        "netlist_sha256",
    ]
