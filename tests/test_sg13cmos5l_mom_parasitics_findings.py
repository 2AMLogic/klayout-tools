"""Edge cases of ``klt extract --parasitics``' MoM capacitor handling (issue
#11794): substrate-connected terminals and ``--check --rerun`` replay."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools.extract import rerun_extract_report
from test_sg13cmos5l_deck import _box_um
from test_sg13cmos5l_mom_parasitics import _extract, _nets, _stacked_layout

#: 0.2 fF/um along a 0.5 um gate edge.
_GATE_FF = 0.1


def _grounded_plus_layout() -> kdb.Layout:
    """The four-level ``cap_cmomi`` stack with PLUS unlabelled and tied to
    substrate through a p+ tap. ``G_IN``'s gate edge sits 0.02um from the
    PLUS Metal1 tooth inside the marker; ``G_OUT``'s sits 0.02um from a
    Metal1 route of the same net outside it."""
    layout = _stacked_layout((99, 39))
    top = layout.cell("TOP")

    def box(layer: tuple[int, int], *um: float) -> None:
        top.shapes(layout.layer(*layer)).insert(_box_um(*um))

    pins = top.shapes(layout.layer(50, 2))
    for shape in [s for s in pins.each() if s.is_text()]:
        if shape.text.string == "PLUS_NET":
            shape.delete()
    # p+ substrate tap under the PLUS bar.
    box((1, 0), 3.4, 0.45, 4.0, 0.75)
    box((14, 0), 3.3, 0.35, 4.1, 0.85)
    box((6, 0), 3.6, 0.52, 3.76, 0.68)
    # The route outside the marker: along the bar's row, then upwards.
    box((8, 0), -2, 0.4, 0.5, 0.8)
    box((8, 0), -2, 0.8, -1.6, 1.8)
    for name, right in (("G_IN", 1.98), ("G_OUT", -2.02)):
        box((1, 0), right - 0.38, 1.0, right + 0.25, 1.5)
        box((5, 0), right - 0.13, 0.9, right, 1.6)
        top.shapes(layout.layer(5, 2)).insert(
            kdb.Text(name, kdb.Trans(round((right - 0.06) * 1000), 950))
        )
    return layout


def _substrate_coupling_ff(report: dict, net: str) -> float:
    return sum(
        c["capacitance_ff"]
        for c in _nets(report)[net].get("coupled", [])
        if c["net"] == "vsubs"
    )


def test_exclusion_reaches_substrate_connected_terminal_metal(tmp_path: Path):
    """The gate-sidewall pass couples to substrate metal; a capacitor terminal
    tied to substrate loses its in-marker metal there too."""
    row = {"role": 0, "cap_ff_um": 0.2, "lookback_um": 0.04}
    document = curated_document("sg13cmos5l", gate_sidewalls=[row])
    coefficients = str(write_file(tmp_path, document))
    included, excluded = (
        _extract(
            tmp_path,
            _grounded_plus_layout(),
            name,
            parasitics_file=coefficients,
            parasitics_exclude_mom_cap_metal=exclude,
        )
        for name, exclude in (("included", False), ("excluded", True))
    )

    assert included["device_counts"]["cap_cmomi"] == 1
    assert _substrate_coupling_ff(included, "G_IN") == pytest.approx(_GATE_FF)
    assert _substrate_coupling_ff(excluded, "G_IN") == 0.0
    for report in (included, excluded):
        assert _substrate_coupling_ff(report, "G_OUT") == pytest.approx(_GATE_FF)
    # The substrate terminal is masked, never reported as a measured net.
    disclosure = excluded["parasitics"]["mom_capacitor_metal"]
    assert [n["net"] for n in disclosure["nets"]] == ["MINUS_NET"]


def _commit_report(
    tmp_path: Path, layout: kdb.Layout, **options: object
) -> tuple[dict, Path]:
    """A ``--parasitics-file`` report, saved where ``--rerun`` can replay it."""
    # Inside a checkout, so the report records repo-relative paths to replay.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    coefficients = write_file(tmp_path, curated_document("sg13cmos5l"))
    report = _extract(tmp_path, layout, parasitics_file=str(coefficients), **options)
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    return report, committed


def test_rerun_keeps_the_exclusion_when_the_first_run_had_no_device(
    tmp_path: Path,
):
    unmarked = _stacked_layout((99, 39))
    unmarked.clear_layer(unmarked.layer(99, 39))
    _, committed = _commit_report(
        tmp_path, unmarked, parasitics_exclude_mom_cap_metal=True
    )
    assert rerun_extract_report(str(committed))["status"] == "match"

    _stacked_layout((99, 39)).write(str(tmp_path / "case.gds"))  # gains a device
    rerun = rerun_extract_report(str(committed))

    assert rerun["status"] == "drifted"
    fresh = rerun["fresh"]["parasitics"]
    assert fresh["mom_capacitor_metal"]["treatment"] == "excluded"
    for entry in fresh["nets"]:
        assert entry["resistance_ohm"] == pytest.approx(0.44, abs=1e-4)


def test_rerun_matches_a_report_predating_the_disclosure_key(tmp_path: Path):
    unmarked = _stacked_layout((99, 39))
    unmarked.clear_layer(unmarked.layer(99, 39))
    report, committed = _commit_report(tmp_path, unmarked)
    assert report["parasitics"].pop("mom_capacitor_metal") is None
    committed.write_text(json.dumps(report))

    assert rerun_extract_report(str(committed))["status"] == "match"
