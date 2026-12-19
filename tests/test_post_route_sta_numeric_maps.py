"""Shared numeric validation for ``klt sta`` input slews and output loads
(issue #8826).

``request.constraints.input_transition_ns`` / ``.input_transitions`` and
``.output_load_pf`` / ``.output_loads`` parse through one numeric validator
and one per-port numeric map reader in ``post_route_sta``. These tests pin,
through each caller's own entry point, the behavior the consolidation kept:
``0`` is valid, a null map entry raises the field-and-port error, the port-key
check runs before the entry's numeric check, and the direction each caller
passes is preserved -- the clock-port key an input map rejects is accepted
for an output load, whose direction the engine session checks later. They
live in their own module because ``tests/test_post_route_sta.py`` sits at its
file-size ratchet ceiling.
"""

from __future__ import annotations

from typing import Any

import pytest

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError


def _validate_numeric_maps(constraints: dict[str, Any]) -> None:
    """Both numeric-map entry points, in ``run_sta``'s validation order."""
    post_route_sta._validate_input_transitions(constraints, "clk")
    post_route_sta._validate_boundary(constraints, "clk", None, None)


def test_zero_is_a_valid_scalar_and_map_entry_for_both_maps():
    assert post_route_sta._validate_input_transitions(
        {"input_transition_ns": 0, "input_transitions": {"a": 0}}, "clk"
    ) == (0.0, {"a": 0.0})
    assert post_route_sta._validate_boundary(
        {"output_load_pf": 0, "output_loads": {"q": 0}}, "clk", None, None
    ) == {"output_load_pf": 0.0, "output_loads": {"q": 0.0}}


def test_clock_port_key_is_rejected_for_input_transitions_only():
    """The direction reaches the port-key check: the same clock-port key and
    value raise for ``input_transitions`` and load for ``output_loads``."""
    with pytest.raises(PostRouteStaError, match="must not name the clock port"):
        post_route_sta._validate_input_transitions(
            {"input_transitions": {"clk": 0}}, "clk"
        )
    assert post_route_sta._validate_boundary(
        {"output_loads": {"clk": 0}}, "clk", None, None
    ) == {"output_loads": {"clk": 0.0}}


@pytest.mark.parametrize(
    ("constraints", "message"),
    [
        (
            {"input_transitions": {"a": None}},
            r"^request\.constraints\.input_transitions\['a'\] must be a "
            r"finite non-negative number$",
        ),
        (
            {"output_loads": {"q": None}},
            r"^request\.constraints\.output_loads\['q'\] must be a finite "
            r"non-negative number$",
        ),
    ],
)
def test_numeric_map_null_entry_error_names_field_and_port(constraints, message):
    with pytest.raises(PostRouteStaError, match=message):
        _validate_numeric_maps(constraints)


@pytest.mark.parametrize(
    ("constraints", "message"),
    [
        ({"input_transitions": {"clk": None}}, "must not name the clock port"),
        ({"output_loads": {"": None}}, "non-empty port names"),
    ],
)
def test_numeric_map_checks_port_key_before_entry_value(constraints, message):
    """A bad key wins over a null value in both maps."""
    with pytest.raises(PostRouteStaError, match=message):
        _validate_numeric_maps(constraints)
