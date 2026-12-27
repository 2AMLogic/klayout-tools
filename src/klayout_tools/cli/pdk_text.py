"""Text renderers for ``klt pdk`` (split out of :mod:`.pdk_cmd`, issue #8543,
to keep that module under its file-size ceiling). Pure formatting: each
function prints the ``--format text`` rendering of one ``klt pdk`` report."""

import math
import shlex

from .._broken_pipe import print_diagnostic
from ..pdk import alternative_variants_warning
from ..pdk_compat import compatibility_warning
from ..pdk_descriptor import ASSET_KEYS
from ..pdk_store import store_evidence_lines
from .output import render_table


def _print_find_text(report: dict) -> None:
    print(f"root: {report['root']}")
    print(f"variant: {report['variant']}")
    print(f"version: {report['version'] or '-'}")
    print(f"resolved_via: {report['resolved_via']}")
    print("\n".join(store_evidence_lines(report)))
    for shadowed in report.get("ambiguous_roots") or []:
        print(
            f"warning: shadowed same-variant install: {shadowed['root'] or '-'} "
            f"({shadowed['resolved_via']})"
        )
    print("assets:")
    assets = report["assets"]
    for key in ASSET_KEYS:
        print(f"  {key}: {assets.get(key) or '-'}")
    broken = report.get("broken_symlinks", [])
    if broken:
        print(f"broken_symlinks: {len(broken)} (see `klt pdk check` for detail)")
    if report.get("pcell_shim") == "missing":
        print(
            "pcell_shim: missing (PyCell package present but its vendored compat "
            "shim is absent/empty; see `klt gen --list-pdk-pcells`)"
        )
    _print_compatibility_text(report)
    alternatives = alternative_variants_warning(report)
    if alternatives:
        print_diagnostic(alternatives)


def _print_check_text(report: dict) -> None:
    print(f"root: {report['root']}")
    print(f"variant: {report['variant']}")
    broken = report["broken_symlinks"]
    if not broken:
        print("broken_symlinks: none")
    else:
        print(f"broken_symlinks: {len(broken)}")
        for entry in broken:
            print(f"  [{entry['asset']}] {entry['path']}")
    _print_compatibility_text(report)


def _print_asap7_models_text(report: dict) -> None:
    print(f"root: {report['root']}")
    print(f"variant: {report['variant']}")
    print(f"cell_library: {report['cell_library']}")
    print(f"revision: {report['revision']}")
    models = report["models"]
    print(
        f"models: {len(models)} "
        f"({report['fetched']} fetched, {report['cached']} cached)"
    )
    for model in models:
        print(f"  {model['path']}  {model['sha256']}  [{model['status']}]")


def _print_compatibility_text(report: dict) -> None:
    """Render the ``compatibility`` status; warn on stderr for mismatch or
    unknown (warning-only, issue #2759 -- never changes the exit code)."""
    expectation = report.get("version_expectation")
    if expectation:
        print(f"version_expectation: {expectation['status']}")
    bundle = report.get("bundle_expectation")
    if bundle:
        print(f"bundle_expectation: {bundle['status']}")
    compat = report.get("compatibility")
    if not compat:
        return
    print(f"compatibility: {compat['status']}")
    warning = compatibility_warning(compat)
    if warning:
        print_diagnostic(warning)


def _print_list_text(report: dict) -> None:
    installs = report["installs"]
    if not installs:
        print("no PDK installs found")
        return
    for index, install in enumerate(installs):
        if index:
            print()
        print(f"root: {install['root']}  ({install['resolved_via']})")
        for variant in install["variants"]:
            version = variant["version"]
            print(f"  {variant['name']}  {version if version is not None else '-'}")


def _print_env_text(report: dict) -> None:
    # Frozen, eval-able shape: `eval "$(klt pdk env)"` depends on these two
    # lines (see docs/cli/pdk.md § "env output stability"). Paths are shell-
    # quoted so a root containing spaces round-trips safely.
    print(f"export PDK_ROOT={shlex.quote(report['root'])}")
    print(f"export PDK={shlex.quote(report['variant'])}")


def _format_supplies(library: dict) -> str:
    """Render a library's supply column: the nominal pick (voltage + Liberty
    corner name), plus any *other* characterised supplies in parentheses --
    e.g. ``1.8V @ tt_025C_1v80`` for a single-supply library, or
    ``1.8V @ tt_025C_1v80 (+ 3.3V, 5.0V)`` for one separately characterised
    at multiple voltages (see ``libraries[].supplies_v``, docs/cli/pdk.md)."""
    voltage = library["nominal_supply_v"]
    if voltage is None:
        return "-"
    text = f"{voltage:g}V @ {library['nominal_corner']}"
    others = [
        other
        for other in library.get("supplies_v", [])
        if not math.isclose(other, voltage, rel_tol=1e-9, abs_tol=1e-9)
    ]
    if others:
        text += " (+ " + ", ".join(f"{other:g}V" for other in others) + ")"
    return text


def _print_cells_text(report: dict) -> None:
    libraries = report["libraries"]
    supply_given = "supply_v" in report

    print(f"pdk: {report['pdk']}")
    if not libraries:
        print(
            "no standard-cell digital libraries found (no `_fd_sc_` or"
            " `_stdcell` entry under libs.ref)"
        )
        return

    headers: tuple[str, ...] = ("library", "devices", "supplies")
    if supply_given:
        headers = headers + ("compatible",)

    rows = []
    for library in libraries:
        devices = "/".join(library["device_flavors"])
        if not devices:
            devices = (
                "unknown" if library.get("device_flavors_status") == "unknown" else "-"
            )
        row: tuple[str, ...] = (library["name"], devices, _format_supplies(library))
        if supply_given:
            row = row + ("yes" if library["compatible"] else "no",)
        rows.append(row)

    render_table(headers, rows, left_aligned={0, 1, 2})

    if supply_given:
        verdict = "compatible library found" if report["any_compatible"] else "NO MATCH"
        print()
        print(f"supply {report['supply_v']:g}V: {verdict}")


def _print_macros_text(report: dict) -> None:
    macros = report["macros"]

    print(f"pdk: {report['pdk']}")
    if not macros:
        print(
            "no hard-macro IP libraries found (no `_fd_ip_` entry or lef+lib "
            "macro library under libs.ref)"
        )
        return

    headers = ("library", "views")
    rows = []
    for macro in macros:
        present = [view for view, has in macro["views"].items() if has]
        rows.append((macro["name"], "/".join(present) or "-"))

    render_table(headers, rows, left_aligned={0, 1})


def _print_decks_text(report: dict) -> None:
    decks = report["decks"]

    print(f"pdk: {report['pdk']}")
    if not decks:
        print("no DRC decks or LVS runsets found under libs.tech/klayout/{drc,lvs}")
        return

    headers = ("deck", "kind", "default", "globals")
    rows: list[tuple[str, ...]] = []
    for deck in decks:
        names = [
            g["name"] if not g["required_by_caller"] else f"{g['name']}*"
            for g in deck["globals"]
        ]
        rows.append(
            (
                deck["name"],
                deck["kind"],
                "yes" if deck["is_default"] else "",
                ", ".join(names) or "-",
            )
        )

    render_table(headers, rows, left_aligned={0, 1, 2, 3})
    print()
    print("* = no default detected; supply with `klt drc|lvs --deck-var name=value`")


def _format_em_field(field: dict) -> str:
    """Render one ``dc_current_density``/``ac_current_density`` summary
    (see :func:`klayout_tools.pdk_em.em_limits`) as a single text-table cell:
    ``"not shipped"``, the agreed value, or the conservative pick flagged
    with every distinct value sources disagreed on."""
    if not field["shipped"]:
        return "not shipped"
    conservative = field["conservative"]
    if field["agrees"]:
        return f"{conservative:g}"
    distinct = sorted({entry["value"] for entry in field["values"]})
    return f"{conservative:g} (DISAGREE: {', '.join(f'{v:g}' for v in distinct)})"


def _print_em_limits_text(report: dict) -> None:
    print(f"pdk: {report['pdk']}")
    print(f"tech_lef_count: {len(report['sources'])}")

    layers = report["layers"]
    if not layers:
        print("no ROUTING/CUT layers found in any resolved tech LEF")
        return

    headers = ("layer", "type", "dc_current_density", "ac_current_density")
    rows = [
        (
            layer["name"],
            layer["type"] or "-",
            _format_em_field(layer["dc_current_density"]),
            _format_em_field(layer["ac_current_density"]),
        )
        for layer in layers
    ]
    render_table(headers, rows, left_aligned={0, 1, 2, 3})

    if report["disagreements"]:
        print()
        print(
            "disagreements (conservative value shown above): "
            + ", ".join(report["disagreements"])
        )


def _num(value, spec: str = "g") -> str:
    """Render an optional number for a text table: ``-`` when ``None``."""
    return "-" if value is None else format(value, spec)


def _print_stackup_text(report: dict) -> None:
    """Render the stackup top-down (descending z), the way a process
    cross-section is drawn. Not part of the JSON contract."""
    print(f"pdk: {report['pdk']} ({report['family']})")
    print(f"corner: {report['corner']}")
    print(f"thickness_source: {report['thickness_source']}")
    print(f"tech_lef_count: {len(report['sources'])}")

    render_table(
        (
            "layer",
            "kind",
            "gds",
            "z0_um",
            "z1_um",
            "t_um",
            "src",
            "Rs_ohm_sq",
            "S_per_m",
        ),
        [
            (
                layer["name"],
                layer["kind"],
                layer["gds_layer"] or "-",
                _num(layer["z0_um"], ".4f"),
                _num(layer["z1_um"], ".4f"),
                _num(layer["thickness_um"]),
                layer["thickness_source"],
                (
                    _num(layer["sheet_resistance_ohm_per_sq"])
                    if layer["kind"] != "via"
                    else f"{_num(layer['via_resistance_ohm'])}/cut"
                ),
                _num(layer["conductivity_S_per_m"], ".4g"),
            )
            for layer in reversed(report["conductors"])
        ],
        left_aligned={0, 1, 2, 6},
    )

    render_table(
        ("dielectric", "material", "z0_um", "z1_um", "t_um", "epsilon_r"),
        [
            (
                layer["name"],
                layer["material"] or "-",
                _num(layer["z0_um"], ".4f"),
                _num(layer["z1_um"], ".4f"),
                _num(layer["thickness_um"], ".4f"),
                _num(layer["permittivity"]),
            )
            for layer in reversed(report["dielectrics"])
        ],
        left_aligned={0, 1},
    )

    notes = [
        (layer["name"], layer["note"])
        for layer in report["dielectrics"]
        if layer["note"]
    ]
    for name, note in notes:
        print(f"  note ({name}): {note}")

    substrate = report["substrate"]
    print()
    print(
        f"substrate: {substrate['name']} ({substrate['material']}), top at"
        f" z = {substrate['z1_um']:g} um, bottom at"
        f" z = {_num(substrate['z0_um'])} um, epsilon_r ="
        f" {_num(substrate['permittivity'])}, resistivity ="
        f" {_num(substrate['resistivity_ohm_cm'])} ohm*cm"
    )
    # A layered wafer (IHP's epi on its bulk, issue #10062) is spelled out one
    # layer per line; a uniform bulk is fully described by the line above.
    layers = report["substrate_layers"]
    for layer in layers if len(layers) > 1 else []:
        print(
            f"  substrate layer {layer['name']} ({layer['material']}): z ="
            f" {_num(layer['z0_um'])} .. {_num(layer['z1_um'])} um, epsilon_r ="
            f" {_num(layer['permittivity'])}, resistivity ="
            f" {_num(layer['resistivity_ohm_cm'])} ohm*cm"
        )

    print()
    print("curated fields (elevation, permittivity) transcribed from:")
    for reference in report["curated_source"]["references"]:
        print(f"  - {reference}")

    if report["warnings"]:
        print()
        print("warnings:")
        for warning in report["warnings"]:
            print(f"  {warning}")


def _print_pcell_check_text(report: dict) -> None:
    pdk = report["pdk"]
    print(f"pdk: {pdk['variant']} ({pdk['version'] or '-'})")
    print(f"pcell_lib_dir: {report['pcell_lib_dir'] or '-'}")

    libraries = report["libraries"]
    unavailable = report["unavailable"]

    if not libraries and not unavailable:
        print("no PDK PCell packages found")
        return

    if libraries:
        print()
        print("importable:")
        for library in libraries:
            print(
                f"  {library['library']}  (package: {library['package']}, "
                f"{len(library['cells'])} cell(s))"
            )

    if unavailable:
        print()
        print("unavailable:")
        for item in unavailable:
            missing = item["missing_dependency"]
            suffix = f"  [missing: {missing}]" if missing else ""
            print(f"  {item['package']}{suffix}")
            print(f"    {item['reason']}")


def _format_corner_skew(section: dict) -> str:
    devices = section.get("devices", [])
    if len({device["skew"] for device in devices}) > 1:
        return ",".join(
            f"{device['flavour']}:{device['skew'] or '-'}" for device in devices
        )
    return section["skew"] or "-"


def _print_corners_text(report: dict) -> None:
    corners = report["corners"]

    print(f"pdk: {report['pdk']}")
    print(f"status: {report['status']}")
    model_lib = report["model_lib"]
    print(f"model_lib: {model_lib if model_lib is not None else '-'}")
    if not corners:
        print(f"no corners resolved ({report['resolved_via']})")
        return
    # A PDK with one corner deck per device family (sg13g2) names each deck
    # on its section entries instead of in the single `model_lib` above.
    for section in corners[0]["sections"]:
        if "model_lib" in section:
            print(f"model_lib[{section['family']}]: {section['model_lib'] or '-'}")

    headers = ("corner", "complete", "families")
    rows = []
    for corner in corners:
        families = " ".join(
            f"{section['family']}={_format_corner_skew(section)}"
            for section in corner["sections"]
        )
        complete = "yes" if corner["complete"] else "no"
        rows.append((corner["corner"], complete, families))

    render_table(headers, rows, left_aligned={0, 2})
