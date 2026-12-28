"""Per-net / per-leg ``layer_role`` resolution for ``klt gen-compose``
(#1655): :mod:`klayout_tools.gen_compose_layer_override`, the two closures
lifted out of ``compose()`` (issue #8250, the first PR of that split).

Until #8250 both functions were nested in ``compose()`` and reachable only
through a whole composition -- which is what ``tests/test_gen_compose.py``'s
own per-net / per-leg ``layer_role`` tests still cover, unmodified, for the
``compose()`` wiring. These are the direct unit tests: each function needs
only a variant name and the shipped curated decks, no PDK install.
"""

import pytest

from klayout_tools import gen_compose_layer_override as layer_override
from klayout_tools.gen_compose import GenComposeError
from klayout_tools.gen_compose_layer_rules import resolve_route_layer

# gf180mcu's metal2 floor (0.28um) is stricter than metal1's (0.23um): the
# pair #1620 was fixed on, reused here per net. `_WHERE` is the exact
# `where` string `compose()` builds for a connectivity entry's own field.
_VARIANT = "gf180mcuD"
_PDK = {"variant": _VARIANT}
_METAL1 = (34, 0)  # resolve_route_layer("gf180mcuD", "metal")
_METAL2 = (36, 0)  # resolve_route_layer("gf180mcuD", "metal2")
_WHERE = "request.connectivity[0] (net 'DBUS').width_um"


def test_effective_width_um_passes_at_or_above_the_floor():
    # The inherited width is returned as drawn -- checked, never clamped
    # up to the floor or down to it -- and an explicit `width_um` wins
    # over whatever was inherited.
    assert layer_override.effective_width_um(_PDK, _METAL2, None, 0.28, _WHERE) == 0.28
    assert layer_override.effective_width_um(_PDK, _METAL2, None, 0.3, _WHERE) == 0.3
    assert layer_override.effective_width_um(_PDK, _METAL2, 0.5, 0.3, _WHERE) == 0.5
    assert layer_override.effective_width_um(_PDK, _METAL2, 0.28, 0.3, _WHERE) == 0.28


def test_effective_width_um_passes_when_the_layer_has_no_width_rule():
    # A plane the deck has no plain width rule for (`min_width_um_for_layer`
    # -> None), or no plane at all (`None`), degrades the check to a no-op
    # exactly as it did inside `compose()` -- the width is inherited or
    # requested as given, on either family.
    assert layer_override.effective_width_um(_PDK, (67, 20), None, 0.01, _WHERE) == 0.01
    assert layer_override.effective_width_um(_PDK, None, 0.05, 0.3, _WHERE) == 0.05
    assert (
        layer_override.effective_width_um(
            {"variant": "sky130A"}, (81, 0), None, 0.01, _WHERE
        )
        == 0.01
    )


def test_effective_width_um_rejects_an_inherited_width_below_the_floor():
    # The #1620 guarantee per net: an inherited `routing.width_um` that
    # does not clear the *named* plane's stricter floor is an application
    # error naming this entry's own `width_um` as the fix -- never a silent
    # widening of the primary plane for every net. Message verbatim.
    with pytest.raises(GenComposeError) as excinfo:
        layer_override.effective_width_um(_PDK, _METAL2, None, 0.23, _WHERE)
    assert str(excinfo.value) == (
        "the layer this entry routes on has a stricter PDK deck minimum width "
        "('metal2.width.1', >= 0.28um) than the inherited routing width "
        "(0.23um) -- set request.connectivity[0] (net 'DBUS').width_um rather "
        "than widening routing.width_um for every net"
    )


def test_effective_width_um_rejects_an_explicit_width_below_the_floor():
    # An entry's own `width_um` below the plane's floor is rejected naming
    # the field, the offending value and the deck's own rule id -- the same
    # rejection `routing.width_um` gets. Message verbatim.
    with pytest.raises(GenComposeError) as excinfo:
        layer_override.effective_width_um(_PDK, _METAL2, 0.1, 0.3, _WHERE)
    assert str(excinfo.value) == (
        "request.connectivity[0] (net 'DBUS').width_um (0.1um) is narrower than "
        "the resolved PDK deck's own minimum width for the layer this entry "
        "routes on -- 'metal2.width.1' requires >= 0.28um"
    )


def test_effective_width_um_treats_an_explicit_zero_as_a_width_not_an_omission():
    # Only `None` means "inherit": an explicit 0.0 is that entry's own
    # (sub-floor) width and gets the explicit-width rejection for it, not
    # the inherited-width one and never a silent fallback to `inherited_um`.
    with pytest.raises(GenComposeError) as excinfo:
        layer_override.effective_width_um(_PDK, _METAL2, 0.0, 0.3, _WHERE)
    message = str(excinfo.value)
    assert message.startswith(f"{_WHERE} (0.0um) is narrower than")
    assert "inherited routing width" not in message


@pytest.mark.parametrize(
    ("variant", "layer", "rule_id", "floor_um"),
    [
        ("gf180mcuD", (36, 0), "metal2.width.1", 0.28),
        ("sky130A", (72, 20), "met5.width.1", 1.6),
    ],
)
def test_effective_width_um_floors_against_the_variants_own_deck(
    variant, layer, rule_id, floor_um
):
    # The floor is looked up per variant in the curated deck `klt drc`
    # judges with, for whichever plane the entry actually routes on: the
    # sky130 default li1 routing width (0.17um) is legal on li1 and on
    # gf180mcu metal1, and is refused by name on each family's stricter
    # plane -- and accepted at exactly that plane's floor.
    pdk = {"variant": variant}
    where = "request.connectivity[1].legs[0].width_um"
    assert (
        layer_override.effective_width_um(pdk, layer, None, floor_um, where) == floor_um
    )
    with pytest.raises(GenComposeError) as excinfo:
        layer_override.effective_width_um(pdk, layer, None, 0.17, where)
    assert str(excinfo.value) == (
        "the layer this entry routes on has a stricter PDK deck minimum width "
        f"('{rule_id}', >= {floor_um}um) than the inherited routing width "
        f"(0.17um) -- set {where} rather than widening routing.width_um for "
        "every net"
    )


def test_resolve_override_layer_resolves_through_the_request_level_role_table():
    # A per-net role resolves through the same table `routing.layer_role`
    # does, on both shipped families: never a private map.
    for variant, roles in (
        ("gf180mcuD", ("metal", "metal2", "metal3", "top_metal")),
        ("sky130A", ("metal", "metal2", "metal3", "metal4", "top_metal")),
    ):
        pdk = {"variant": variant}
        for role in roles:
            assert layer_override.resolve_override_layer(pdk, role, _WHERE, {}) == (
                resolve_route_layer(variant, role)
            )


def test_resolve_override_layer_memoizes_each_role_once(monkeypatch):
    # The caller's dict is the memo: a role is resolved (deck lookup) once
    # per dict, however many nets, legs, waypoints or pin requests name it,
    # and a role not yet in the dict is resolved on its own.
    resolved: list[str] = []
    real_resolve = layer_override.resolve_route_layer

    def _counting_resolve(variant, role):
        resolved.append(role)
        return real_resolve(variant, role)

    monkeypatch.setattr(layer_override, "resolve_route_layer", _counting_resolve)
    cache: dict[str, tuple[int, int]] = {}
    assert (
        layer_override.resolve_override_layer(_PDK, "metal2", _WHERE, cache) == _METAL2
    )
    assert (
        layer_override.resolve_override_layer(
            _PDK, "metal2", "request.connectivity[1].layer_role", cache
        )
        == _METAL2
    )
    assert resolved == ["metal2"]
    assert (
        layer_override.resolve_override_layer(_PDK, "metal", _WHERE, cache) == _METAL1
    )
    assert resolved == ["metal2", "metal"]
    assert cache == {"metal2": _METAL2, "metal": _METAL1}
    # A different caller-owned dict is a different memo (one per request).
    other: dict[str, tuple[int, int]] = {}
    assert layer_override.resolve_override_layer(_PDK, "metal2", _WHERE, other) == (
        _METAL2
    )
    assert resolved == ["metal2", "metal", "metal2"]


def test_resolve_override_layer_relabels_the_unknown_role_error():
    # An unknown per-net role is the request-level resolver's own error,
    # verbatim except that the caller's field replaces `routing.layer_role`
    # -- and the failed role is not memoized, so nothing is poisoned.
    where = "request.connectivity[0] (net 'DBUS').layer_role"
    cache: dict[str, tuple[int, int]] = {}
    with pytest.raises(GenComposeError) as excinfo:
        layer_override.resolve_override_layer(_PDK, "not-a-real-role", where, cache)
    with pytest.raises(GenComposeError) as request_level:
        resolve_route_layer(_VARIANT, "not-a-real-role")
    message = str(excinfo.value)
    assert message == str(request_level.value).replace("routing.layer_role", where)
    assert message.startswith(
        f"{where} 'not-a-real-role' is not a known layer role for PDK family "
        "'gf180mcu' -- available: "
    )
    assert "routing.layer_role" not in message
    assert isinstance(excinfo.value.__cause__, GenComposeError)
    assert cache == {}
