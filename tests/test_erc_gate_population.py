"""``gate_population`` says what ``gate_count`` counts (issue #10423).

``gate_count`` is a count of *extracted nets* with qualifying gate-role
geometry, so geometry that joins two such nets changes it while the logical
gates stay put. Split out of ``tests/test_erc.py`` to respect the per-file
size ratchet; the shared-diffusion fixture that already exercises both
membership rules is imported from there.
"""

from __future__ import annotations

import json

import klayout.db as kdb

from klayout_tools.cli import main
from klayout_tools.erc import rerun_erc_report, run_erc
from test_erc import (
    DBU,
    _antenna_spec_variant,
    _shared_diffusion_two_finger_fixture,
    _um,
    _write_spec,
)

LAYER_AREA = {
    "unit": "extracted_net",
    "membership": "positive_gate_layer_area",
    "gate_layer": "1/0",
    "active_layer": None,
}
ACTIVE_OVERLAP = {
    "unit": "extracted_net",
    "membership": "positive_gate_active_overlap_area",
    "gate_layer": "1/0",
    "active_layer": "8/0",
}


def _shared_inputs(tmp_path, *, active_layer):
    gds = tmp_path / "shared.gds"
    _shared_diffusion_two_finger_fixture(gds)
    spec = tmp_path / f"spec-{active_layer is not None}.json"
    _write_spec(spec, _antenna_spec_variant(active_layer=active_layer))
    return str(gds), str(spec)


def test_population_names_the_rule_each_mode_applied(tmp_path):
    """The same layout under both membership rules: the report names the
    layers and the rule behind each count, which is what tells the 3 from
    the 2 apart for a reader holding only the JSON."""
    off = run_erc(*_shared_inputs(tmp_path, active_layer=None))
    on = run_erc(*_shared_inputs(tmp_path, active_layer="8/0"))

    assert off["gate_population"] == LAYER_AREA
    assert on["gate_population"] == ACTIVE_OVERLAP
    # The counts the disclosure describes are the ones the fixture always gave.
    assert (off["gate_count"], on["gate_count"]) == (3, 2)
    assert list(off).index("gate_population") == list(off).index("gate_count") + 1


def test_population_survives_every_report_projection(tmp_path, capsys):
    """Present on the CLI and in the forms that empty ``gates``."""
    inputs = _shared_inputs(tmp_path, active_layer="8/0")
    assert main(["erc", *inputs, "--format", "json"]) == 4
    assert json.loads(capsys.readouterr().out)["gate_population"] == ACTIVE_OVERLAP
    for flags in (
        {"findings_only": True, "compact": True},
        {"findings_only": True, "omit_antenna_tables": True},
    ):
        report = run_erc(*inputs, **flags)
        assert report["gates"] == [] and report["gate_count"] == 2
        assert report["gate_population"] == ACTIVE_OVERLAP


def _rows(path, *, filler):
    """Two rows of three gate stripes each. ``filler`` adds two stripes in
    the gap between the rows, joining two of the three column pairs."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    poly = layout.layer(1, 0)
    for x in (0, 1, 2):
        for y in (0, 2):
            top.shapes(poly).insert(kdb.Box(_um(x), _um(y), _um(x + 0.2), _um(y + 1)))
    for x in (0, 2) if filler else ():
        top.shapes(poly).insert(kdb.Box(_um(x), _um(1), _um(x + 0.2), _um(2)))
    layout.write(str(path))


def test_joining_geometry_changes_the_count_not_the_rule(tmp_path):
    """The issue's shape on local geometry: the six stripes that were six
    gate nets become four once filler stripes bridge two column pairs, and
    the floating-gate findings graded over them follow. The disclosed
    population is identical, so the difference reads as fewer nets under the
    same rule rather than as fewer gates."""
    spec = tmp_path / "spec.json"
    _write_spec(spec, _antenna_spec_variant(active_layer=None))
    reports = []
    for filler in (False, True):
        gds = tmp_path / f"rows-{filler}.gds"
        _rows(gds, filler=filler)
        reports.append(run_erc(str(gds), str(spec)))

    assert [r["gate_count"] for r in reports] == [6, 4]
    assert [r["erc_finding_count"] for r in reports] == [6, 4]
    assert reports[0]["gate_population"] == reports[1]["gate_population"] == LAYER_AREA


def test_rerun_of_a_report_predating_the_field_still_matches(tmp_path):
    """A report committed by an earlier build has no ``gate_population``;
    replaying it must not read as drift. One that carries the field is
    diffed on it like any other."""
    (tmp_path / ".git").mkdir()
    report = run_erc(*_shared_inputs(tmp_path, active_layer="8/0"))
    saved = tmp_path / "report.json"

    earlier = {k: v for k, v in report.items() if k != "gate_population"}
    saved.write_text(json.dumps(earlier))
    result = rerun_erc_report(str(saved))
    assert result["status"] == "match" and result["drift"] == []
    assert result["fresh"]["gate_population"] == ACTIVE_OVERLAP

    saved.write_text(json.dumps({**report, "gate_population": LAYER_AREA}))
    drift = rerun_erc_report(str(saved))["drift"]
    assert sorted(d["field"] for d in drift) == [
        "gate_population.active_layer",
        "gate_population.membership",
    ]
