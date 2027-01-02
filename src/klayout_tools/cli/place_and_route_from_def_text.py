"""``--format text`` rendering of a ``klt place-and-route --from-def`` report.

Split out of :mod:`.place_and_route_cmd` when issue #11569 gave the merge-only
response its PDN evidence: the merge's own inputs and repair results, nothing
a placement run produced (no stages, no timing, no ODB metrics), plus the
``power`` block measured from the DEF and, with ``--gds``, whether that DEF
describes the committed GDS.
"""


def print_from_def_text(report: dict) -> None:
    print(f"hdl_toplevel: {report['hdl_toplevel']}")
    print(f"status: {report['status']}")
    print(f"stage_reached: {report['stage_reached']}")
    print()
    inputs = report["from_def"]
    print(f"def_path: {inputs['def_path']}")
    print(f"def_content_hash: {inputs['def_content_hash']}")
    print(f"tech_lef: {inputs['tech_lef']}")
    print(f"cell_lef: {inputs['cell_lef']}")
    if "master_gds" in inputs:
        for master, path in inputs["master_gds"].items():
            print(f"master_gds[{master}]: {path}")
    else:
        print(f"cell_gds: {inputs['cell_gds']}")
    gds = inputs.get("gds")
    if gds is not None:
        print()
        _print_correspondence(gds)
    print()
    print(f"gds_path: {report['gds_path']}")
    print(f"gds_dbu_um: {report['gds_dbu_um']}")
    print(f"gds_view_rounding: {report['gds_view_rounding']['status']}")
    layer_map = report["layer_map"]
    print(f"layer_map: {layer_map['path']} ({layer_map['resolution']})")
    print()
    _print_power(report["power"])

    def _pass(name: str, info: dict | None) -> None:
        if info is None:
            print(f"{name}: (not measured)")
            return
        line = f"{name}: {info.get('status')}"
        if info.get("status") == "skipped":
            line += f" ({info.get('reason')})"
        print(line)

    print()
    _pass("min_area_repair", report["min_area_repair"])
    _pass("power_stack_repair", report["power_stack_repair"])
    _pass("m4_grid_repair", report["m4_grid_repair"])
    _print_v3_landing_check(report["m4_grid_repair"])
    trim = report["via_pad_trim"]
    _pass("via_pad_trim", trim)
    if trim is not None:
        tip = trim.get("tip_check")
        if tip is not None:
            line = f"via_pad_trim.tip_check: {tip.get('status')}"
            if tip.get("status") == "skipped":
                line += f" ({tip.get('reason')})"
            else:
                line += (
                    f", violations={tip.get('violations')}"
                    f", via_pad_violations={tip.get('via_pad_violations')}"
                    f", router_fill_violations={tip.get('router_fill_violations')}"
                )
            print(line)


def _print_v3_landing_check(m4_grid: dict | None) -> None:
    """The ASAP7 ``V3.M4.AUX.2`` count under the ``m4_grid_repair`` line
    (issue #12601): that pass can read ``repaired`` while V3 cuts on its M4
    still fail the deck, so the two are printed together."""
    landing = (m4_grid or {}).get("v3_landing_check")
    if landing is None:
        return
    line = f"m4_grid_repair.v3_landing_check: {landing.get('status')}"
    if landing.get("status") == "skipped":
        line += f" ({landing.get('reason')})"
    else:
        line += (
            f", rule={landing.get('rule')}"
            f", cuts={landing.get('cuts')}"
            f", edges={landing.get('edges')}"
        )
    print(line)


def _print_power(power: dict) -> None:
    """The PDN facts measured from the DEF (issue #11569): what a `klt
    signoff` item-11 citation would read, so an operator who never opens the
    JSON still sees a tap-less or grid-less DEF before citing it."""
    print("power delivery (measured from the DEF):")
    print(f"  evidence: {power['evidence']}")
    print(f"  pdn: {'yes' if power['pdn'] else 'no'}")
    print(f"  power_net: {power['power_net']}")
    print(f"  ground_net: {power['ground_net']}")
    print(f"  tapcell_master: {power['tapcell_master']}")
    print(f"  tapless: {'yes' if power['tapless'] else 'no'}")
    straps = ", ".join(strap["layer"] for strap in power["straps"])
    print(f"  straps: {straps or '(none)'}")
    placed = power["placed"]
    print(f"  placed: {placed['status']} ({placed['evidence']} evidence)")
    for label in ("tapcells", "endcaps", "fillers"):
        value = placed[label]
        print(f"  {label}: {'unknown' if value is None else value}")


def _print_correspondence(gds: dict) -> None:
    """The DEF↔GDS comparison of a ``--gds`` run (issue #11569): the verdict
    first, since an operator citing the report for item 11 needs the
    `matches_def` fact more than the counts."""
    print("committed gds:")
    print(f"  path: {gds['path']}")
    print(f"  content_hash: {gds['content_hash']}")
    print(f"  top_cell: {gds['top_cell']}")
    print(
        f"  matches_def: {'yes' if gds['matches_def'] else 'NO'} "
        f"({gds['def_instances']} DEF components, "
        f"{gds['gds_instances']} GDS instances)"
    )
    for side in ("def_only", "gds_only"):
        for example in gds[side]:
            print(f"  {side}: {example}")
    for layer in gds["pdn_missing_layers"]:
        print(f"  pdn_missing_layer: {layer}")
    bound = ", ".join(gds["supply_bound_nets"])
    print(f"  supply_bound_nets: {bound or '(none)'}")
