"""MetalTop ``MT.1``/``MT.2a`` on the built stack's top metal in the curated
gf180mcu deck (issues #10758, #10794).

``MT.1``/``MT.2a`` govern the top metal of whichever stack was built, and the
foundry deck measures it at 0.44 um / 0.46 um on every variant that selects
the 9K or 11K MetalTop thickness: Metal4 on ``gf180mcuB`` (4LM), Metal5 on
``gf180mcuC``/``gf180mcuD`` (5LM) and MetalTop on ``gf180mcuE``/``gf180mcuF``
(6LM); ``TOP_METAL`` pairs each with the thickness option the PDK deck's
``options.rb`` selects. The static curated deck carries both rules on MetalTop
(53/0) at the 6K column -- a value no named variant selects, on a layer only
6LM draws -- so Metal4 and Metal5 were graded by ``metal4.*``/``metal5.*``
(0.28 um) alone and a drawn MetalTop was graded at 0.36/0.38 um: a 0.28 um
top-metal route read ``clean`` with both ``MT.*`` rules listed as ordinary
inapplicable work.

These tests pin the corrected verdict through ``run_drc`` and the CLI. With a
resolved variant whose top metal the deck binds, the issue's two-bar layout
reports two width findings and one spacing finding, a layout just below each
foundry limit fails and one exactly at it is clean, and
``coverage.variant_rules`` names the rebound rules with their ``MT.*`` source
ids. They also pin what must *not* change -- no variant, or ``gf180mcuA``,
reports the violations it did before -- and that such a run then says so in
``coverage.unbound_variant_rules``. Every install is fabricated and every
layout is drawn here at 1 nm dbu, so no installed PDK is needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.decks import get_deck, get_layer_names
from klayout_tools.decks.variant_rules import get_variant_rules
from klayout_tools.drc import run_drc

pytestmark = pytest.mark.usefixtures("pdk_isolation")

METAL4 = (46, 0)
METAL5 = (81, 0)
METALTOP = (53, 0)

TOP_METAL = {
    "gf180mcuB": (METAL4, "11K"),
    "gf180mcuC": (METAL5, "9K"),
    "gf180mcuD": (METAL5, "11K"),
    "gf180mcuE": (METALTOP, "9K"),
    "gf180mcuF": (METALTOP, "9K"),
}
BOUND_VARIANTS = tuple(TOP_METAL)
UNBOUND_VARIANTS = (None, "gf180mcuA")

#: rule id -> the official DRM rule id the deck cites for it.
_METALTOP_RULES = {"metaltop.width.1": "MT.1", "metaltop.space.1": "MT.2a"}
VARIANT_RULE_IDS = frozenset(_METALTOP_RULES)
#: rule id -> (static-deck threshold on 53/0, bound threshold), in dbu.
_METALTOP_THRESHOLD_DBU = {
    "metaltop.width.1": (360, 440),
    "metaltop.space.1": (380, 460),
}
_TWO_BAR_COUNTS = {"metaltop.space.1": 1, "metaltop.width.1": 2}

_FOUNDRY_LIMIT_CASES = {
    (439, 2000): {"metaltop.width.1": 2},
    (440, 2000): {},
    (600, 459): {"metaltop.space.1": 1},
    (600, 460): {},
}


def _two_bars(tmp_path, layer, width_dbu, gap_dbu) -> str:
    """Two bars on ``layer`` alone: ``width_dbu`` wide and 5 um tall,
    ``gap_dbu`` apart."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    shapes = top.shapes(layout.layer(*layer))
    shapes.insert(kdb.Box(0, 0, width_dbu, 5000))
    shapes.insert(kdb.Box(width_dbu + gap_dbu, 0, 2 * width_dbu + gap_dbu, 5000))
    path = tmp_path / f"bars_{layer[0]}_{width_dbu}_{gap_dbu}.gds"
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


def _run_as(
    tmp_path, variant, width_dbu, gap_dbu, layer=METAL5, deck: str = "gf180mcu"
) -> dict:
    """``run_drc`` over the two-bar layout on ``layer``, resolved for
    ``variant`` (``None`` passes no PDK flags at all)."""
    path = _two_bars(tmp_path, layer, width_dbu, gap_dbu)
    if variant is None:
        return run_drc(path, deck)
    return run_drc(
        path, deck, pdk_variant=variant, pdk_root=_install(tmp_path, variant)
    )


def _on_top_metal(tmp_path, variant, width_dbu, gap_dbu) -> dict:
    """``_run_as`` on ``variant``'s own top metal (MetalTop when unbound)."""
    layer = TOP_METAL.get(variant, (METALTOP,))[0]
    return _run_as(tmp_path, variant, width_dbu, gap_dbu, layer=layer)


_NO_PDK_NOTE = (
    "No PDK variant was resolved, so the top metal of the built stack is "
    "unknown: Metal3, Metal4 and Metal5 are not checked against MT.1/MT.2a, "
    "and a drawn MetalTop is checked at the static 6K values, which no "
    "gf180mcu variant selects."
)
_GF180MCUA_NOTE = (
    "gf180mcuA is a 3LM stack at 30K: its top metal, Metal3 (42/0), is held "
    "by the foundry deck to the MT30.* rules, which this deck does not "
    "model, so MT.1/MT.2a do not apply to it."
)


def _records(layer: str, bound: bool, **extra) -> list[dict]:
    """``variant_rules``-shaped records, in rule order: the bound thresholds
    on ``layer``, or the static deck's when ``bound`` is false."""
    return [
        {
            "rule": rule_id,
            "layer": layer,
            "threshold_um": _METALTOP_THRESHOLD_DBU[rule_id][bound] / 1000,
            "source_rule": _METALTOP_RULES[rule_id],
            **extra,
        }
        for rule_id in ("metaltop.space.1", "metaltop.width.1")
    ]


def _unbound_records(reason: str, note: str) -> list[dict]:
    """The ``unbound_variant_rules`` of a run that bound nothing."""
    return _records("53/0", False, reason=reason, description=note)


def _layer_str(layer) -> str:
    return f"{layer[0]}/{layer[1]}"


@pytest.mark.parametrize("variant", BOUND_VARIANTS)
@pytest.mark.parametrize(
    "width_dbu,gap_dbu,rule_counts",
    [(280, 280, _TWO_BAR_COUNTS), (440, 460, {})],
    ids=["0.28um-bars-violate", "0.44um-0.46um-control-clean"],
)
def test_bound_variant_grades_its_top_metal(
    tmp_path, variant, width_dbu, gap_dbu, rule_counts
):
    """With a resolved variant, its top metal is held to ``MT.1`` 0.44 um and
    ``MT.2a`` 0.46 um: two width findings and one spacing finding on the
    issue's 0.28 um bars, and a clean 0.44 um/0.46 um control."""
    report = _on_top_metal(tmp_path, variant, width_dbu, gap_dbu)
    layer_names = get_layer_names("gf180mcu")

    assert report["rule_counts"] == rule_counts
    assert report["status"] == ("violations" if rule_counts else "clean")
    assert {violation["rule"] for violation in report["violations"]} == set(rule_counts)
    assert {violation["layer"] for violation in report["violations"]} == (
        {layer_names[TOP_METAL[variant][0]]} if rule_counts else set()
    )


@pytest.mark.parametrize("variant", BOUND_VARIANTS)
@pytest.mark.parametrize(
    "bars,expected",
    sorted(_FOUNDRY_LIMIT_CASES.items()),
    ids=["width-0.439um", "width-0.44um", "space-0.459um", "space-0.46um"],
)
def test_at_the_foundry_limits_matches_the_pdk_deck(tmp_path, variant, bars, expected):
    """Bars just below a limit fail it and bars exactly at it pass, with the
    ``MT.1``/``MT.2a`` counts the PDK's own deck gives (``klt drc --engine
    klayout --pdk gf180mcuB --deck-var variant=<variant>`` over the open_pdks
    ``f6eeac7d`` install, KLayout 0.30.12, 2026-12-24). The width cases keep
    a 2 um gap and the spacing cases 0.60 um bars, so only the limit under
    test can fail."""
    report = _on_top_metal(tmp_path, variant, *bars)

    top_metal_counts = {
        rule: count
        for rule, count in report["rule_counts"].items()
        if rule in _METALTOP_RULES
    }
    assert top_metal_counts == expected
    if not expected:
        assert (report["status"], report["rule_counts"]) == ("clean", {})


@pytest.mark.parametrize("variant", BOUND_VARIANTS)
def test_report_names_the_rebound_rules_with_their_provenance(tmp_path, variant):
    """Both rules move out of ``inapplicable`` into ``rules_checked``, and
    ``coverage.variant_rules`` records the layer, threshold and official
    ``MT.*`` id each ran under -- on a clean control as well as a violation."""
    for width_dbu, gap_dbu in ((280, 280), (440, 460)):
        coverage = _on_top_metal(tmp_path, variant, width_dbu, gap_dbu)["coverage"]

        assert {"metaltop.width.1", "metaltop.space.1"} <= set(
            coverage["rules_checked"]
        )
        assert not {"metaltop.width.1", "metaltop.space.1"} & {
            record["id"] for record in coverage["inapplicable"]
        }
        assert coverage["variant_rules"] == _records(
            _layer_str(TOP_METAL[variant][0]), True
        )


@pytest.mark.parametrize("variant", BOUND_VARIANTS)
def test_rebound_deck_keeps_rule_identity_and_provenance(variant):
    """The rebind changes only the layer, threshold and description of the
    two rules: ids, deck order, scope and the ``MT.1``/``MT.2a`` citation the
    static deck carries are kept, and every other rule object is the static
    deck's own, so ``--rules`` selectors, waivers and the native crosscheck
    keep naming the same rules. The description follows the variant."""
    static = get_deck("gf180mcu")
    plane, thickness = TOP_METAL[variant]

    rebound = get_deck("gf180mcu", pdk_variant=variant)

    assert [rule.id for rule in rebound] == [rule.id for rule in static]
    for base, rule in zip(static, rebound, strict=True):
        if base.id not in _METALTOP_THRESHOLD_DBU:
            assert rule is base
            continue
        assert (rule.layer, rule.threshold_dbu) == (
            plane,
            _METALTOP_THRESHOLD_DBU[base.id][1],
        )
        assert (rule.check, rule.scope, rule.provenance) == (
            base.check,
            base.scope,
            base.provenance,
        )
        assert rule.provenance.rule_id == _METALTOP_RULES[base.id]
        assert get_layer_names("gf180mcu")[plane] in rule.description
        assert thickness in rule.description


@pytest.mark.parametrize("variant", UNBOUND_VARIANTS)
def test_static_deck_is_unchanged_without_a_bound_variant(tmp_path, variant):
    """No variant, or ``gf180mcuA``, reports what it did before: the MetalTop
    rules stay on 53/0 at the 6K column, so Metal5 is graded by ``metal5.*``
    alone and a 0.28 um top-metal route reads ``clean`` with both ``MT.*``
    rules listed as inapplicable."""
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
                METALTOP,
                _METALTOP_THRESHOLD_DBU[rule.id][0],
            )


@pytest.mark.parametrize("layer", [METAL5, METALTOP], ids=["Metal5", "MetalTop"])
@pytest.mark.parametrize(
    "variant,reason,note",
    [
        (None, "variant_unknown", _NO_PDK_NOTE),
        ("gf180mcuA", "variant_unbound", _GF180MCUA_NOTE),
    ],
    ids=["no-pdk", "gf180mcuA"],
)
def test_unbound_variant_rules_say_the_top_metal_limits_were_not_applied(
    tmp_path, variant, reason, note, layer
):
    """A run that bound no top metal states it, with why: one record per
    variant rule, naming the layer and value it kept and the official id.
    It is there for a drawn MetalTop too, where the static rules run and read
    as checked, and the violations are the run's own as before."""
    report = _run_as(tmp_path, variant, 280, 280, layer=layer)

    assert report["coverage"]["unbound_variant_rules"] == _unbound_records(reason, note)
    assert report["rule_counts"] == (_TWO_BAR_COUNTS if layer == METALTOP else {})
    if layer == METALTOP:
        assert {"metaltop.width.1", "metaltop.space.1"} <= set(
            report["coverage"]["rules_checked"]
        )


@pytest.mark.parametrize("variant", BOUND_VARIANTS)
def test_a_bound_variant_carries_no_unbound_disclosure(tmp_path, variant):
    """A run that bound the top metal says nothing about unbound rules:
    ``coverage.variant_rules`` is what tells the reader the limits applied."""
    coverage = _on_top_metal(tmp_path, variant, 280, 280)["coverage"]

    assert "unbound_variant_rules" not in coverage
    assert coverage["variant_rules"] == _records(
        _layer_str(TOP_METAL[variant][0]), True
    )


def test_a_deck_without_variant_rules_carries_no_disclosure_either(tmp_path):
    """sky130 has no variant-dependent rule, and a deck name with no module
    of its own -- a rule table a caller supplies under such a name -- has no
    deck to declare any: neither gains a key."""
    path = _two_bars(tmp_path, (68, 20), 500, 500)  # met1 drawing

    coverage = run_drc(path, "sky130")["coverage"]

    assert "unbound_variant_rules" not in coverage
    assert "variant_rules" not in coverage
    assert get_variant_rules("sky130") is None
    assert get_variant_rules("synthetic") is None


@pytest.mark.parametrize(
    "variant", (*BOUND_VARIANTS, *UNBOUND_VARIANTS), ids=lambda v: v or "no-pdk"
)
def test_every_variant_rule_is_rebound_or_disclosed(tmp_path, variant):
    """No variant-dependent rule can fall between the two reports: each is
    either rebound to the resolved variant or named as left unbound."""
    coverage = _run_as(tmp_path, variant, 280, 280, layer=METALTOP)["coverage"]
    bound = {record["rule"] for record in coverage.get("variant_rules", [])}
    unbound = {record["rule"] for record in coverage.get("unbound_variant_rules", [])}

    assert not bound & unbound
    assert bound | unbound == VARIANT_RULE_IDS
    assert bool(bound) == (variant in TOP_METAL)


def test_the_deck_declares_its_variant_rules_and_a_note_for_any_unbound_variant():
    """The declared scope is exactly the rule set the rebind changes, and the
    note covers a resolved variant the deck has no entry for -- a name it
    has never heard of included -- rather than failing the run."""
    hook = get_variant_rules("gf180mcu")

    assert hook.ids == VARIANT_RULE_IDS
    assert {rule.id for rule in get_deck("gf180mcu")} >= hook.ids
    assert hook.unbound_note(None) == _NO_PDK_NOTE
    assert hook.unbound_note("gf180mcuA") == _GF180MCUA_NOTE
    assert "gf180mcuX" in hook.unbound_note("gf180mcuX")


def test_cli_pdk_root_alone_resolves_the_rebind(tmp_path, capsys):
    """``klt drc --pdk-root`` with only ``gf180mcuD`` installed resolves the
    deck family's one variant and exits 3 on the two-bar layout."""
    path = _two_bars(tmp_path, METAL5, 280, 280)
    root = _install(tmp_path, "gf180mcuD")

    exit_code = main(
        ["drc", path, "--deck", "gf180mcu", "--pdk-root", root, "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 3
    assert report["rule_counts"] == _TWO_BAR_COUNTS
    assert report["coverage"]["variant_rules"] == _records("81/0", True)
    assert report["provenance"]["pdk"]["name"] == "gf180mcuD"


def test_cli_pdk_env_selects_the_rebind(tmp_path, capsys, monkeypatch):
    """With ``--pdk-root``, ``$PDK`` pins the variant: over a root holding
    gf180mcuA and gf180mcuD, the lowest variant is clean and says its top
    metal was not bound; the environment's choice is the one that binds."""
    path = _two_bars(tmp_path, METAL5, 280, 280)
    root = _install(tmp_path, "gf180mcuA", "gf180mcuD")
    argv = ["drc", path, "--deck", "gf180mcu", "--pdk-root", root, "--format", "json"]

    assert main(argv) == 0
    lowest = json.loads(capsys.readouterr().out)
    assert lowest["status"] == "clean"
    assert lowest["provenance"]["pdk"]["name"] == "gf180mcuA"
    assert lowest["coverage"]["unbound_variant_rules"] == _unbound_records(
        "variant_unbound", _GF180MCUA_NOTE
    )
    monkeypatch.setenv("PDK", "gf180mcuD")

    assert main(argv) == 3
    highest = json.loads(capsys.readouterr().out)
    assert highest["rule_counts"] == _TWO_BAR_COUNTS
    assert "unbound_variant_rules" not in highest["coverage"]


def test_cli_pdk_env_without_pdk_flags_rebinds_nothing(tmp_path, capsys, monkeypatch):
    """``$PDK``/``$PDK_ROOT`` alone resolve no PDK: the static deck runs, so
    the two-bar layout reads ``clean`` even though the environment names a
    variant -- and the report says the top-metal limits were not applied.
    ``--pdk-root`` is what makes ``$PDK`` count."""
    path = _two_bars(tmp_path, METAL5, 280, 280)
    monkeypatch.setenv("PDK_ROOT", _install(tmp_path, "gf180mcuD"))
    monkeypatch.setenv("PDK", "gf180mcuD")

    exit_code = main(["drc", path, "--deck", "gf180mcu", "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert (report["status"], report["rule_counts"]) == ("clean", {})
    assert report["provenance"]["pdk"] is None
    assert "variant_rules" not in report["coverage"]
    assert report["coverage"]["unbound_variant_rules"] == _unbound_records(
        "variant_unknown", _NO_PDK_NOTE
    )


def test_text_report_warns_that_the_top_metal_was_not_bound(tmp_path, capsys):
    """The text form says it too: a ``clean`` run that bound no top metal
    prints the disclosure as a warning naming the rules and the report key."""
    path = _two_bars(tmp_path, METAL5, 280, 280)

    assert main(["drc", path, "--deck", "gf180mcu", "--format", "text"]) == 0

    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if "coverage.unbound_variant_rules" in line
    ]
    assert lines == [
        f"warning: {_NO_PDK_NOTE} (rules: metaltop.space.1, metaltop.width.1; "
        "see coverage.unbound_variant_rules)"
    ]


def test_a_bound_text_report_prints_no_such_warning(tmp_path, capsys):
    """A resolved, bound variant prints no such line: its limits applied."""
    path = _two_bars(tmp_path, METAL5, 280, 280)

    assert (
        main(
            [
                "drc",
                path,
                "--deck",
                "gf180mcu",
                "--format",
                "text",
                "--pdk-root",
                _install(tmp_path, "gf180mcuD"),
            ]
        )
        == 3
    )

    assert "unbound_variant_rules" not in capsys.readouterr().out


def _schema_validator():
    import jsonschema
    from referencing import Registry, Resource

    schemas = Path(__file__).resolve().parents[1] / "docs" / "schemas"
    schema = json.loads((schemas / "drc-response.schema.json").read_text())
    coverage = json.loads((schemas / "coverage.schema.json").read_text())
    return jsonschema.Draft202012Validator(
        schema,
        registry=Registry().with_resource(
            coverage["$id"], Resource.from_contents(coverage)
        ),
    )


@pytest.mark.parametrize("variant", [*BOUND_VARIANTS, None, "gf180mcuA"])
def test_report_conforms_to_the_response_schema(tmp_path, variant):
    """Both additive keys keep the report valid against the published
    ``drc-response.schema.json``."""
    validator = _schema_validator()

    validator.validate(_on_top_metal(tmp_path, variant, 280, 280))
    validator.validate(_on_top_metal(tmp_path, variant, 440, 460))


def test_the_published_schema_constrains_the_unbound_records(tmp_path):
    """The schema describes ``unbound_variant_rules``, so a consumer
    validating a report rejects a record whose reason is outside the two."""
    import jsonschema

    validator = _schema_validator()
    report = _run_as(tmp_path, None, 280, 280)
    report["coverage"]["unbound_variant_rules"][0]["reason"] = "because"

    with pytest.raises(jsonschema.ValidationError):
        validator.validate(report)
