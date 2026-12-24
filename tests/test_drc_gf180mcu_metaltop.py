"""MetalTop ``MT.1``/``MT.2a`` on the 5LM top metal in the curated gf180mcu
deck (issue #10758).

On gf180mcuC/D Metal5 (81/0) is the stack's top metal, and the PDK's own deck
measures it against ``MT.1`` (0.44 um) and ``MT.2a`` (0.46 um). The static
curated deck carries both rules on MetalTop (53/0) at the 6K column -- a layer
a 5LM layout never draws -- so Metal5 was graded by ``metal5.width.1``/
``metal5.space.1`` (0.28 um) alone: a 0.28 um top-metal route read ``clean``
and both ``MT.*`` rules were listed as ordinary inapplicable work.

These tests pin the corrected verdict through ``run_drc`` and the CLI. With a
resolved 5LM variant the issue's two-bar layout reports two width findings and
one spacing finding, a 0.44 um/0.46 um control is clean, and
``coverage.variant_rules`` names the rebound rules with their ``MT.*`` source
ids. They also pin what must *not* change: no variant, or gf180mcuA/B, runs
the static deck unchanged. Every install is fabricated and every layout is
drawn here at 1 nm dbu, so no installed PDK is needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.decks import get_deck
from klayout_tools.drc import run_drc

pytestmark = pytest.mark.usefixtures("pdk_isolation")

METAL5 = (81, 0)
FIVE_METAL_VARIANTS = ("gf180mcuC", "gf180mcuD")
UNBOUND_VARIANTS = (None, "gf180mcuA", "gf180mcuB")

#: ``coverage.variant_rules`` for either 5LM variant: rule id, sorted.
VARIANT_RULES = [
    {
        "rule": "metaltop.space.1",
        "layer": "81/0",
        "threshold_um": 0.46,
        "source_rule": "MT.2a",
    },
    {
        "rule": "metaltop.width.1",
        "layer": "81/0",
        "threshold_um": 0.44,
        "source_rule": "MT.1",
    },
]

#: rule id -> (static-deck threshold on 53/0, 5LM threshold on 81/0), in dbu.
_METALTOP_THRESHOLD_DBU = {
    "metaltop.width.1": (360, 440),
    "metaltop.space.1": (380, 460),
}
#: rule id -> the official DRM rule id the deck cites for it.
_METALTOP_RULES = {"metaltop.width.1": "MT.1", "metaltop.space.1": "MT.2a"}
_TWO_BAR_COUNTS = {"metaltop.space.1": 1, "metaltop.width.1": 2}


def _two_metal5_bars(tmp_path, width_dbu: int, gap_dbu: int) -> str:
    """The issue's two-bar layout on ``81/0`` alone: bars ``width_dbu`` wide
    and 5 um tall, ``gap_dbu`` apart."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    shapes = top.shapes(layout.layer(*METAL5))
    shapes.insert(kdb.Box(0, 0, width_dbu, 5000))
    shapes.insert(kdb.Box(width_dbu + gap_dbu, 0, 2 * width_dbu + gap_dbu, 5000))
    path = tmp_path / "m5.gds"
    layout.write(str(path))
    return str(path)


def _install(tmp_path, *variants: str) -> str:
    """A PDK root holding ``variants``; safe to call again for the same ones
    (``run_drc`` only needs each variant's ``libs.tech`` to exist)."""
    root = tmp_path / "pdk_install"
    for variant in variants:
        if not (root / variant / "libs.tech").is_dir():
            make_install(root, variant)
    return str(root)


def _run_as(tmp_path, variant, width_dbu: int, gap_dbu: int) -> dict:
    """``run_drc`` over the two-bar layout, resolved for ``variant`` (``None``
    passes no PDK flags at all)."""
    path = _two_metal5_bars(tmp_path, width_dbu, gap_dbu)
    if variant is None:
        return run_drc(path, "gf180mcu")
    return run_drc(
        path, "gf180mcu", pdk_variant=variant, pdk_root=_install(tmp_path, variant)
    )


@pytest.mark.parametrize("variant", FIVE_METAL_VARIANTS)
@pytest.mark.parametrize(
    "width_dbu,gap_dbu,rule_counts",
    [(280, 280, _TWO_BAR_COUNTS), (440, 460, {})],
    ids=["0.28um-bars-violate", "0.44um-0.46um-control-clean"],
)
def test_5lm_variant_grades_metal5_as_metaltop(
    tmp_path, variant, width_dbu, gap_dbu, rule_counts
):
    """With a resolved 5LM variant, Metal5 is held to ``MT.1`` 0.44 um and
    ``MT.2a`` 0.46 um: two width findings and one spacing finding on the
    issue's 0.28 um bars, and a clean 0.44 um/0.46 um control."""
    report = _run_as(tmp_path, variant, width_dbu, gap_dbu)

    assert report["rule_counts"] == rule_counts
    assert report["status"] == ("violations" if rule_counts else "clean")
    assert {violation["rule"] for violation in report["violations"]} == set(rule_counts)
    assert {violation["layer"] for violation in report["violations"]} <= {"Metal5"}
    assert report["provenance"]["pdk"]["name"] == variant


@pytest.mark.parametrize("variant", FIVE_METAL_VARIANTS)
def test_5lm_report_names_the_rebound_rules_with_their_provenance(tmp_path, variant):
    """Both rules move out of ``inapplicable`` into ``rules_checked``, and
    ``coverage.variant_rules`` records the layer, threshold and official
    ``MT.*`` id each ran under -- on a clean control as well as a violation."""
    for width_dbu, gap_dbu in ((280, 280), (440, 460)):
        coverage = _run_as(tmp_path, variant, width_dbu, gap_dbu)["coverage"]

        assert {"metaltop.width.1", "metaltop.space.1"} <= set(
            coverage["rules_checked"]
        )
        assert not {"metaltop.width.1", "metaltop.space.1"} & {
            record["id"] for record in coverage["inapplicable"]
        }
        assert coverage["variant_rules"] == VARIANT_RULES


@pytest.mark.parametrize("variant", FIVE_METAL_VARIANTS)
def test_rebound_deck_keeps_rule_identity_and_provenance(variant):
    """The rebind changes only the layer, threshold and description of the
    two rules: ids, deck order, scope and the ``MT.1``/``MT.2a`` citation the
    static deck carries are kept, and every other rule object is the static
    deck's own, so ``--rules`` selectors, waivers and the native crosscheck
    keep naming the same rules."""
    static = get_deck("gf180mcu")

    rebound = get_deck("gf180mcu", pdk_variant=variant)

    assert [rule.id for rule in rebound] == [rule.id for rule in static]
    for base, rule in zip(static, rebound, strict=True):
        if base.id not in _METALTOP_THRESHOLD_DBU:
            assert rule is base
            continue
        assert (rule.layer, rule.threshold_dbu) == (
            METAL5,
            _METALTOP_THRESHOLD_DBU[base.id][1],
        )
        assert (rule.check, rule.scope, rule.provenance) == (
            base.check,
            base.scope,
            base.provenance,
        )
        assert rule.provenance.rule_id == _METALTOP_RULES[base.id]


@pytest.mark.parametrize("variant", UNBOUND_VARIANTS)
def test_static_deck_is_unchanged_outside_the_5lm_variants(tmp_path, variant):
    """No variant, or a 3LM/4LM one, keeps the existing checks: the MetalTop
    rules stay on 53/0 at the 6K column, so Metal5 is graded by ``metal5.*``
    alone and both ``MT.*`` rules read as inapplicable, exactly as before."""
    report = _run_as(tmp_path, variant, 280, 280)

    assert (report["status"], report["rule_counts"]) == ("clean", {})
    assert "variant_rules" not in report["coverage"]
    assert {"metaltop.width.1", "metaltop.space.1"} <= {
        record["id"] for record in report["coverage"]["inapplicable"]
    }
    assert get_deck("gf180mcu", pdk_variant=variant) is get_deck("gf180mcu")
    for rule in get_deck("gf180mcu"):
        if rule.id in _METALTOP_THRESHOLD_DBU:
            assert (rule.layer, rule.threshold_dbu) == (
                (53, 0),
                _METALTOP_THRESHOLD_DBU[rule.id][0],
            )


def test_cli_pdk_root_alone_resolves_the_rebind(tmp_path, capsys):
    """``klt drc --pdk-root`` with only ``gf180mcuD`` installed resolves the
    deck family's one variant and exits 3 on the two-bar layout."""
    path = _two_metal5_bars(tmp_path, 280, 280)
    root = _install(tmp_path, "gf180mcuD")

    exit_code = main(
        ["drc", path, "--deck", "gf180mcu", "--pdk-root", root, "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 3
    assert report["rule_counts"] == _TWO_BAR_COUNTS
    assert report["coverage"]["variant_rules"] == VARIANT_RULES
    assert report["provenance"]["pdk"]["name"] == "gf180mcuD"


def test_cli_pdk_env_selects_the_rebind(tmp_path, capsys, monkeypatch):
    """With ``--pdk-root``, ``$PDK`` pins the variant: over a root holding
    gf180mcuA and gf180mcuD, the lowest variant is clean and the
    environment's choice is the one that binds."""
    path = _two_metal5_bars(tmp_path, 280, 280)
    root = _install(tmp_path, "gf180mcuA", "gf180mcuD")
    argv = ["drc", path, "--deck", "gf180mcu", "--pdk-root", root, "--format", "json"]

    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "clean"
    monkeypatch.setenv("PDK", "gf180mcuD")

    assert main(argv) == 3
    assert json.loads(capsys.readouterr().out)["rule_counts"] == _TWO_BAR_COUNTS


def test_cli_pdk_env_without_pdk_flags_rebinds_nothing(tmp_path, capsys, monkeypatch):
    """``$PDK``/``$PDK_ROOT`` alone resolve no PDK: the static deck runs, so
    the two-bar layout reads ``clean`` even though the environment names a
    5LM variant. ``--pdk-root`` is what makes ``$PDK`` count."""
    path = _two_metal5_bars(tmp_path, 280, 280)
    monkeypatch.setenv("PDK_ROOT", _install(tmp_path, "gf180mcuD"))
    monkeypatch.setenv("PDK", "gf180mcuD")

    exit_code = main(["drc", path, "--deck", "gf180mcu", "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert (report["status"], report["rule_counts"]) == ("clean", {})
    assert report["provenance"]["pdk"] is None
    assert "variant_rules" not in report["coverage"]


def test_rebound_report_conforms_to_the_response_schema(tmp_path):
    """``coverage.variant_rules`` is additive: the report still validates
    against the published ``drc-response.schema.json``."""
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

    validator.validate(_run_as(tmp_path, "gf180mcuD", 280, 280))
    validator.validate(_run_as(tmp_path, "gf180mcuD", 440, 460))
