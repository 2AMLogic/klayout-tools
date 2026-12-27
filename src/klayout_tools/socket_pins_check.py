"""The ``pins`` check: is each declared pin present in the layout?

A labelled entry is graded against the layout's text index by
:mod:`klayout_tools.socket_pin_match`. A ``conductor_only`` entry (issue
#10916) has no label, so it is graded here against the drawn conductor that
:mod:`klayout_tools.socket_power_ports` searches.

Split out of :mod:`klayout_tools.socket_check` to respect its per-file size
ratchet. Import-graph position: above both modules named here (the second
imports the first, so this layout test cannot live in that leaf) and below
``socket_check``, which it never imports.
"""

from __future__ import annotations

from typing import Any

from ._check_result import finish as _finish
from ._check_result import skipped as _skipped
from .socket_pin_match import _conductor_violation, _pin_violation
from .socket_power_ports import _conductor_layers, _merged_region


def _conductor_contains(
    layout: Any,
    top_cells: list[Any],
    pin: dict[str, Any],
    point: Any,
    region_cache: dict[tuple[int, int], Any],
) -> bool:
    """Whether a drawn polygon on one of ``pin``'s conductor layers contains
    ``point`` -- the polygon itself, edges inclusive, as ``klt lef-abstract``
    tests a pin's position (``_match_drawn_boxes``). The two verbs search
    different layers, so a pass here does not predict that verb's
    ``geometry_source`` (issue #11190; ``docs/cli/socket-check.md``).

    The probe only narrows the candidates: alone it also hits a conductor
    one database unit short of the point, as ``_find_port`` wants and this
    check must not."""
    import klayout.db as kdb

    probe = kdb.Region(kdb.Box(point.x - 1, point.y - 1, point.x + 1, point.y + 1))
    for layer in _conductor_layers(layout, pin):
        merged = _merged_region(layout, top_cells, layer, region_cache)
        if any(polygon.inside(point) for polygon in merged.interacting(probe).each()):
            return True
    return False


def _check_pins(
    layout: Any,
    top_cells: list[Any],
    pins: list[dict[str, Any]],
    texts_by_name: dict[str, list[dict[str, Any]]],
    region_cache: dict[tuple[int, int], Any],
) -> dict[str, Any]:
    """The ``pins`` check. ``texts_by_name`` is the layout's text index and
    ``region_cache`` the merged conductor layers, each built once per run by
    :func:`run_socket_check` and shared with the ``power_ports`` facts
    (issues #8584, #10916)."""
    import klayout.db as kdb

    if not pins:
        return _skipped("pins", "socket descriptor declares no pins")

    dbu_um = layout.dbu
    violations: list[dict[str, Any]] = []
    for pin in pins:
        if pin["conductor_only"]:
            point = kdb.Point(round(pin["x"] / dbu_um), round(pin["y"] / dbu_um))
            violation = _conductor_violation(
                pin, _conductor_contains(layout, top_cells, pin, point, region_cache)
            )
        else:
            violation = _pin_violation(pin, texts_by_name, dbu_um)
        if violation is not None:
            violations.append(violation)

    violations.sort(key=lambda v: v["pin"])
    return _finish("pins", violations)
