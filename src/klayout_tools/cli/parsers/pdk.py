"""``klt pdk`` argument parser (moved out of ``parser.py`` as a pure move:
``parser.py`` is at its file-size ratchet ceiling and may not grow, and the
``pdk asap7-models`` subcommand (issue #8772) is what would have grown it).
Parser registration lives here; the ``run_*`` handlers stay in
:mod:`.pdk_cmd`. Parser-wide helpers are callables the caller passes in, so
this module never imports :mod:`parser` back. See docs/cli/pdk.md.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from ... import pdk_stackup
from ...pdk_asap7_models import DEFAULT_URL_BASE
from .. import pdk_cmd, pdk_osdi_cmd
from ..pdk_expect import add_expect_bundle_arg, add_expect_version_arg


def add_pdk_parser(
    subparsers: argparse._SubParsersAction,
    _no_subcommand_handler: Callable[..., Any],
    _add_pdk_args: Callable[..., Any],
    _add_format_arg: Callable[..., Any],
) -> None:
    """Register PDK discovery, model verification and inspection commands."""

    pdk_parser = subparsers.add_parser(
        "pdk",
        help="discover and resolve an installed PDK",
        description=(
            "Locate an installed open_pdks-layout PDK (open_pdks, volare, or "
            "ciel) and report its root, variant, version stamp, and per-tool "
            "asset directories as structured data. This is the one shared "
            "PDK_ROOT resolver every downstream tool imports instead of "
            "re-implementing the lookup. Fully headless; safe in CI."
        ),
    )
    pdk_sub = pdk_parser.add_subparsers(dest="pdk_command", metavar="<subcommand>")

    pdk_parser.set_defaults(func=_no_subcommand_handler(pdk_parser))

    find_parser = pdk_sub.add_parser(
        "find",
        help="resolve one PDK install/variant and report its paths",
        description=(
            "Resolve a single PDK install and variant via the documented "
            "resolution order and emit its root, variant, version, how it was "
            "resolved, and its per-tool asset directories."
        ),
    )
    _add_pdk_args(
        find_parser,
        pdk_help="variant to resolve (e.g. sky130A); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    add_expect_version_arg(find_parser)
    find_parser.add_argument(
        "--portable-paths",
        action="store_true",
        help=(
            "rewrite the report's host paths to a committable form (issue "
            "#11261, mirroring `klt drc --portable-paths`): root and every "
            "shipped asset, and each broken_symlinks[].path, become "
            "$PDK_ROOT and $PDK_ROOT/<relative>; any other path outside the "
            "root becomes ~/... under $HOME or null. The report gains "
            "portable_paths: true and passes `klt env-provenance "
            "lint-envelope` with an empty allow-list. Default off: the "
            "report is unchanged. See docs/cli/pdk.md"
        ),
    )
    _add_format_arg(find_parser)
    find_parser.set_defaults(func=pdk_cmd.run_find)

    list_parser = pdk_sub.add_parser(
        "list",
        help="enumerate every PDK install and variant discovered",
        description=(
            "Enumerate every install and variant found across the full search "
            "order. An empty result is success (exit 0), not an error."
        ),
    )
    _add_pdk_args(
        list_parser,
        pdk_root_help="restrict the scan to this install root",
        include_pdk=False,
    )
    _add_format_arg(list_parser)
    list_parser.set_defaults(func=pdk_cmd.run_list)

    env_parser = pdk_sub.add_parser(
        "env",
        help="emit the resolved paths as eval-able shell exports",
        description=(
            "Emit the resolved install as shell `export` lines "
            '(`eval "$(klt pdk env)"`) so an interactive simulator or '
            "schematic-editor session uses the same install the automated "
            "tooling picked. --format json emits the same payload as `find`."
        ),
    )
    _add_pdk_args(
        env_parser,
        pdk_help="variant to resolve (e.g. sky130A); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    _add_format_arg(
        env_parser, help="output format (default: text; text emits shell exports)"
    )
    env_parser.set_defaults(func=pdk_cmd.run_env)

    check_parser = pdk_sub.add_parser(
        "check",
        help="resolve one PDK install/variant and flag dangling symlinks",
        description=(
            "Resolve a single PDK install/variant (same paths `find` emits) "
            "and additionally exit non-zero when any of its asset "
            "directories contain a dangling symlink -- a symlink whose "
            "target does not exist, e.g. a standalone `ihp-sg13cmos5l` "
            "install whose xschem device symbols are relative symlinks into "
            "a sibling `ihp-sg13g2` checkout the install does not contain. "
            "`find`/`list` already resolve such an install (it looks "
            "complete on disk); `check` is the scriptable CI gate that "
            "catches part of it being unusable."
        ),
    )
    _add_pdk_args(
        check_parser,
        pdk_help="variant to resolve (e.g. sky130A); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    add_expect_version_arg(check_parser)
    add_expect_bundle_arg(check_parser)
    _add_format_arg(check_parser)
    check_parser.set_defaults(func=pdk_cmd.run_check)
    pdk_osdi_cmd.add_parser(pdk_sub, _add_pdk_args, _add_format_arg)

    asap7_models_parser = pdk_sub.add_parser(
        "asap7-models",
        help="fetch the pinned ASAP7 RVT/TT Verilog cell models and print their root",
        description=(
            "Fetch the five ASAP7 RVT/TT behavioural Verilog cell models "
            "(AO, INVBUF, OA, SEQ, SIMPLE) at the pinned standard-cell "
            "revision into the klt cache, SHA-256-check every file against "
            "the digests shipped with klt, and print a descriptor root "
            "usable as request.pdk.root for gate-level `klt "
            "functional-verification`: "
            '{"variant": "asap7", "root": <root>, "cell_library": '
            '"asap7sc7p5t_rvt"}. A cached root is re-checked on every run; '
            "a missing or changed model is fetched again, and a model that "
            "cannot be fetched or does not match its pin is named in a "
            "nonzero exit with no root returned."
        ),
    )
    asap7_models_parser.add_argument(
        "--cache-dir",
        dest="cache_dir",
        default=None,
        metavar="DIR",
        help=(
            "publish the root under DIR instead of the klt cache root "
            "($KLT_CACHE_DIR when set, else ${XDG_CACHE_HOME:-~/.cache}/klt)"
        ),
    )
    asap7_models_parser.add_argument(
        "--from",
        dest="url_base",
        default=DEFAULT_URL_BASE,
        metavar="URL",
        help=(
            "fetch <URL>/<model file> instead of the pinned upstream "
            "(a mirror, or a file:// directory holding the Verilog/ files); "
            "the expected SHA-256 digests are unchanged"
        ),
    )
    _add_format_arg(asap7_models_parser)
    asap7_models_parser.set_defaults(func=pdk_cmd.run_asap7_models)

    cells_parser = pdk_sub.add_parser(
        "cells",
        help="report standard-cell library device flavor(s) / nominal supply",
        description=(
            "Report, per standard-cell digital library (libs.ref entries "
            "named `*_fd_sc_*` or `*_stdcell*`) under the resolved variant: "
            "the nfet/pfet device flavor(s) its cells instantiate "
            "(spice/<lib>.spice), and "
            "the nominal supply its .lib timing views are characterised at. "
            "With --supply, adds a per-library compatibility verdict and "
            "exits non-zero (3) when no library matches, so this can gate CI."
        ),
    )
    _add_pdk_args(
        cells_parser,
        pdk_help="variant to resolve (e.g. sky130A); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    cells_parser.add_argument(
        "--supply",
        type=float,
        default=None,
        help=(
            "caller-stated supply in volts; adds a compatibility verdict per "
            "library and exits 3 when no library is compatible"
        ),
    )
    _add_format_arg(cells_parser)
    cells_parser.set_defaults(func=pdk_cmd.run_cells)

    macros_parser = pdk_sub.add_parser(
        "macros",
        help="report hard-macro IP libraries (`*_fd_ip_*` or lef+lib) and their views",
        description=(
            "Report, per hard-macro IP library (libs.ref entries named "
            "`*_fd_ip_*`, or ones shipping both `lef` and `lib` views such as "
            "IHP's `sg13g2_sram`; e.g. an SRAM/ROM compiler output) under the "
            "resolved variant: which views it ships (GDS, LEF, Liberty "
            "(`lib`), CDL, SPICE, Verilog). This is the sibling command to "
            "`klt pdk cells`, which deliberately excludes these libraries -- "
            "see `klt pdk cells --help`."
        ),
    )
    _add_pdk_args(
        macros_parser,
        pdk_help="variant to resolve (e.g. sky130A); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    _add_format_arg(macros_parser)
    macros_parser.set_defaults(func=pdk_cmd.run_macros)

    decks_parser = pdk_sub.add_parser(
        "decks",
        help="list a PDK's KLayout DRC decks/LVS runsets and their -rd globals",
        description=(
            "List the `.lydrc`/`.drc` KLayout DRC decks and `.lvs` LVS runsets "
            "(kind `lvs`) under the resolved variant's libs.tech/klayout, which "
            "one `klt drc`/`klt lvs --pdk` runs (`is_default`), and a static "
            "scan of the `-rd` globals each consumes (`required_by_caller`, "
            "`default`). Use it to pick a sibling deck for `klt drc --deck-file` "
            "and the `--deck-var` flags it needs; filter on `kind` for DRC only."
        ),
    )
    _add_pdk_args(
        decks_parser,
        pdk_help="variant to resolve (e.g. sky130A); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    _add_format_arg(decks_parser)
    decks_parser.set_defaults(func=pdk_cmd.run_decks)

    corners_parser = pdk_sub.add_parser(
        "corners",
        help="report SPICE process corners and which device families they skew",
        description=(
            "Report, for the resolved variant's golden ngspice model deck: "
            "the available top-level SPICE process corner names, and per "
            "corner, which curated device families (mos/bjt/diode/resistor/"
            "mim_cap/mos_cap for gf180mcu; mos/resistor_cap for sky130) "
            "resolve to a skewed section, a param-driven skew on a shared "
            "model, or the typical section. `complete` flags a corner that "
            "leaves one or more families at typical -- the silent-typical "
            "bug this command exists to surface."
        ),
    )
    _add_pdk_args(
        corners_parser,
        pdk_help="variant to resolve (e.g. gf180mcuD); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    _add_format_arg(corners_parser)
    corners_parser.set_defaults(func=pdk_cmd.run_corners)

    em_limits_parser = pdk_sub.add_parser(
        "em-limits",
        help="report per-layer electromigration current-density limits",
        description=(
            "Parse every tech LEF the resolved variant ships (every "
            "libs_ref entry with a techlef/ directory, whatever its naming "
            "convention -- not just _fd_sc_-named standard-cell libraries) "
            "and report, per ROUTING/CUT layer, the DCCURRENTDENSITY/"
            "ACCURRENTDENSITY limits declared -- flagging any layer where "
            "the shipped tech LEFs disagree, and returning the "
            "conservative (lower) value by default. A cut/via layer with "
            "no declared current density (e.g. a diffusion/poly contact "
            "layer) is reported with an explicit 'not shipped' result "
            "rather than being silently omitted."
        ),
    )
    _add_pdk_args(
        em_limits_parser,
        pdk_help="variant to resolve (e.g. gf180mcuD); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    _add_format_arg(em_limits_parser)
    em_limits_parser.set_defaults(func=pdk_cmd.run_em_limits)

    pcell_check_parser = pdk_sub.add_parser(
        "pcell-check",
        help="probe whether the resolved variant's own KLayout PCell "
        "packages are importable here",
        description=(
            "Attempt to import every KLayout PyCell package the resolved "
            "variant ships under `libs.tech/klayout/python/` and report "
            "which ones loaded (with their library/cell names) vs. which "
            "are unavailable here and why -- naming the missing Python "
            "module for a genuinely missing third-party dependency, and "
            "flagging a vendored git-submodule directory that checked out "
            "empty (a release tarball install that omits submodule "
            "contents) with a dedicated, actionable reason. This is the "
            "same probe `klt gen --list-pdk-pcells` already computes "
            "(issue #1535), surfaced here so a caller checking PDK health "
            "does not need to invoke `klt gen` at all. A PDK shipping no "
            "PyCell library at all is still exit 0 -- there is nothing to "
            "import."
        ),
    )
    _add_pdk_args(
        pcell_check_parser,
        pdk_help="variant to resolve (e.g. ihp-sg13g2); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    _add_format_arg(pcell_check_parser)
    pcell_check_parser.set_defaults(func=pdk_cmd.run_pcell_check)

    stackup_parser = pdk_sub.add_parser(
        "stackup",
        help="report the variant's process cross-section (elevation, "
        "thickness, permittivity, conductivity)",
        description=(
            "Emit the resolved variant's process stack-up as structured "
            "data -- the z-axis information a GDSII/OASIS file does not "
            "carry and an external E&M/field solver requires. Per "
            "conductor/via layer: elevation (z0/z1), thickness, sheet "
            "resistance (or per-cut resistance) and derived conductivity; "
            "per dielectric: z-range and relative permittivity. Thickness "
            "and resistance are read from the install's tech LEFs when "
            "available, with curated fallback values. Elevation and "
            "permittivity are not stated in any tech LEF and come from a "
            "curated per-variant table (the family default for a variant "
            "without one of its own) whose published, open sources each "
            "entry cites (see `curated_source.references`). A variant whose "
            "family has no curated entry is an explicit error, not a "
            "partial stack."
        ),
    )
    _add_pdk_args(
        stackup_parser,
        pdk_help="variant to resolve (e.g. sky130A); overrides $PDK",
        pdk_root_help="explicit install root; overrides $PDK_ROOT and the search order",
    )
    stackup_parser.add_argument(
        "--corner",
        default=pdk_stackup.DEFAULT_CORNER,
        help=(
            "tech-LEF parasitic corner to read thickness/resistance from "
            f"(default: {pdk_stackup.DEFAULT_CORNER}); real sky130 installs "
            "ship min/nom/max and their sheet resistances differ by corner"
        ),
    )
    stackup_parser.add_argument(
        "--thickness",
        choices=pdk_stackup.THICKNESS_SOURCES,
        default=pdk_stackup.DEFAULT_THICKNESS_SOURCE,
        help=(
            "which published film thickness drives the emitted geometry "
            f"(default: {pdk_stackup.DEFAULT_THICKNESS_SOURCE}). `curated` "
            "keeps the stack gap-free (each level's z1 is exactly the next "
            "level's z0); `tech-lef` uses the install's own declared "
            "THICKNESS, which in real sky130 installs is ~10 nm thinner and "
            "so leaves each metal short of the via above it. Both readings "
            "are reported either way (curated_thickness_um / "
            "lef_thickness_um)"
        ),
    )
    _add_format_arg(stackup_parser)
    stackup_parser.set_defaults(func=pdk_cmd.run_stackup)
