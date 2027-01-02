"""The Tcl that loads several corners' Liberty decks into one OpenROAD session,
for the repair sessions (:mod:`klayout_tools.place_and_route_corner_decks`) and
the post-route sweep (:mod:`klayout_tools.place_and_route_sta`)."""

from __future__ import annotations

from collections.abc import Sequence

from ._tcl import tcl_literal


def corner_load_lines(
    decks: Sequence[tuple[str, Sequence[str]]], *, current: str | None = None
) -> list[str]:
    """Tcl loading each ``(corner name, liberty paths)`` entry into its own
    corner, on either OpenSTA command set (issue #12383). The post-route sweep
    and the repair sessions both load through it.

    With ``define_corners``, the corners are declared first and each deck binds
    as it is read (``read_liberty -corner``). OpenROAD 26Q4 builds have neither:
    every deck is read, then ``define_scene`` binds each corner's own decks by
    the file name they were read under. The script tests for ``define_corners``
    because some builds that have it also have ``define_scene``.

    ``current`` names the corner that commands which act on a single one use.
    ``define_corners`` takes the first corner for that and ``define_scene``
    the last, so the ``define_scene`` branch selects it with ``set_scene``.
    """
    corner_lines = [
        "define_corners " + " ".join(tcl_literal(name) for name, _ in decks),
        *(
            f"read_liberty -corner {tcl_literal(name)} {tcl_literal(path)}"
            for name, paths in decks
            for path in paths
        ),
    ]
    scene_lines = [
        # A deck several corners share is read once and bound to each.
        *(
            f"read_liberty {tcl_literal(path)}"
            for path in dict.fromkeys(path for _, paths in decks for path in paths)
        ),
        # `define_scene` deletes a lone scene named "default" when the next one
        # is defined, so a corner of that name has to come last.
        *(
            f"define_scene {tcl_literal(name)} "
            f"-liberty [list {' '.join(map(tcl_literal, paths))}]"
            for name, paths in sorted(decks, key=lambda deck: deck[0] == "default")
        ),
        *([f"set_scene {tcl_literal(current)}"] if current is not None else []),
    ]
    return [
        "if {[llength [info commands define_corners]]} {",
        *(f"    {line}" for line in corner_lines),
        "} else {",
        *(f"    {line}" for line in scene_lines),
        "}",
    ]
