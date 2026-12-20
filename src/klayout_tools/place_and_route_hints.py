"""Small place-and-route hint strings split out of ``place_and_route.py`` and
``place_and_route_request.py`` to keep those files' size ceilings from growing
(issue #4914, issue #5577)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .place_and_route_reports import parse_global_route_congestion


def null_unconstrained_fmax(entry: dict[str, Any]) -> None:
    """Null ``fmax_mhz`` in place when the design is unconstrained (#4914)."""
    if entry["timing_status"] == "unconstrained" and "fmax_mhz" in entry:
        entry["fmax_mhz"] = None


def make_tracks_lines(floorplan: dict[str, Any]) -> list[str]:
    tracks = floorplan.get("tracks")
    if not tracks:
        return ["make_tracks"]
    return [
        f"make_tracks {t['layer']} -x_offset {t['x_offset_um']} "
        f"-x_pitch {t['x_pitch_um']} -y_offset {t['y_offset_um']} "
        f"-y_pitch {t['y_pitch_um']}"
        for t in tracks
    ]


def grt_hint(stage: str, streams: str, stdout: str) -> str | None:
    """``None``, or a congestion summary for a ``GRT-0116`` route failure
    (issue #5122).

    Names the worst-overflow layer and the total overflow from the
    ``GRT-0096`` table when it is in the captured stdout; otherwise points
    at ``route_allow_congestion`` so the caller can get the per-layer table.
    """
    if stage != "route" or "GRT-0116" not in streams:
        return None
    congestion = parse_global_route_congestion(stdout)
    if congestion is None:
        return (
            "no per-layer congestion table was captured; retry with "
            "`route_allow_congestion: true` to get the per-layer overflow table"
        )
    layers = congestion["overflow_per_layer"]
    worst = max(layers, key=lambda name: layers[name]["total_overflow"])
    return (
        f"global-route congestion: total overflow {congestion['total_overflow']} "
        f"(max H {congestion['max_horizontal_overflow']} / "
        f"max V {congestion['max_vertical_overflow']}); worst layer {worst} "
        f"with overflow {layers[worst]['total_overflow']}"
    )


def pin_access_hint(stage: str, streams: str, warnings: Sequence[str]) -> str | None:
    """``None``, or the pre-flight's pin-access warning when a ``route``
    stage failed with ``DRT-0218`` and the pre-flight had flagged an
    excluded-access risk (issue #10010).

    Either alone is not a diagnosis -- an excluded pin shape does not prove
    a net fails to route, and ``DRT-0218`` has other causes -- so the hint
    is attached only when both pieces of evidence are present, and says
    "possible". ``warnings`` is the run's slice from
    :mod:`klayout_tools.place_and_route_pin_access`; with no risk flagged
    it is empty and the error message is byte-identical to a pre-#10010 one.
    """
    if stage != "route" or not warnings or "DRT-0218" not in streams:
        return None
    return f"possible DRT-0218 cause, flagged at pre-flight: {warnings[0]}"


#: Appended to ``place_and_route_request.py``'s netlist-not-found error: how
#: ``klt synthesize`` lays out its netlist and the stable-path alternative.
NETLIST_HINT = (
    "klt synthesize writes its netlist under a per-run directory "
    ".klt/synthesize/<run_id>/ unless its request sets outputs.dir, "
    "which gives the netlist a stable path"
)
