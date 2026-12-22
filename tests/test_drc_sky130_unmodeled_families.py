"""Geometry-scoped unmodeled rule families in the curated sky130 deck
(issue #10032).

`coverage.unmodeled_rules` lists 346 official ids on every sky130 report, so
it cannot say whether the stream in hand draws anything those rules govern,
and it never changes `status`. A stream whose only devices were thick-oxide
FETs inside `hvi` (75/20), or MiM capacitors (`capm` over `met3`, `capm2` over
`met4`), therefore read `clean` while the rules that govern them sat a few
lines away in the same report.

These tests pin the corrected verdict: when a family's marker meets geometry
a curated rule actually checked, the family is recorded as one
`coverage.skipped` record and a zero-finding run rolls up `clean_partial`
(exit 0). They also pin what must *not* change: the marker-free control stays
`clean`, the deck-wide inventory alone never moves the verdict, a marker in an
unchecked top cell is out of scope, and an undersized MiM plate still reports
its violation. Every fixture is synthetic (1 nm dbu), so no installed PDK is
needed; the one `klt gen` case builds a throwaway install.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.coverage import coverage_qualification_reason
from klayout_tools.decks.sky130_unmodeled import UNMODELED_RULES
from klayout_tools.decks.unmodeled_families import get_unmodeled_families
from klayout_tools.drc import drc_exit_code, run_drc
from klayout_tools.drc_unmodeled_families import (
    SKIP_REASON_UNMODELED_RULE_FAMILY,
    only_unmodeled_families_skipped,
)
from klayout_tools.gen import generate

pytestmark = pytest.mark.usefixtures("pdk_isolation")

DIFF, TAP, HVI = (65, 20), (65, 44), (75, 20)
MET1, MET3, MET4 = (68, 20), (70, 20), (71, 20)
CAPM, CAPM2 = (89, 44), (97, 44)

#: The stable identity of one family's skipped record.
_FAMILY_RECORD_PREFIX = "drc.unmodeled_family:"


def _write(
    tmp_path, name: str, cells: dict[str, list[tuple[tuple[int, int], kdb.Box]]]
):
    """Write one top cell per ``cells`` entry, each drawing its shapes."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    for cell_name, shapes in cells.items():
        cell = layout.create_cell(cell_name)
        for (layer, datatype), box in shapes:
            index = layout.layer(layer, datatype)
            layout.set_info(index, kdb.LayerInfo(layer, datatype))
            cell.shapes(index).insert(box)
    path = tmp_path / f"{name}.gds"
    layout.write(str(path))
    return str(path)


def _run(tmp_path, name, cells, **kwargs):
    return run_drc(_write(tmp_path, name, cells), "sky130", **kwargs)


def _family_skips(report):
    return [
        record
        for record in report["coverage"]["skipped"]
        if record["reason"] == SKIP_REASON_UNMODELED_RULE_FAMILY
    ]


#: The issue's own zero-finding fixtures: (family id, shapes, unmodeled rule count).
_APPLICABLE = {
    "hvi": (
        [
            (DIFF, kdb.Box(0, 0, 2000, 2000)),
            (HVI, kdb.Box(-1000, -1000, 3000, 3000)),
        ],
        30,
    ),
    "capm": (
        [(MET3, kdb.Box(0, 0, 4000, 4000)), (CAPM, kdb.Box(500, 500, 3500, 3500))],
        10,
    ),
    "cap2m": (
        [(MET4, kdb.Box(0, 0, 4000, 4000)), (CAPM2, kdb.Box(500, 500, 3500, 3500))],
        4,
    ),
}


@pytest.mark.parametrize("family", sorted(_APPLICABLE))
def test_applicable_family_makes_a_zero_finding_run_clean_partial(tmp_path, family):
    """Each family on its own: checked work, zero findings, and the omitted
    family recorded as one skipped record -- `clean_partial`, exit 0."""
    shapes, rule_count = _APPLICABLE[family]

    report = _run(tmp_path, family, {"TOP": shapes}, top="TOP")

    assert report["status"] == "clean_partial"
    assert report["violation_count"] == 0
    assert report["coverage"]["checked"]
    assert drc_exit_code(report) == 0
    assert coverage_qualification_reason(report) == "partial_coverage"
    assert [record["id"] for record in _family_skips(report)] == [
        f'{_FAMILY_RECORD_PREFIX}["{family}"]'
    ]
    (record,) = _family_skips(report)
    assert record["count"] == rule_count
    assert record["reason"] == "unmodeled_rule_family"
    (missing,) = record["missing"]
    assert family in missing


@pytest.mark.parametrize("family", sorted(_APPLICABLE))
def test_partial_report_conforms_to_the_response_schema(tmp_path, family):
    """The family record's `count`/`missing` shape is the shared coverage
    schema's, so a partial report still validates against the published
    `drc-response.schema.json`."""
    import json
    from pathlib import Path

    import jsonschema
    from referencing import Registry, Resource

    schemas = Path(__file__).resolve().parents[1] / "docs" / "schemas"
    schema = json.loads((schemas / "drc-response.schema.json").read_text())
    coverage = json.loads((schemas / "coverage.schema.json").read_text())
    validator = jsonschema.Draft202012Validator(
        schema,
        registry=Registry().with_resource(
            coverage["$id"], Resource.from_contents(coverage)
        ),
    )

    report = _run(
        tmp_path, f"schema_{family}", {"TOP": _APPLICABLE[family][0]}, top="TOP"
    )

    validator.validate(report)


def test_families_are_recorded_independently(tmp_path):
    """All three markers in one stream yield three records, one per family."""
    report = _run(
        tmp_path,
        "all",
        {"TOP": [shape for shapes, _ in _APPLICABLE.values() for shape in shapes]},
        top="TOP",
    )

    assert report["status"] == "clean_partial"
    assert [record["id"] for record in _family_skips(report)] == [
        f'{_FAMILY_RECORD_PREFIX}["{family}"]' for family in ("cap2m", "capm", "hvi")
    ]
    assert [record["count"] for record in _family_skips(report)] == [4, 10, 30]


def test_marker_free_diffusion_control_stays_clean(tmp_path):
    """The control from the issue: a diffusion square with no marker is an
    unconditional `clean`, although the deck-wide inventory lists 346
    unmodeled ids."""
    report = _run(
        tmp_path, "diff", {"TOP": [(DIFF, kdb.Box(0, 0, 2000, 2000))]}, top="TOP"
    )

    assert report["status"] == "clean"
    assert drc_exit_code(report) == 0
    assert report["coverage"]["skipped"] == []
    assert coverage_qualification_reason(report) is None
    assert len(report["coverage"]["unmodeled_rules"]) > 300


@pytest.mark.parametrize(
    ("name", "shapes"),
    [
        # `hvi` drawn, but over no checked diffusion or tap: not a device.
        ("hvi_alone", [(HVI, kdb.Box(0, 0, 2000, 2000))]),
        (
            "hvi_far",
            [
                (DIFF, kdb.Box(0, 0, 2000, 2000)),
                (HVI, kdb.Box(100_000, 100_000, 102_000, 102_000)),
            ],
        ),
        # `capm` over no met3 is not a met3 MiM capacitor.
        ("capm_alone", [(CAPM, kdb.Box(0, 0, 3000, 3000))]),
        (
            "capm_over_met1",
            [(MET1, kdb.Box(0, 0, 4000, 4000)), (CAPM, kdb.Box(500, 500, 3500, 3500))],
        ),
        (
            "cap2m_over_met3",
            [(MET3, kdb.Box(0, 0, 4000, 4000)), (CAPM2, kdb.Box(500, 500, 3500, 3500))],
        ),
    ],
)
def test_marker_without_its_context_geometry_is_not_a_gap(tmp_path, name, shapes):
    """Bare presence of the marker layer is not the gate, and neither is a
    marker over the wrong context layer."""
    report = _run(tmp_path, name, {"TOP": shapes}, top="TOP")

    assert report["status"] == "clean", report["coverage"]["skipped"]
    assert _family_skips(report) == []


def test_hvi_over_tap_is_also_thick_oxide_active(tmp_path):
    """The official `difftap` union is `diff.or(tap)`: an `hvi` marker over a
    checked tap (65/44) ring selects the same missing column."""
    report = _run(
        tmp_path,
        "tap_hvi",
        {
            "TOP": [
                (TAP, kdb.Box(0, 0, 2000, 2000)),
                (HVI, kdb.Box(-1000, -1000, 3000, 3000)),
            ]
        },
        top="TOP",
    )

    assert report["status"] == "clean_partial"
    assert [record["id"] for record in _family_skips(report)] == [
        f'{_FAMILY_RECORD_PREFIX}["hvi"]'
    ]


def test_gap_is_scoped_to_the_checked_top_cell(tmp_path):
    """A matching layer in a sibling top cell is out of scope under `--top`;
    with no `--top` every top cell is checked, so it is in scope."""
    cells = {
        "PLAIN": [(DIFF, kdb.Box(0, 0, 2000, 2000))],
        "HV": [
            (DIFF, kdb.Box(0, 0, 2000, 2000)),
            (HVI, kdb.Box(-1000, -1000, 3000, 3000)),
        ],
    }
    path = _write(tmp_path, "two_tops", cells)

    plain = run_drc(path, "sky130", top="PLAIN")
    hv = run_drc(path, "sky130", top="HV")
    every = run_drc(path, "sky130")

    assert plain["status"] == "clean"
    assert plain["coverage"]["skipped"] == []
    assert hv["status"] == "clean_partial"
    assert [record["id"] for record in _family_skips(hv)] == [
        f'{_FAMILY_RECORD_PREFIX}["hvi"]'
    ]
    assert every["status"] == "clean_partial"
    assert [record["id"] for record in _family_skips(every)] == [
        f'{_FAMILY_RECORD_PREFIX}["hvi"]'
    ]


def test_family_needs_its_context_layer_to_have_been_checked(tmp_path):
    """A `--rules` subset that never measured met3 says nothing about a MiM
    plate over it: the family is not recorded (the omitted rules already are,
    as `not_selected`)."""
    shapes = [
        (MET1, kdb.Box(0, 0, 4000, 4000)),
        (MET3, kdb.Box(0, 0, 4000, 4000)),
        (CAPM, kdb.Box(500, 500, 3500, 3500)),
    ]

    report = _run(tmp_path, "subset", {"TOP": shapes}, top="TOP", rules=["met1.*"])

    assert "met1.width.1" in report["coverage"]["checked"]
    assert _family_skips(report) == []
    assert {r["reason"] for r in report["coverage"]["skipped"]} == {"not_selected"}

    full = _run(tmp_path, "subset", {"TOP": shapes}, top="TOP")
    assert [record["id"] for record in _family_skips(full)] == [
        f'{_FAMILY_RECORD_PREFIX}["capm"]'
    ]


def test_undersized_mim_plate_keeps_its_violation_and_precedence(tmp_path):
    """An undersize `capm` plate still reports `capm.width.1`: findings keep
    precedence over the coverage gap, which is still disclosed."""
    report = _run(
        tmp_path,
        "capm_small",
        {
            "TOP": [
                (MET3, kdb.Box(0, 0, 4000, 4000)),
                (CAPM, kdb.Box(500, 500, 1000, 1000)),
            ]
        },
        top="TOP",
    )

    assert report["status"] == "violations"
    assert report["rule_counts"]["capm.width.1"] >= 1
    assert drc_exit_code(report) == 3
    assert [record["id"] for record in _family_skips(report)] == [
        f'{_FAMILY_RECORD_PREFIX}["capm"]'
    ]


def test_hvi_warning_and_gap_are_both_reported(tmp_path):
    """The advisory `voltage_domain_warnings` entry is unchanged; the skipped
    record is what moves the verdict."""
    shapes, _ = _APPLICABLE["hvi"]

    report = _run(tmp_path, "hvi", {"TOP": shapes}, top="TOP")

    assert [w["marker"] for w in report["coverage"]["voltage_domain_warnings"]] == [
        "75/20"
    ]
    assert report["status"] == "clean_partial"


def test_family_rules_are_read_from_the_decks_unmodeled_inventory():
    """Structural pin: each family's rules are a subset of the live
    `UNMODELED_RULES`, so a transcribed rule leaves its family by itself."""
    families = {family.id: family for family in get_unmodeled_families("sky130")}

    assert sorted(families) == ["cap2m", "capm", "hvi"]
    assert get_unmodeled_families("gf180mcu") == ()
    assert get_unmodeled_families("sg13g2") == ()
    for family in families.values():
        assert family.rules and set(family.rules) <= set(UNMODELED_RULES)
        assert list(family.rules) == sorted(family.rules)

    hvi = families["hvi"]
    assert (hvi.marker, hvi.over) == (HVI, (DIFF, TAP))
    for rule_id in (
        "hvi.1",
        "hvi.2",
        "hvi.2a",
        "hvi.4",
        "hvdifftap.14",
        "hvdifftap.25",
        "hvpoly.13",
        "hvpoly.14",
        "hv.diff.1",
        "hv.poly.2",
        "hv.nwell.1",
        "hvnwel.9",
        "hvnwell.8",
    ):
        assert rule_id in hvi.rules
    # Other markers' families are not selected by `hvi`.
    for rule_id in ("hvtp.1", "hvtr.1", "hvntm.1", "uhvi.1", "vhvi.1", "capm.2b"):
        assert rule_id not in hvi.rules

    assert families["capm"].marker == CAPM
    assert families["capm"].over == (MET3,)
    assert families["capm"].rules == tuple(
        r for r in UNMODELED_RULES if r.startswith("capm.")
    )
    assert families["cap2m"].marker == CAPM2
    assert families["cap2m"].over == (MET4,)
    assert families["cap2m"].rules == tuple(
        r for r in UNMODELED_RULES if r.startswith("cap2m.")
    )


def test_cli_text_names_the_family_and_its_missing_rules(tmp_path, capsys):
    """Text parity: a partial run is not rendered as an unqualified `clean`,
    and the family line says what is missing."""
    path = _write(tmp_path, "capm_text", {"TOP": _APPLICABLE["capm"][0]})
    capsys.readouterr()

    assert (
        main(["drc", path, "--deck", "sky130", "--top", "TOP", "--format", "text"]) == 0
    )
    text = capsys.readouterr().out

    assert "status: clean_partial" in text
    assert f'{_FAMILY_RECORD_PREFIX}["capm"]: unmodeled_rule_family' in text
    assert "capm.2b" in text


def test_route_acceptance_tolerates_only_the_unmodeled_families(tmp_path):
    """The layout planner's route acceptance keeps accepting a finding-free
    MiM layout -- the gap is the deck's, not the route's -- and still rejects
    every other non-`clean` report."""
    shapes = _APPLICABLE["capm"][0]
    assert only_unmodeled_families_skipped(
        _run(tmp_path, "accept_capm", {"TOP": shapes}, top="TOP")
    )
    assert only_unmodeled_families_skipped(
        _run(
            tmp_path,
            "accept_diff",
            {"TOP": [(DIFF, kdb.Box(0, 0, 2000, 2000))]},
            top="TOP",
        )
    )
    # An undersized plate: findings.
    small = [(MET3, kdb.Box(0, 0, 4000, 4000)), (CAPM, kdb.Box(500, 500, 1000, 1000))]
    assert not only_unmodeled_families_skipped(
        _run(tmp_path, "accept_small", {"TOP": small}, top="TOP")
    )
    # A `--rules` subset: skipped work that is not an unmodeled family.
    subset_shapes = shapes + [(MET1, kdb.Box(0, 0, 4000, 4000))]
    report = _run(
        tmp_path, "accept_subset", {"TOP": subset_shapes}, top="TOP", rules=["met1.*"]
    )
    assert report["status"] == "clean_partial"
    assert not only_unmodeled_families_skipped(report)


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "sky130A", assets=())
    return root


def test_generated_thick_oxide_device_is_clean_partial(tmp_path, pdk_root):
    """The reported path end to end: `klt gen` draws an `hvi` device, and
    `klt drc --deck sky130` finds nothing wrong with it yet no longer calls
    the run `clean`."""
    output = tmp_path / "mos_array_hvi.gds"
    generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": {"flavor": "pfet", "voltage_flavor": "hvi"},
            "options": {"output": str(output)},
        }
    )

    report = run_drc(str(output), "sky130")

    assert report["status"] == "clean_partial"
    assert report["violation_count"] == 0
    assert [record["id"] for record in _family_skips(report)] == [
        f'{_FAMILY_RECORD_PREFIX}["hvi"]'
    ]
    assert only_unmodeled_families_skipped(report)
