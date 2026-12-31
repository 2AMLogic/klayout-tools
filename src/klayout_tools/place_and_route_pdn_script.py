"""OpenROAD Tcl for the standard-cell power delivery grid."""

from __future__ import annotations

import re
from typing import Any


def _pdn_instances_arg(instance: str) -> str:
    """Convert an OpenROAD db instance name to a `define_pdn_grid -instances`
    argument that selects that instance and no other (issues #4715, #12384;
    live-verified, see docs/cli/place-and-route.md).

    Unlike `place_macro -macro_name` (a literal db name), `-instances` is a
    Tcl list of regular expressions, each run unanchored over every instance
    name (pdngen's `get_insts` is `regexp $pattern [$inst getName]`). So the
    name is regex-escaped (a backslash before each of
    `\\ ^ $ . | ? * + ( ) [ ] { }`) and anchored with `^...$`, then every
    backslash is doubled for the list parse. A db name `g\\[0\\]` therefore
    becomes six backslashes before each bracket.
    """
    literal = re.sub(r"([\\^$.|?*+()\[\]{}])", r"\\\1", instance)
    return f"^{literal}$".replace("\\", "\\\\")


def _pdn_connect_spec(
    power: dict[str, Any], lower_layer: str, upper_layer: str
) -> dict[str, Any]:
    """Returns the via-stack tuning actually applied to the
    ``add_pdn_connect`` between ``lower_layer`` and ``upper_layer`` (issue
    #1133): the caller's own ``power["connects"]`` entry for that pair when
    one was given (already validated by :func:`_validate_power`), or the
    default "no tuning" shape otherwise. Both :func:`_power_delivery_lines`
    (Tcl generation) and the response's own ``power.connects`` echo (see
    :func:`run_place_and_route`) build from this single lookup, so the two
    can never drift apart."""
    for connect in power.get("connects", []):
        if tuple(connect["layers"]) == (lower_layer, upper_layer):
            return connect
    return {
        "layers": [lower_layer, upper_layer],
        "max_columns": None,
        "ongrid": None,
        "split_cuts": None,
    }


def _pdn_connects_applied(power: dict[str, Any]) -> list[dict[str, Any]]:
    """The ``add_pdn_connect`` tuning actually applied for every consecutive
    strap pair (issue #1133) -- one entry per pair, in the same order
    :func:`_power_delivery_lines` emits them. Used to build the response's
    ``power.connects`` echo."""
    straps = power["straps"]
    return [
        _pdn_connect_spec(power, lower["layer"], upper["layer"])
        for lower, upper in zip(straps, straps[1:], strict=False)
    ]


def _pdn_stripe_call(strap: dict[str, Any]) -> str:
    """The ``add_pdn_stripe`` Tcl for one validated ``request.power.straps[]``
    entry: ``-spacing`` only when ``strap["spacing_um"]`` was given (issue
    #1133), then ``-followpins`` and ``-extend_to_boundary`` (issue #9946)
    only when that strap asked for them. Flag order (``-width`` ->
    ``-spacing`` -> ``-pitch`` -> ``-offset``) matches real platform PDN
    configs verbatim -- e.g. gf180's own ``pdn_grid_strategy_9t_6M.cfg``:
    ``add_pdn_stripe -layer {Metal4} -width {4.480} -spacing {0.56}
    -pitch {44.8} -offset {22.4}``.
    """
    call = (
        f"add_pdn_stripe -grid {{grid}} -layer {{{strap['layer']}}} "
        f"-width {{{strap['width_um']}}}"
    )
    if strap["spacing_um"] is not None:
        call += f" -spacing {{{strap['spacing_um']}}}"
    call += f" -pitch {{{strap['pitch_um']}}} -offset {{{strap['offset_um']}}}"
    if strap["followpins"]:
        call += " -followpins"
    if strap["extend_to_boundary"]:
        call += " -extend_to_boundary"
    return call


def _standard_cell_pdn_lines(power: dict[str, Any]) -> list[str]:
    """Builds a single flat standard-cell PDN grid from ``power["straps"]``
    (already validated/normalized by :func:`_validate_power`): one
    ``add_pdn_stripe`` per strap (:func:`_pdn_stripe_call`, which adds
    ``-spacing`` for a given ``spacing_um`` -- issue #1133 -- and
    ``-extend_to_boundary`` as the last token when
    ``strap["extend_to_boundary"]`` is set -- issue #9946, the opt-in that
    carries a strap out to the die bounds so abutting copies of a block
    share one supply), ``add_pdn_connect`` between each consecutive
    pair (in the order the request lists them -- matching every real ORFS
    platform's own pdn config, whose stripes are always listed bottom-to-top
    with each pair connected to its immediate neighbor only; via-stack
    tuning -- ``-max_columns``/``-ongrid``/``-split_cuts`` -- comes from
    ``power["connects"]`` via :func:`_pdn_connect_spec` when the caller gave
    a matching entry, issue #1133), and a ``define_pdn_grid -pins`` naming
    the *last* (topmost) strap's own layer -- the layer a block-level
    caller's own P/G pins land on.
    """
    straps = power["straps"]
    top_layer = straps[-1]["layer"]
    lines = [
        f"define_pdn_grid -name {{grid}} -voltage_domains {{CORE}} "
        f"-pins {{{top_layer}}}"
    ]
    lines += [_pdn_stripe_call(strap) for strap in straps]
    for connect_spec in _pdn_connects_applied(power):
        lower, upper = connect_spec["layers"]
        connect_call = f"add_pdn_connect -grid {{grid}} -layers {{{lower} {upper}}}"
        if connect_spec["max_columns"] is not None:
            connect_call += f" -max_columns {{{connect_spec['max_columns']}}}"
        if connect_spec["ongrid"]:
            connect_call += f" -ongrid {{{' '.join(connect_spec['ongrid'])}}}"
        if connect_spec["split_cuts"] is not None:
            split_cuts = connect_spec["split_cuts"]
            connect_call += (
                f" -split_cuts {{{split_cuts['layer']} {split_cuts['width_um']}}}"
            )
        lines.append(connect_call)
    return lines
