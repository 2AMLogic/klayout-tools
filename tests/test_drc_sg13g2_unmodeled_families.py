"""sg13g2 DRM-family coverage regression pins (issue #9998).

Each layout in `_DRM_FAMILY_FIXTURES` violates a named IHP-Open-PDK v0.3.0
rule from issue #9998. The curated deck reports these layouts as clean and
lists the omitted rules. The tests also check that each family contributes
distinct IDs and that layouts with NWell keep the conditional `NW.b1` warning.
"""

from __future__ import annotations

import json

import pytest

from helpers.sg13g2_unmodeled_ids import (
    SG13G2_ACTIV_FILLER_UNMODELED_IDS,
    SG13G2_ANTENNA_UNMODELED_IDS,
    SG13G2_DRM_FAMILY_UNMODELED_IDS,
    SG13G2_GATPOLY_FILLER_UNMODELED_IDS,
    SG13G2_HV_GATE_LENGTH_UNMODELED_IDS,
    SG13G2_METAL_SLITS_UNMODELED_IDS,
    SG13G2_NET_AWARE_WELL_UNMODELED_IDS,
    SG13G2_PASSIV_UNMODELED_IDS,
    SG13G2_SEALRING_UNMODELED_IDS,
    SG13G2_THICK_GATE_OXIDE_UNMODELED_IDS,
    SG13G2_TOP_METAL_UNMODELED_IDS,
    SG13G2_TOPMETAL1_FILLER_UNMODELED_IDS,
    SG13G2_TOPMETAL2_FILLER_UNMODELED_IDS,
)
from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from test_drc_sg13g2_unmodeled import SG13G2_UNMODELED_IDS, _layout

#: Each stream breaks one foundry rule of a DRM family issue #9998 named, in
#: the terms the runset states it, and none of them is measured by the deck:
#: - `Pas.c`: inside a closed EdgeSeal ring, TopMetal2 must enclose the
#:   Passiv opening by 2.10 um (here 1.0).
#: - `Seal.a_Metal1`: EdgeSeal-Metal1 (39/0 AND 8/0) must be 3.50 um wide
#:   (here 1.0).
#: - `Slt.c.M1`: Metal1 wider than 30 um needs a slit (here a 40 x 40 plate).
#: - `Ant.a`: a 10 x 10 um field-poly plate connects to a 0.2 x 1 um gate,
#:   exceeding the maximum field-poly to gate area ratio of 200.
#: - `TGO.f`: ThickGateOx width 0.86 um (here 0.5).
#: - `Gat.a3`: 3.3 V NFET channel length 0.45 um (0.15 um GatPoly over Activ
#:   inside ThickGateOx; the deck's `Gat.a` floor is 0.13 um).
#: - `TM1.c`: a 2 x 2 um square in a 10 x 10 um chip boundary gives 4 %
#:   TopMetal1 density, below the 25 % minimum.
#: - `AFil.a`: Activ:filler width 5.00 um at most (here 6.0).
#: - `NW.b1`: 1.80 um between NWells of different nets (here 1.0).
#: The ThickGateOx and Activ:filler streams carry a ruled Activ square away
#: from the shape under test, so the deck has something to check and the
#: verdict is `clean` rather than `not_checked`.
_DRM_FAMILY_FIXTURES = [
    pytest.param(
        "passiv-enclosure",
        [
            (134, 0, 0.0, 0.0, 5.0, 5.0),
            (9, 0, 1.0, 1.0, 4.0, 4.0),
            # The runset clips Passiv to the holes in EdgeSeal (39/0).
            (39, 0, -2.0, -2.0, 7.0, -1.0),
            (39, 0, -2.0, 6.0, 7.0, 7.0),
            (39, 0, -2.0, -1.0, -1.0, 6.0),
            (39, 0, 6.0, -1.0, 7.0, 6.0),
        ],
        ("Pas.c",),
        id="passiv-enclosure",
    ),
    pytest.param(
        "sealring-width",
        [(39, 0, 0.0, 0.0, 1.0, 1.0), (8, 0, 0.0, 0.0, 1.0, 1.0)],
        ("Seal.a_Metal1",),
        id="sealring-width",
    ),
    pytest.param(
        "metal-slit",
        [(8, 0, 0.0, 0.0, 40.0, 40.0)],
        ("Slt.c.M1",),
        id="metal-slit",
    ),
    pytest.param(
        "antenna-ratio",
        [
            (1, 0, 0.0, 0.0, 1.0, 1.0),
            (5, 0, 0.4, -0.5, 0.6, 2.0),
            (5, 0, 0.0, 1.5, 10.0, 11.5),
        ],
        ("Ant.a",),
        id="antenna-ratio",
    ),
    pytest.param(
        "thickgateox-width",
        [(44, 0, 0.0, 0.0, 0.5, 2.0), (1, 0, 5.0, 0.0, 6.0, 1.0)],
        ("TGO.f",),
        id="thickgateox-width",
    ),
    pytest.param(
        "hv-gate-length",
        [
            (1, 0, 0.0, 0.0, 1.0, 1.0),
            (44, 0, 0.0, 0.0, 1.0, 1.0),
            (5, 0, 0.4, 0.0, 0.55, 1.0),
        ],
        ("Gat.a3",),
        id="hv-gate-length",
    ),
    pytest.param(
        "topmetal1-density",
        [(126, 0, 0.0, 0.0, 2.0, 2.0), (189, 0, -4.0, -4.0, 6.0, 6.0)],
        ("TM1.c",),
        id="topmetal1-density",
    ),
    pytest.param(
        "activ-filler-width",
        [(1, 22, 0.0, 0.0, 6.0, 6.0), (1, 0, 0.0, 8.0, 1.0, 9.0)],
        ("AFil.a",),
        id="activ-filler-width",
    ),
    pytest.param(
        "nwell-different-nets",
        [(31, 0, 0.0, 0.0, 3.0, 3.0), (31, 0, 4.0, 0.0, 7.0, 3.0)],
        ("NW.b1",),
        id="nwell-different-nets",
    ),
]


def test_sg13g2_drm_families_partition_the_ids_they_add():
    """The issue #9998 families partition their 184 ids -- no id is claimed by
    two families, none collides with an earlier disclosure -- so the registry
    can be checked family by family without a shared id hiding a duplicate."""
    families = {
        "net-aware well": SG13G2_NET_AWARE_WELL_UNMODELED_IDS,
        "Activ:filler": SG13G2_ACTIV_FILLER_UNMODELED_IDS,
        "ThickGateOxide": SG13G2_THICK_GATE_OXIDE_UNMODELED_IDS,
        "3.3 V gate length": SG13G2_HV_GATE_LENGTH_UNMODELED_IDS,
        "GatPoly:filler": SG13G2_GATPOLY_FILLER_UNMODELED_IDS,
        "top metal": SG13G2_TOP_METAL_UNMODELED_IDS,
        "TopMetal1:filler": SG13G2_TOPMETAL1_FILLER_UNMODELED_IDS,
        "TopMetal2:filler": SG13G2_TOPMETAL2_FILLER_UNMODELED_IDS,
        "Passiv": SG13G2_PASSIV_UNMODELED_IDS,
        "seal ring": SG13G2_SEALRING_UNMODELED_IDS,
        "antenna": SG13G2_ANTENNA_UNMODELED_IDS,
        "metal slits": SG13G2_METAL_SLITS_UNMODELED_IDS,
    }

    assert [len(ids) for ids in families.values()] == [
        1,
        13,
        6,
        2,
        9,
        5,
        5,
        5,
        3,
        46,
        31,
        58,
    ]
    seen: set[str] = set()
    for ids in families.values():
        assert not seen & ids
        seen |= ids
    assert seen == SG13G2_DRM_FAMILY_UNMODELED_IDS
    assert len(seen) == 184
    assert len(SG13G2_UNMODELED_IDS) == 239
    assert seen <= SG13G2_UNMODELED_IDS


@pytest.mark.parametrize(("name", "rects", "omitted"), _DRM_FAMILY_FIXTURES)
def test_issue_9998_fixture_reads_clean_and_names_the_omitted_rules(
    tmp_path, capsys, name, rects, omitted
):
    """A stream that breaks a rule of one of the newly disclosed families is
    still `clean` with exit 0 and zero violations -- the disclosure adds no
    check -- and the report names every omitted family, including the rule
    this stream breaks. Rewritten together with the registry when one of
    these rules is transcribed."""
    path = tmp_path / f"{name}.gds"
    _layout(rects).write(str(path))

    argv = ["drc", str(path), "--deck", "sg13g2", "--top", "T", "--format", "json"]
    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    coverage = report["coverage"]

    assert report["status"] == "clean"
    assert report["violation_count"] == 0
    assert report["violations"] == []
    assert coverage["unmodeled_rules"] == sorted(SG13G2_UNMODELED_IDS)
    assert set(omitted) <= set(coverage["unmodeled_rules"])
    assert not set(omitted) & set(coverage["rules_checked"])


@pytest.mark.parametrize(
    ("name", "rects"),
    [
        pytest.param("activ-only", [(1, 0, 0.0, 0.0, 1.0, 1.0)], id="activ-only"),
        pytest.param(
            "passiv-topmetal2",
            [(134, 0, 0.0, 0.0, 5.0, 5.0), (9, 0, 1.0, 1.0, 4.0, 4.0)],
            id="passiv-topmetal2",
        ),
    ],
)
def test_issue_9998_disclosure_is_identical_on_every_surface(
    tmp_path, capsys, name, rects
):
    """Deck-static: `klt drc`, `klt deck info` and `klt deck rules` publish the
    same sorted list whatever the stream draws, and the enforced rule table is
    untouched -- none of the disclosed ids is a rule id or a cited foundry
    rule, while the TopMetal1/TopMetal2 rules the deck does transcribe are
    still cited."""
    path = tmp_path / f"{name}.gds"
    _layout(rects).write(str(path))

    argv = ["drc", str(path), "--deck", "sg13g2", "--top", "T", "--format", "json"]
    assert main(argv) == 0
    drc = json.loads(capsys.readouterr().out)["coverage"]["unmodeled_rules"]
    assert main(["deck", "info", "--deck", "sg13g2", "--format", "json"]) == 0
    info = json.loads(capsys.readouterr().out)["decks"][0]["unmodeled_rules"]
    assert main(["deck", "rules", "--deck", "sg13g2", "--format", "json"]) == 0
    rules_payload = json.loads(capsys.readouterr().out)

    assert drc == info == rules_payload["unmodeled_rules"]
    assert drc == sorted(SG13G2_UNMODELED_IDS)
    enforced_ids = {rule["id"] for rule in rules_payload["rules"]}
    cited_ids = {
        rule["provenance"]["rule_id"]
        for rule in rules_payload["rules"]
        if rule["provenance"]
    }
    assert not set(drc) & enforced_ids
    assert not set(drc) & cited_ids
    assert {"TM1.a", "TM1.b", "TM2.a", "TM2.b"} <= cited_ids
    assert not {"TM1.c", "TM1.d", "TM2.bR", "TM2.c", "TM2.d"} & cited_ids


def test_issue_9998_keeps_the_per_layout_nwell_warning(tmp_path):
    """`NW.b1` is now deck-static, and it keeps its per-layout warning: a
    stream that draws NWell still lists it under `coverage.unchecked_rules`
    with the 1.80 um threshold, and one that draws none lists nothing there
    while the id stays in `unmodeled_rules`."""
    with_nwell = tmp_path / "nwell.gds"
    _layout([(31, 0, 0.0, 0.0, 3.0, 3.0)]).write(str(with_nwell))
    without_nwell = tmp_path / "activ.gds"
    _layout([(1, 0, 0.0, 0.0, 1.0, 1.0)]).write(str(without_nwell))

    checked = run_drc(str(with_nwell), "sg13g2")
    unchecked = checked["coverage"]["unchecked_rules"]

    assert checked["status"] == "clean"
    assert [entry["rule"] for entry in unchecked] == ["NW.b1"]
    assert unchecked[0]["layer"] == "31/0"
    assert "1.80 um" in unchecked[0]["description"]
    assert "NW.b1" in checked["coverage"]["unmodeled_rules"]
    assert "nwell.space.1" in checked["coverage"]["rules_checked"]
    assert "NW.b1" not in checked["coverage"]["rules_checked"]

    clean = run_drc(str(without_nwell), "sg13g2")

    assert clean["status"] == "clean"
    assert clean["coverage"]["unchecked_rules"] == []
    assert "NW.b1" in clean["coverage"]["unmodeled_rules"]
    assert (
        clean["coverage"]["unmodeled_rules"] == checked["coverage"]["unmodeled_rules"]
    )
