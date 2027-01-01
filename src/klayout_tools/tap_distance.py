"""Assert that every point of a subject region lies within a Euclidean
distance of a qualifying tap -- the latch-up / well-tie-spacing rule shape
("something must be at least this close") -- and report where it is not.

Pure library: :func:`run_tap_distance` returns plain Python data (a ``dict``
of JSON-serialisable primitives) and never prints, mirroring ``ring_check.py``
/ ``drc.py``. Serialisation and human-readable formatting live in the CLI
command module (``cli/tap_distance_cmd.py``).

Headless invariant: only ``klayout.db`` batch API (``Region`` booleans and
``minkowski_sum``) -- no GUI, no Qt.

Why a distinct verb (issue #3009): ``klt drc`` check kinds are edge-pair
shaped and have no connectivity, so they cannot filter taps by net name;
``klt erc`` ``ties[]`` answers only "does this well island have a tap wired
to net X" with no distance bound. This verb is the single-purpose geometric
assertion for the distance question and reuses the ERC extraction helpers
(``erc.match_net_clusters`` / ``register_label_layer``) for the optional
net filter rather than a second extraction. That filter, and the choice of the
conductor it connects the taps to, live in :mod:`klayout_tools.tap_distance_nets`.

Geometry and the error bound
----------------------------
The maximum subject-to-tap distance is found by bisecting a radius ``R`` (in
database units): ``R`` covers the subject iff ``subject - minkowski(taps,
P(R))`` is empty, where ``P(R)`` is a regular ``N``-gon *inscribed* in the
radius-``R`` circle (vertices on the circle, rounded to the grid).

* An inscribed polygon is contained in the disc, so it can only *under*-cover:
  the check errs on the safe, over-reporting side. A circumscribed polygon
  would be unsafe and is never used.
* ``P(R)`` contains the disc of radius ``R*cos(pi/N) - 1 dbu`` and is
  contained in the disc of radius ``R + 1 dbu``, so a covering radius ``R``
  proves ``true_distance <= (R + 1) dbu`` and an uncovered radius ``R``
  proves ``true_distance > R*cos(pi/N) - 1 dbu``. Those two are reported as
  ``measured_max_distance_um`` (upper bound) and ``lower_bound_um``.
* The pass/fail verdict is taken at ``floor(max_distance_um / dbu) - 1`` so a
  ``pass`` proves ``true_distance <= max_distance_um``. A ``fail`` whose
  ``lower_bound_um`` is still ``<= max_distance_um`` is flagged
  ``definite: false`` -- it fails only inside the stated error bound.

The distance is Euclidean (corner-to-corner diagonals count as
``sqrt(dx^2 + dy^2)``), not Manhattan.
"""

from __future__ import annotations

import math
import re
from typing import Any

from ._layout import bbox_um_dict, load_layout, region, resolve_top_cell
from ._provenance import sha256_file
from ._region_box import region_box
from .tap_distance_nets import TapDistanceError, Taps, load_net_spec, tied_taps

#: Stable rule ids -- never renumbered/repurposed once shipped.
RULE_TOO_FAR = "tap_distance.too_far"
RULE_NO_TAP = "tap_distance.no_tap"

#: Stable ``check`` kind carried by every violation entry.
CHECK_KIND = "tap_distance"

#: Sides of the inscribed polygon. The relative over-report is
#: ``1 - cos(pi/N)`` (about 0.12% at 64).
POLYGON_SIDES = 64

#: Cap on reported uncovered locations per island.
MAX_LOCATIONS = 20

_LAYER_TOKEN = re.compile(r"\s*(\d+)\s*/\s*(\d+)\s*")


def parse_layer_expr(raw: str, flag: str) -> list[tuple[str, tuple[int, int]]]:
    """Parse ``"L/D [op L/D ...]"`` into ``[(op, (layer, datatype)), ...]``.

    Operators are ``+`` (union), ``&`` (intersection) and ``-`` (difference),
    applied strictly left to right; the first term's operator is ``"+"``.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise TapDistanceError(f"{flag} must be a non-empty layer expression")
    terms: list[tuple[str, tuple[int, int]]] = []
    pos = 0
    op = "+"
    while True:
        match = _LAYER_TOKEN.match(raw, pos)
        if match is None:
            raise TapDistanceError(
                f"{flag} must be '<layer>/<datatype>' terms joined by '+', '&' "
                f"or '-' (got {raw!r})"
            )
        terms.append((op, (int(match.group(1)), int(match.group(2)))))
        pos = match.end()
        if pos == len(raw):
            return terms
        if raw[pos] not in "+&-":
            raise TapDistanceError(
                f"{flag} must be '<layer>/<datatype>' terms joined by '+', '&' "
                f"or '-' (got {raw!r})"
            )
        op = raw[pos]
        pos += 1


def _expr_region(layout: Any, cell: Any, terms: list[tuple[str, tuple[int, int]]]):
    import klayout.db as kdb

    result = kdb.Region()
    for op, layer in terms:
        operand = region(layout, cell, layer)
        if op == "+":
            result = result + operand
        elif op == "&":
            result = result & operand
        else:
            result = result - operand
    return result.merged()


def _disc(radius_dbu: int):
    """Regular ``POLYGON_SIDES``-gon with vertices on the radius circle."""
    import klayout.db as kdb

    return kdb.Polygon(
        [
            kdb.Point(
                round(radius_dbu * math.cos(2 * math.pi * k / POLYGON_SIDES)),
                round(radius_dbu * math.sin(2 * math.pi * k / POLYGON_SIDES)),
            )
            for k in range(POLYGON_SIDES)
        ]
    )


def _uncovered(subject: Any, taps: Any, radius_dbu: int):
    """Subject area farther than ``radius_dbu`` (inscribed-polygon sense)
    from every tap."""
    if radius_dbu <= 0:
        return (subject - taps).merged()
    return (subject - taps.minkowski_sum(_disc(radius_dbu))).merged()


def _bisect(subject: Any, taps: Any, start_dbu: int) -> tuple[int, int]:
    """``(fail_dbu, cover_dbu)``: the largest uncovered and smallest covered
    integer radius, ``fail_dbu = -1`` when radius 0 already covers.
    ``start_dbu`` is an upper bound known to cover."""
    if _uncovered(subject, taps, 0).is_empty():
        return -1, 0
    lo, hi = 0, start_dbu  # lo uncovered, hi covered
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if _uncovered(subject, taps, mid).is_empty():
            hi = mid
        else:
            lo = mid
    return lo, hi


def _locations(uncovered: Any, dbu: float) -> list[dict[str, Any]]:
    polys = sorted(uncovered.each(), key=lambda p: -p.area())[:MAX_LOCATIONS]
    return [bbox_um_dict(p.bbox(), dbu) for p in polys]


def _measure_island(
    index: int,
    subject: Any,
    island_taps: Taps,
    max_dbu: int,
    dbu: float,
    top_name: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Grade one island: its summary entry and its violations."""
    bbox = subject.bbox()
    taps = island_taps.qualifying
    entry: dict[str, Any] = {
        "index": index,
        "bbox": bbox_um_dict(bbox, dbu),
        "subject_area_um2": subject.area() * dbu * dbu,
        **island_taps.counts(),
        "status": "pass",
        "measured_max_distance_um": None,
        "lower_bound_um": None,
        "worst_locations": [],
    }
    violations: list[dict[str, Any]] = []

    if taps.is_empty():
        entry["status"] = "fail"
        violations.append(
            {
                "rule": RULE_NO_TAP,
                "description": f"island {index} has no qualifying tap"
                + island_taps.why_none(),
                "check": CHECK_KIND,
                "kind": "no_tap",
                "cell": top_name,
                "island": index,
                "bbox": entry["bbox"],
                "definite": True,
            }
        )
        return entry, violations

    cos_n = math.cos(math.pi / POLYGON_SIDES)
    # Every subject point is within the union bbox diagonal of its nearest tap;
    # the inscribed polygon covers only cos_n of its radius, so scale up.
    union = (subject + taps).bbox()
    diagonal = math.hypot(union.width(), union.height())
    span = math.ceil(diagonal / cos_n) + 2
    fail, cover = _bisect(subject, taps, max(span, max_dbu + 2))
    entry["measured_max_distance_um"] = 0.0 if fail < 0 else (cover + 1) * dbu
    entry["lower_bound_um"] = 0.0 if fail < 0 else max(0.0, fail * cos_n - 1) * dbu
    if fail >= 0:
        entry["worst_locations"] = _locations(_uncovered(subject, taps, fail), dbu)

    check_dbu = max_dbu - 1
    over = _uncovered(subject, taps, check_dbu)
    if not over.is_empty():
        entry["status"] = "fail"
        definite = entry["lower_bound_um"] > max_dbu * dbu
        for box in _locations(over, dbu):
            violations.append(
                {
                    "rule": RULE_TOO_FAR,
                    "description": (
                        f"subject area in island {index} is farther than the "
                        "allowed distance from every qualifying tap"
                    ),
                    "check": CHECK_KIND,
                    "kind": "too_far",
                    "cell": top_name,
                    "island": index,
                    "bbox": box,
                    "definite": definite,
                }
            )
    return entry, violations


def _unsupported(base: dict[str, Any], reason: str, detail: str) -> dict[str, Any]:
    base.update(
        {
            "status": "unsupported",
            "reason": reason,
            "reason_detail": detail,
            "violation_count": 0,
            "violations": [],
            "islands": [],
            "measurement": None,
        }
    )
    return base


def _resolve_geometry(
    layout: Any,
    top_cell: Any,
    base: dict[str, Any],
    terms: dict[str, Any],
    nets: list[str],
    spec: dict[str, Any] | None,
    region_um: tuple[float, float, float, float] | None,
) -> tuple[dict[str, Any] | None, Any, Any, list[Any]]:
    """Resolve ``(unsupported_report, subject, taps, islands)``; the report is
    ``None`` when the rule can be evaluated, and ``taps`` is then a
    :class:`Taps`."""
    import klayout.db as kdb

    subject_region = _expr_region(layout, top_cell, terms["subject"])
    if region_um is not None:
        subject_region &= region_box(kdb, region_um, layout.dbu, TapDistanceError)
    if subject_region.is_empty():
        detail = f"subject expression {base['subject']!r} resolves to no geometry"
        return _unsupported(base, "subject_empty", detail), None, None, []
    tap_region = _expr_region(layout, top_cell, terms["taps"])
    if tap_region.is_empty():
        detail = f"tap expression {base['taps']!r} resolves to no geometry"
        return _unsupported(base, "taps_empty", detail), None, None, []
    taps = Taps(qualifying=tap_region, drawn=tap_region)
    if nets:
        if spec is None:
            detail = (
                "--tap-net needs connectivity extraction but no --net-spec was given"
            )
            return _unsupported(base, "no_extraction", detail), None, None, []
        taps, missing = tied_taps(layout, top_cell, tap_region, nets, spec)
        base["tap_connect_to"] = taps.role
        base["tap_connect_to_source"] = taps.source
        if missing:
            detail = f"no net carries label(s): {', '.join(missing)}"
            return _unsupported(base, "net_not_found", detail), None, None, []
    if terms["island"] is None:
        return None, subject_region, taps, [None]
    island_region = _expr_region(layout, top_cell, terms["island"])
    if island_region.is_empty():
        detail = f"island expression {base['island']!r} resolves to no geometry"
        return _unsupported(base, "island_empty", detail), None, None, []
    return None, subject_region, taps, list(island_region.each())


def _no_subject_entry(index: int, poly: Any, island_taps: Taps, dbu: float):
    return {
        "index": index,
        "bbox": bbox_um_dict(poly.bbox(), dbu),
        "subject_area_um2": 0.0,
        **island_taps.counts(),
        "status": "no_subject",
        "measured_max_distance_um": None,
        "lower_bound_um": None,
        "worst_locations": [],
    }


def _grade_islands(
    subject_region: Any,
    taps: Taps,
    islands: list[Any],
    max_dbu: int,
    dbu: float,
    top_name: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    import klayout.db as kdb

    entries: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for idx, poly in enumerate(islands):
        if poly is None:
            sub, island_taps = subject_region, taps
        else:
            window = kdb.Region(poly)
            sub = subject_region & window
            island_taps = taps.within(window)
            if sub.is_empty():
                entries.append(_no_subject_entry(idx, poly, island_taps, dbu))
                continue
        entry, found = _measure_island(idx, sub, island_taps, max_dbu, dbu, top_name)
        entries.append(entry)
        violations.extend(found)
    return entries, violations


def _measurement(graded: list[dict[str, Any]], dbu: float) -> dict[str, Any]:
    uppers = [
        e["measured_max_distance_um"]
        for e in graded
        if e["measured_max_distance_um"] is not None
    ]
    lowers = [e["lower_bound_um"] for e in graded if e["lower_bound_um"] is not None]
    return {
        "method": "minkowski_inscribed_polygon",
        "polygon_sides": POLYGON_SIDES,
        "resolution_um": dbu,
        "measured_max_distance_um": max(uppers) if uppers else None,
        "lower_bound_um": max(lowers) if lowers else None,
        "error_bound_um": (max(uppers) - max(lowers)) if uppers and lowers else None,
    }


def run_tap_distance(
    layout_path: str,
    subject: str,
    taps: str,
    max_distance_um: float,
    *,
    island: str | None = None,
    tap_nets: list[str] | None = None,
    net_spec: str | None = None,
    region_um: tuple[float, float, float, float] | None = None,
    top: str | None = None,
    tap_connect_to: str | None = None,
) -> dict[str, Any]:
    """Check the Euclidean distance to a qualifying tap for every subject point
    remaining after the optional ``region_um`` clip and ``island`` restriction.
    The same ``max_distance_um`` applies throughout, including inside sky130's
    ``areaid.ld`` (81/14) waiver marker (issue #10385).

    ``subject`` / ``taps`` / ``island`` are layer expressions (see
    :func:`parse_layer_expr`). ``island``, when given, partitions the check: each merged
    polygon of that region is an island, the subject is restricted to it, and only taps
    that touch or overlap the island count for it (taps are not clipped, so a tap
    straddling an island edge counts for each island it touches). Subject outside every
    island is not checked. ``tap_nets`` restricts taps to those wired to one of the
    named nets through ``net_spec`` (``{"stackup", "vias", "tap_connect_to"}``); a net
    filter without a ``net_spec`` is ``"unsupported"``. ``tap_connect_to`` requires both
    ``tap_nets`` and ``net_spec``. It selects the ``stackup`` role for the taps ahead of
    the spec's own key and the ``stackup[0]`` default (see :mod:`.tap_distance_nets`).
    ``region_um`` is an optional micrometre clip window on the subject.
    Status is ``"pass"``, ``"fail"`` or ``"unsupported"``. An empty or absent layer,
    unknown net or missing extraction prevents evaluation and yields
    ``"unsupported"``. See docs/cli/tap-distance.md."""
    if not isinstance(max_distance_um, (int, float)) or max_distance_um <= 0:
        raise TapDistanceError("--max-distance-um must be a positive number")
    terms = {
        "subject": parse_layer_expr(subject, "--subject"),
        "taps": parse_layer_expr(taps, "--taps"),
        "island": parse_layer_expr(island, "--island") if island else None,
    }
    nets = [n for n in (tap_nets or []) if n]
    if tap_nets and not nets:
        raise TapDistanceError("--tap-net must be a non-empty net name")
    if tap_connect_to is not None:
        if not net_spec:
            raise TapDistanceError("--tap-connect-to needs --net-spec")
        if not nets:
            raise TapDistanceError("--tap-connect-to needs --tap-net")
    spec = load_net_spec(net_spec, tap_connect_to) if net_spec else None

    layout = load_layout(layout_path, TapDistanceError)
    top_cell = resolve_top_cell(layout, top, TapDistanceError, path=layout_path)
    dbu = layout.dbu

    base: dict[str, Any] = {
        "schema_version": 1,
        "file": layout_path,
        "input_hash": "sha256:" + (sha256_file(layout_path) or ""),
        "cell": top_cell.name,
        "subject": subject,
        "taps": taps,
        "island": island,
        "tap_nets": nets,
        "net_spec": net_spec,
        "tap_connect_to": None,
        "tap_connect_to_source": None,
        "max_distance_um": float(max_distance_um),
        "max_distance_scope": "all_subject_geometry",
        "region_um": list(region_um) if region_um else None,
        "dbu_um": dbu,
        "reason": None,
        "reason_detail": None,
    }

    unsupported, subject_region, tap_set, islands = _resolve_geometry(
        layout, top_cell, base, terms, nets, spec, region_um
    )
    if unsupported is not None:
        return unsupported

    entries, violations = _grade_islands(
        subject_region,
        tap_set,
        islands,
        int(math.floor(max_distance_um / dbu)),
        dbu,
        top_cell.name,
    )
    graded = [e for e in entries if e["status"] != "no_subject"]
    if not graded:
        return _unsupported(
            base,
            "subject_outside_islands",
            "the subject has no geometry inside any island",
        )

    base.update(
        {
            "status": "fail" if violations else "pass",
            "violation_count": len(violations),
            "violations": violations,
            "islands": entries,
            "measurement": _measurement(graded, dbu),
        }
    )
    return base
