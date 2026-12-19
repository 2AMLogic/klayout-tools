"""One plain-layer rule lookup behind the ring strap window and compose (#9003).

``gen_ring_ports`` and ``gen_compose_layer_rules`` each carried a private
copy of ``_min_rule_um_for_layer`` with an identical body. The ring copy's
docstring called itself "the exact lookup ``compose()`` runs", but compose's
spacing path is ``_route_spacing_rule``, which substitutes the GF180
via-landing floor on the top-metal planes. Both modules now call the public
:func:`klayout_tools.gen_plain_rules.min_rule_um_for_layer`, and the ring
window keeps the deck rule ``klt drc`` judges a strap with.
"""

import ast
from pathlib import Path

import pytest

from klayout_tools import (
    gen_compose_layer_rules,
    gen_layer_tables,
    gen_plain_rules,
    gen_ring_ports,
)
from klayout_tools.decks.plain_rules import largest_plain_rule_um
from klayout_tools.gen import GenError, pdk_family
from klayout_tools.pdk_top_metal_floors import (
    TOP_METAL_LANDING_SPACE_FLOOR_RULE_ID,
    TOP_METAL_LANDING_SPACE_FLOOR_UM,
)

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "klayout_tools"
HELPER = "min_rule_um_for_layer"
RETIRED_COPIES = (
    "_min_rule_um_for_layer",
    "_min_spacing_um_for_layer",
    "_min_width_um_for_layer",
)


def _defining_modules(name: str) -> list[str]:
    paths = sorted(PACKAGE.glob("gen*.py")) + sorted((PACKAGE / "decks").glob("*.py"))
    found = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found += [
            path.relative_to(ROOT).as_posix()
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == name
        ]
    return found


def test_the_lookup_is_defined_once_in_the_gen_family():
    assert _defining_modules(HELPER) == ["src/klayout_tools/gen_plain_rules.py"]


@pytest.mark.parametrize("retired", RETIRED_COPIES)
def test_no_private_copy_survives_in_the_gen_family_or_decks(retired):
    assert _defining_modules(retired) == []


def test_the_leaf_resolves_variants_with_the_classifier_compose_imports_from_gen():
    assert gen_plain_rules.pdk_family is gen_compose_layer_rules.pdk_family
    assert gen_plain_rules.pdk_family is pdk_family


def test_ring_and_compose_modules_bind_the_shared_lookup():
    shared = gen_plain_rules.min_rule_um_for_layer

    assert gen_ring_ports.min_rule_um_for_layer is shared
    assert gen_compose_layer_rules.min_rule_um_for_layer is shared


@pytest.mark.parametrize("module", [gen_ring_ports, gen_compose_layer_rules])
@pytest.mark.parametrize("retired", RETIRED_COPIES)
def test_retired_private_names_are_gone_from_both_modules(module, retired):
    assert not hasattr(module, retired)


@pytest.mark.parametrize("plane", sorted(TOP_METAL_LANDING_SPACE_FLOOR_UM))
def test_lookup_returns_the_deck_rule_where_compose_adds_a_landing_floor(plane):
    """The lookup is the plain deck rule on every plane. On the GF180
    top-metal planes compose's own spacing path goes further and substitutes
    the via-landing floor ``MT.2a``, which no curated deck carries, so it is
    not the threshold ``klt drc`` judges a strap with."""
    variant, layer = plane
    deck_rule = largest_plain_rule_um(pdk_family(variant), layer, "space")

    assert deck_rule is not None
    assert deck_rule[0] != TOP_METAL_LANDING_SPACE_FLOOR_UM[plane]
    assert gen_ring_ports.min_rule_um_for_layer(variant, layer, "space") == deck_rule
    assert gen_compose_layer_rules._route_spacing_rule(variant, layer) == (
        TOP_METAL_LANDING_SPACE_FLOOR_UM[plane],
        TOP_METAL_LANDING_SPACE_FLOOR_RULE_ID,
    )


@pytest.mark.parametrize(
    "variant", sorted({variant for variant, _ in TOP_METAL_LANDING_SPACE_FLOOR_UM})
)
def test_ring_and_compose_spacing_agree_on_the_plane_a_ring_is_drawn_on(variant):
    """Every ring is drawn on the role table's ``metal`` layer, which is
    never a landing-floor plane, so the ring window cannot disagree with
    compose's spacing on a reported ring."""
    metal = gen_layer_tables.PDK_ROLE_LAYERS[pdk_family(variant)]["metal"]
    ring = gen_ring_ports.min_rule_um_for_layer(variant, metal, "space")

    assert ring is not None
    assert gen_compose_layer_rules._route_spacing_rule(variant, metal) == ring


def test_unresolvable_variant_or_layer_degrades_to_none():
    with pytest.raises(GenError):
        pdk_family("asap7")

    assert gen_ring_ports.min_rule_um_for_layer("asap7", (67, 20), "space") is None
    assert gen_ring_ports.min_rule_um_for_layer("sky130A", None, "width") is None
