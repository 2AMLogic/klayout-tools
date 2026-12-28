"""``klt economy`` command: serialise the layout-economy report as text or JSON."""

import argparse

from ..economy import EconomyError
from ..economy_content import parse_content_layers
from ..economy_device_classes import check_device_class_args
from ..economy_footprint import economy_report_with_footprint
from ..economy_footprint_utilization import FootprintRequest
from ._parsing import load_region
from .output import EXIT_USAGE_ERROR, emit_error, emit_success, render_table


def _footprint_request(
    boundary: str | None, selectors: list[str] | None
) -> FootprintRequest | None:
    """``--footprint-boundary`` with ``--footprint-select`` as a
    :class:`FootprintRequest`, or ``None`` when neither flag was given.

    One flag without the other, an empty selector and a boundary that is not
    a positive-area ``x0,y0,x1,y1`` (or ``[left, bottom, right, top]``)
    rectangle in micrometres are usage errors."""
    if boundary is None and not selectors:
        return None
    if boundary is None:
        raise EconomyError("--footprint-select requires --footprint-boundary")
    if not selectors:
        raise EconomyError("--footprint-boundary requires --footprint-select")
    if any(not selector.strip() for selector in selectors):
        raise EconomyError("--footprint-select must name a placement")
    text = boundary if boundary.lstrip().startswith("[") else f"[{boundary}]"
    rectangle = load_region(
        text,
        EconomyError,
        "--footprint-boundary",
        parse_int=float,
        require_finite=False,
    )
    assert rectangle is not None  # load_region returns None only for a None value
    return FootprintRequest(rectangle, tuple(selectors))


def register(parser: argparse.ArgumentParser) -> None:
    """Add ``--pnr-report`` (issue #5181), the ``--cell-footprint`` family
    (issue #5180) and bind the command handler."""
    parser.add_argument(
        "--pnr-report",
        metavar="REPORT_JSON",
        help=(
            "place-and-route report JSON (requires --attribute): adds "
            "attribution.pnr_decomposition splitting the bbox into logical "
            "cells, physical-only cells, core whitespace, die margin and "
            "guard ring, plus overrun_ratio (issue #5181)"
        ),
    )
    parser.add_argument(
        "--cell-footprint",
        action="store_true",
        dest="cell_footprint",
        help=(
            "add a 'cell_footprint' block: per-master abutment footprint "
            "(prBoundary, else --lef SIZE, else bbox) and a logic/sequential/"
            "buffer/clock-tree/fill/tap/endcap split (issue #5180)"
        ),
    )
    parser.add_argument(
        "--group-by-instance-prefix",
        default=None,
        dest="group_by_instance_prefix",
        metavar="SEP",
        help=(
            "group placed instances by the first SEP-delimited component of "
            "their name (implies --cell-footprint); reports 'unavailable' "
            "when the layout carries no instance names"
        ),
    )
    parser.add_argument(
        "--lef",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "LEF file or directory supplying MACRO SIZE for masters with no "
            "prBoundary (repeatable; first path wins); needs --cell-footprint"
        ),
    )
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    if args.flatten_wrappers and not args.attribute:
        return emit_error(
            "economy",
            "--flatten-wrappers requires --attribute",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        footprint = _footprint_request(args.footprint_boundary, args.footprint_select)
        check_device_class_args(args.deck, args.device_class_map, args.device_classes)
        content_layers = parse_content_layers(
            args.content_layers, "--content-layers", EconomyError
        )
    except EconomyError as exc:
        return emit_error(
            "economy",
            str(exc),
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        report = economy_report_with_footprint(
            args.file,
            top=args.top,
            grid_cols=args.grid_cols,
            grid_rows=args.grid_rows,
            max_empty_regions=args.max_empty_regions,
            content_layers=content_layers,
            budget_um2=args.budget_um2,
            reference_area_um2=args.reference_area_um2,
            area_eff_max_dead_margin_um=args.area_eff_max_dead_margin_um,
            area_eff_min_utilization=args.area_eff_min_utilization,
            area_eff_max_empty_region_fraction=(
                args.area_eff_max_empty_region_fraction
            ),
            area_eff_require_bbox_tightness=args.area_eff_require_bbox_tightness,
            what_if=args.what_if,
            leases=args.leases,
            attribute=args.attribute,
            pnr_report=args.pnr_report,
            flatten_wrappers=args.flatten_wrappers,
            cell_footprint=args.cell_footprint,
            group_by_instance_prefix=args.group_by_instance_prefix,
            lef_paths=tuple(args.lef or ()),
            device_classes=args.device_classes,
            deck=args.deck,
            device_class_map=args.device_class_map,
            footprint=footprint,
            critical_paths=args.critical_paths,
        )
    except EconomyError as exc:
        return emit_error("economy", str(exc), args.format)

    emit_success(report, args.format, _print_text)
    return 0


def _fmt_bbox(bbox: dict) -> str:
    return (
        f"({bbox['left']:g}, {bbox['bottom']:g}) - ({bbox['right']:g}, {bbox['top']:g})"
    )


def _print_what_if(what_if: dict | None) -> None:
    if what_if is None:
        return
    print(
        f"what_if: {len(what_if['moves_applied'])} move(s), "
        f"{len(what_if['reshaped_cells'])} reshape(s), "
        f"{len(what_if['overlaps'])} overlap(s), "
        f"{len(what_if['broken_contacts'])} broken contact(s)  "
        f"[legality: {what_if['legality']}; estimate only]"
    )
    for ov in what_if["overlaps"]:
        print(
            f"  overlap: {ov['a']['cell']}#{ov['a']['index']} x "
            f"{ov['b']['cell']}#{ov['b']['index']} "
            f"area={ov['overlap_area_um2']:.3f} um2"
        )
    for bc in what_if["broken_contacts"]:
        label = f" '{bc['text']}'" if bc["text"] else ""
        print(
            f"  broken: {bc['kind']}{label} on {bc['layer']}/{bc['datatype']} "
            f"from {bc['instance']['cell']}#{bc['instance']['index']}"
        )


def _print_leases(leases: dict | None) -> None:
    if leases is None:
        return
    print(f"leases: {leases['status']} ({len(leases['leases'])} lease(s))")
    for lease in leases["leases"]:
        bounds = ", ".join(
            f"{key[:-3]}={lease[key]:g}"
            for key in ("min_um", "max_um")
            if lease[key] is not None
        )
        print(
            f"  {lease['name']}: {lease['between'][0]} -> {lease['between'][1]}  "
            f"measured={lease['measured_um']:.3f} um  [{bounds}]  {lease['status']}"
        )


def _print_attribution(attribution: dict | None) -> None:
    if attribution is None:
        return
    print(
        f"attribution: sums_to_total={attribution['sums_to_total']} "
        f"unattributed={attribution['unattributed_um2']:.3f} um2 "
        f"overlap={attribution['instance_overlap_um2']:.3f} um2"
    )
    attr_rows: list[tuple[str, ...]] = []
    for c in attribution["children"]:
        attr_rows.append(("child", str(c["name"]), f"{c['bbox_area_um2']:.3f}", "-"))
    for g in attribution["gap_components"]:
        attr_rows.append(
            (
                "gap",
                str(g["position"]),
                f"{g['area_um2']:.3f}",
                f"{g['drawn_area_um2']:.3f}",
            )
        )
    render_table(
        ("kind", "name", "area_um2", "drawn_um2"), attr_rows, left_aligned={0, 1}
    )
    for g in attribution["gap_components"]:
        for comp in g["drawn_components"]:
            print(
                f"drawn_component: gap={g['position']} "
                f"bbox={_fmt_bbox(comp['bbox_um'])} "
                f"drawn={comp['drawn_area_um2']:.3f} um2 "
                f"pieces={comp['piece_count']}"
            )
    pnr = attribution.get("pnr_decomposition")
    if pnr is not None:
        ratio = pnr["overrun_ratio"]
        print(
            f"pnr_decomposition: sums_to_total={pnr['sums_to_total']} "
            f"residual={pnr['residual_um2']:.3f} um2 "
            f"bbox={pnr['bbox_area_um2']:.3f} um2 "
            f"overrun_ratio={'n/a' if ratio is None else f'{ratio:.3f}'}"
        )
        for term in (
            "logical_cells",
            "physical_only_cells",
            "core_whitespace",
            "die_margin",
            "guard_ring",
        ):
            print(f"  {term}: {pnr[term]['area_um2']:.3f} um2  [{pnr[term]['source']}]")
    print()


def _print_device_classes(block: dict | None) -> None:
    if block is None:
        return
    bbox_area = block["bbox_area_um2"]
    print(
        f"device_classes: source={block['source']} "
        f"sums_to_total={block['sums_to_total']} "
        f"residual={block['residual_um2']:.3f} um2"
    )

    def pct(area: float) -> str:
        return f"{100.0 * area / bbox_area:.2f}" if bbox_area else "-"

    rows = [(name, f"{area:.3f}", pct(area)) for name, area in block["classes"].items()]
    rows.append(("total", f"{block['sum_um2']:.3f}", pct(block["sum_um2"])))
    render_table(("class", "area_um2", "pct_of_bbox"), rows, left_aligned={0})
    print()


def _print_footprint(fp: dict | None) -> None:
    if fp is None:
        return
    print(
        f"cell_footprint: {fp['instance_count']} instance(s), "
        f"total={fp['total_footprint_um2']:.3f} um2, "
        f"physical_only={fp['physical_only_um2']:.3f} um2"
    )
    render_table(
        ("master", "category", "source", "count", "footprint_um2"),
        [
            (
                m["master"],
                m["category"],
                m["source"],
                str(m["instance_count"]),
                f"{m['footprint_um2']:.3f}",
            )
            for m in fp["masters"]
        ],
        left_aligned={0, 1, 2},
    )
    grouping = fp.get("grouping")
    if grouping is None:
        return
    if grouping["status"] != "ok":
        print(f"grouping: {grouping['status']} ({grouping['reason']})")
        return
    render_table(
        ("group", "instances", "footprint_um2", "share_of_bbox"),
        [
            (
                g["group"],
                str(g["instance_count"]),
                f"{g['footprint_um2']:.3f}",
                "-" if g["share_of_bbox"] is None else f"{g['share_of_bbox']:.4f}",
            )
            for g in grouping["groups"]
        ],
        left_aligned={0},
    )
    print()


def _print_footprint_utilization(block: dict | None) -> None:
    if block is None:
        return
    print(
        f"footprint_utilization: {block['placement_count']} placement(s)  "
        f"utilization={block['utilization']:.4f}  "
        f"inside={block['inside_area_um2']:.3f} um2  "
        f"outside={block['outside_area_um2']:.3f} um2  "
        f"union={block['union_area_um2']:.3f} um2  "
        f"boundary={block['boundary_area_um2']:.3f} um2"
    )
    for placement in block["placements"]:
        print(
            f"  {placement['name']}: {_fmt_bbox(placement['bbox_um'])}  "
            f"inside={placement['inside_um2']:.3f} um2  "
            f"outside={placement['outside_um2']:.3f} um2"
        )


def _print_critical_paths(report: dict) -> None:
    """Print the ``critical_paths`` block; nothing without ``--critical-paths``
    (absent), one line when the selection draws nothing (``None``)."""
    if "critical_paths" not in report:
        return
    block = report["critical_paths"]
    if block is None:
        print("critical_paths: null (no selected content)")
        return
    for axis in ("critical_path_x", "critical_path_y"):
        path = block[axis]
        print(
            f"{axis}: span={path['span_um']:.3f} um  "
            f"covered={path['covered_um']:.3f} um  gap={path['gap_um']:.3f} um"
        )
        for n, span in enumerate(path["spans"]):
            if n:
                edge = path["edges"][n - 1]
                print(f"  {edge['from']} -> {edge['to']}  gap={edge['gap_um']:.3f} um")
            print(
                f"  [{span['low_um']:g}, {span['high_um']:g}]  "
                f"{', '.join(span['contributors'])}"
            )
    print("slack_um:")
    for contributor in block["contributors"]:
        print(
            f"  {contributor['name']}: x={contributor['slack_x_um']:.3f}  "
            f"y={contributor['slack_y_um']:.3f}"
        )


def _print_text(report: dict) -> None:
    print(f"file: {report['file']}")
    print(f"top: {report['top']}")
    print(f"dbu_um: {report['dbu_um']}")
    bbox = report["bbox_um"]
    print(
        f"bbox_um: {_fmt_bbox(bbox)}  {bbox['width']:g} x {bbox['height']:g}"
        f"  ({report['bbox_area_um2']:.3f} um2 / {report['bbox_area_mm2']:.6f} mm2)"
    )
    print(f"aspect_ratio: {report['aspect_ratio']}")
    content = report["content_layers"]
    print(f"content_layers: {content['source']} {', '.join(content['layers'])}")
    print(f"utilization: {report['utilization']:.4f}")
    print(f"bbox_tightness: {report['bbox_tightness']:.4f}")
    m = report["dead_margins_um"]
    print(
        f"dead_margins_um: left={m['left']:.3f} right={m['right']:.3f} "
        f"bottom={m['bottom']:.3f} top={m['top']:.3f}"
    )
    print(
        f"whitespace: {report['whitespace_area_um2']:.3f} um2 "
        f"({report['whitespace_fraction']:.4f} fraction)"
    )
    print(
        f"empty_regions: showing {len(report['largest_empty_regions'])} of "
        f"{report['empty_region_count']}"
    )
    for region in report["largest_empty_regions"][:5]:
        rb = region["bbox_um"]
        print(
            f"  {_fmt_bbox(rb)}  area={region['area_um2']:.3f} um2  "
            f"fill={region['fill_fraction']:.3f}"
        )

    row_util = report["row_utilization"]
    if row_util is not None:
        print(
            f"row_utilization: {row_util['row_count']} rows, "
            f"mean={row_util['mean_utilization']:.4f}"
        )

    budget = report.get("budget")
    if budget is not None:
        print(
            f"budget: {budget['status']} "
            f"(actual={budget['actual_um2']:.3f} um2, "
            f"budget={budget['budget_um2']:.3f} um2, "
            f"margin={budget['margin_um2']:.3f} um2)"
        )

    _print_leases(report.get("leases"))

    reference = report.get("reference")
    if reference is not None:
        print(
            f"reference: {reference['ratio']:.3f}x "
            f"(actual={reference['actual_area_um2']:.3f} um2, "
            f"reference={reference['reference_area_um2']:.3f} um2)"
        )

    area_eff = report.get("area_eff")
    if area_eff is not None:
        print(f"area_eff: {area_eff['status']}")
        checks = area_eff["checks"]
        if "dead_margins" in checks:
            c = checks["dead_margins"]
            print(
                f"  dead_margins: {c['status']} "
                f"(actual_max={c['actual_max_um']:.3f} um, "
                f"max_allowed={c['max_allowed_um']:.3f} um)"
            )
        if "utilization" in checks:
            c = checks["utilization"]
            print(
                f"  utilization: {c['status']} "
                f"(actual={c['actual']:.4f}, floor={c['floor']:.4f})"
            )
        if "largest_empty_region_fraction" in checks:
            c = checks["largest_empty_region_fraction"]
            print(
                f"  largest_empty_region_fraction: {c['status']} "
                f"(actual={c['actual_fraction']:.4f}, "
                f"max_allowed={c['max_allowed_fraction']:.4f})"
            )
        if "bbox_tightness" in checks:
            c = checks["bbox_tightness"]
            print(f"  bbox_tightness: {c['status']} (actual={c['actual']:.4f})")

    _print_what_if(report.get("what_if"))
    _print_attribution(report.get("attribution"))
    _print_device_classes(report.get("device_classes"))
    _print_footprint(report.get("cell_footprint"))
    _print_footprint_utilization(report.get("footprint_utilization"))
    _print_critical_paths(report)

    cells = report["cells"]
    if not cells:
        return
    rows = [
        (
            entry["name"],
            f"{entry['drawn_area_um2']:.3f}",
            f"{entry['bbox_area_um2']:.3f}",
            f"{entry['utilization']:.4f}",
        )
        for entry in cells
    ]
    headers = ("cell", "drawn_area_um2", "bbox_area_um2", "utilization")
    render_table(headers, rows, left_aligned={0})
