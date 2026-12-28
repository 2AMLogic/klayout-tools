"""``klt gen-compose`` command: place already-generated ``klt gen`` blocks.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/gen-compose.md`` for the full table):
    0 - composition succeeded -- every block placed, every net routed;
        gds_path was written and the report is on stdout
    1 - application error: unresolvable PDK, malformed request, an
        unsupported placement.strategy, a blocks[]/connectivity[] reference
        to a nonexistent id/port, or a write failure -- returned by
        ``emit_error`` as ``output.ERROR_EXIT_CODE``
    2 - usage error (missing request path, bad --format value) -- from
        argparse
    3 - partial success: every block placed, but one or more nets could not
        be routed (``unrouted_nets[]`` non-empty). The full success payload
        is still emitted on stdout -- mirrors ``klt drc``'s "ran clean but
        found violations" 3 (spike section 2, "Proposed exit codes").
"""

import argparse
import os

from ..gen_compose import GenComposeError, compose
from ._request_file import RequestFileError, load_request_file
from .output import emit_error, emit_success

#: Exit code for a partial-success run (blocks placed, some nets unrouted).
PARTIAL_SUCCESS_EXIT_CODE = 3


def run(args: argparse.Namespace) -> int:
    request_dir = os.path.dirname(os.path.abspath(args.request))
    try:
        request = load_request_file(args.request)
    except RequestFileError as exc:
        return emit_error("gen-compose", str(exc), args.format)

    try:
        report = compose(request, request_dir=request_dir)
    except GenComposeError as exc:
        return emit_error(
            "gen-compose",
            str(exc),
            args.format,
            code=exc.code,
            details=exc.details,
        )

    emit_success(report, args.format, _print_text)
    # Partial success: every block placed, but the router left some nets
    # unrouted. The full payload was still emitted above; signal the
    # unrouted-net condition through the exit code (spike section 2).
    if report.get("unrouted_nets"):
        return PARTIAL_SUCCESS_EXIT_CODE
    return 0


def _print_layer_suggestions(report: dict) -> None:
    """routing.suggest_layers (#1962): the per-net layer-assignment search's
    verdict -- what to copy into connectivity[].layer_role, or the closest
    trial's partial mapping (#9071) and the nets it left open. Nothing prints
    when the request did not opt in, keeping the text format unchanged for
    every other request."""
    suggestions = report.get("layer_suggestions")
    if not suggestions:
        return
    print()
    print("layer_suggestions:")
    print(f"  status: {suggestions['status']}")
    for net, role in (suggestions.get("assignments") or {}).items():
        print(f"  suggested: {net} -> {role}")
    closest = (suggestions.get("closest_trial") or {}).get("assignments") or {}
    for net, role in closest.items():
        print(f"  closest trial (partial): {net} -> {role}")
    for net in suggestions.get("unresolved_nets") or []:
        print(f"  unresolved in closest trial: {net}")
    note = suggestions.get("note")
    if note:
        print(f"  note: {note}")


def _print_well_taps(report: dict) -> None:
    """connectivity[].well_taps (#8879): the well ties this run drew, the
    ones it suggests for a net left open at a bare well pin, and the
    requested ones with no legal site. Nothing prints when no routed
    endpoint sat on the PDK's well layer."""
    taps = report.get("well_taps")
    if not taps:
        return
    print()
    print("well_taps:")
    for net, pins in (taps.get("applied") or {}).items():
        for pin in pins:
            print(f"  applied: {net} -> well tap at {pin['block']}.{pin['port']}")
    for net, pins in (taps.get("suggested") or {}).items():
        for pin in pins:
            print(
                f'  suggested: add {{"block": "{pin["block"]}", "port": '
                f'"{pin["port"]}"}} to connectivity[].well_taps for net {net}'
            )
    for failed in taps.get("failed") or []:
        print(
            f"  not drawn: {failed['net']} -> {failed['block']}.{failed['port']}: "
            f"{failed['reason']}"
        )


def _print_compaction(report: dict) -> None:
    """options.compact (#11307): what the reroute-and-verify search published
    -- the before/after areas and the economy critical paths of the saved
    layout. Nothing prints when the request did not opt in."""
    block = report.get("compaction")
    if not block:
        return
    print()
    print("compaction:")
    reason = f" ({block['reason']})" if block["reason"] else ""
    print(f"  status: {block['status']}{reason}")
    before, after = block["area_before_um2"], block["area_after_um2"]
    percent = block["area_reduction_fraction"] * 100.0
    print(f"  bbox area: {before:.6g} -> {after:.6g} um2 ({percent:.1f}% smaller)")
    for axis in ("x", "y"):
        path = block[f"critical_path_{axis}"]
        if path:
            print(
                f"  critical path {axis}: span {path['span_um']:.6g}um, "
                f"gaps {path['gap_um']:.6g}um"
            )
    for rejection in block["rejections"]:
        print(f"  rejected: {rejection}")


def _print_text(report: dict) -> None:
    print(f"cell_name: {report['cell_name']}")
    print(f"gds_path: {report['gds_path']}")
    pdk = report["pdk"]
    print(f"pdk: {pdk['variant']} ({pdk['version'] or '-'})")
    print(f"dbu_um: {report['dbu_um']}")
    bbox = report["bbox_um"]
    print(f"bbox_um: ({bbox['x0']}, {bbox['y0']}) - ({bbox['x1']}, {bbox['y1']})")

    print()
    print("blocks:")
    for block in report["blocks"]:
        offset = block["offset_um"]
        bbox = block["bbox_um"]
        # A `blocks[].cell` block (#1189) has no generator to name -- it is an
        # existing cell in a stream -- so name the cell itself instead.
        origin = block["generator"] or block.get("cell_name") or "cell"
        print(
            f"  {block['id']} ({origin})  "
            f"offset=({offset['x']}, {offset['y']})  "
            f"bbox=({bbox['x0']}, {bbox['y0']}) - ({bbox['x1']}, {bbox['y1']})"
        )

    nets = report["nets"]
    if nets:
        print()
        print("nets:")
        for net in nets:
            legs = net.get("legs") or []
            # A bundle (>2-pin) net routes as several legs (#1073) -- name the
            # count so the human summary matches the leg detail in the JSON.
            leg_note = f"  ({len(legs)} legs)" if len(legs) > 1 else ""
            status = net.get("status", "routed" if net["routed"] else "unrouted")
            if status == "routed":
                length = net["route_length_um"]
                print(f"  {net['net']}  routed  length={length}um{leg_note}")
            elif status == "partial":
                drawn = sum(1 for leg in legs if leg["routed"])
                length = net["route_length_um"]
                print(
                    f"  {net['net']}  PARTIAL ({drawn}/{len(legs)} legs)  "
                    f"length={length}um{leg_note}"
                )
            else:
                print(f"  {net['net']}  UNROUTED{leg_note}")

    _print_layer_suggestions(report)
    _print_well_taps(report)
    _print_compaction(report)

    pins = report.get("pins") or []
    if pins:
        print()
        print("pins:")
        for pin in pins:
            state = "labelled" if pin["labelled"] else "UNLABELLED"
            print(f"  {pin['net']}  ({pin['block']}.{pin['port']})  {state}")

    drc_hints = report["drc_hints"]
    matched_groups = drc_hints.get("matched_groups") or []
    if matched_groups:
        print()
        print("matched_groups:")
        for group in matched_groups:
            blocks = ", ".join(group["blocks"])
            print(f"  {group['matched_group_id']}  ({blocks})")

    notes = drc_hints.get("notes") or []
    if notes:
        print()
        print("notes:")
        for note in notes:
            print(f"  {note}")

    warnings = report["warnings"]
    if warnings:
        print()
        print("warnings:")
        for warning in warnings:
            print(f"  {warning}")
