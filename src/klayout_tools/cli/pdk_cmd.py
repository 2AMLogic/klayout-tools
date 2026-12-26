"""``klt pdk`` command: discover/resolve an installed PDK.

Thirteen subcommands, all emitting through the shared envelope helpers in
:mod:`.output` (see ``docs/json-contract.md``):

- ``find`` — resolve one install/variant and report its paths.
- ``list`` — enumerate every install/variant discovered.
- ``env``  — the resolved paths as eval-able shell ``export`` lines.
- ``check`` — resolve one install/variant and exit non-zero if any of its
  asset directories contain a dangling symlink (issue #1406) -- a scriptable
  CI gate for the "install looks complete but part of it cannot actually be
  opened" failure mode ``find``/``env`` also report but do not gate on.
- ``osdi`` — digest-verify (and optionally load-probe) the resolved variant's
  declared ngspice OSDI model set (:mod:`.pdk_osdi_cmd`).
- ``asap7-models`` — fetch the pinned ASAP7 RVT/TT Verilog cell models into
  the klt cache, SHA-256-check them, and print a root usable as
  ``request.pdk.root`` (issue #8772; :mod:`klayout_tools.pdk_asap7_models`).
- ``cells`` — per standard-cell library device flavor(s) and nominal supply.
- ``macros`` — per hard-macro IP library (`*_fd_ip_*` or lef+lib), which views it ships.
- ``decks`` — the KLayout DRC decks and LVS runsets the variant ships and the
  ``-rd`` globals each consumes (issues #3816, #5827).
- ``corners`` — per SPICE process corner, which device families skew vs.
  resolve to typical.
- ``em-limits`` — per-layer electromigration current-density limits declared
  across every tech LEF the variant ships, flagging cross-file disagreements
  (issue #1215).
- ``pcell-check`` — attempt to import every KLayout PyCell package the
  resolved variant ships under ``libs.tech/klayout/python/`` and report
  which ones loaded vs. which are unavailable and why (issue #1610). This is
  the same importability probe ``klt gen --list-pdk-pcells`` already
  computes (issue #1535), surfaced here so a caller checking PDK health does
  not need to invoke ``klt gen`` at all.

- ``stackup`` — the variant's process cross-section: per conductor/via layer
  its elevation, thickness and sheet resistance/conductivity, and per
  dielectric its z-range and relative permittivity (issue #1609). Unlike
  ``em-limits``, this is not a pure live parse — real tech LEFs carry no
  elevation and no permittivity, so those come from a curated per-variant
  table (:mod:`klayout_tools.pdk_stackup`; the family default for a variant
  without a table of its own) and the rest is derived live.

The discovery logic itself lives in :mod:`klayout_tools.pdk`; these handlers
only translate flags into library calls and render the result — the
``--format text`` renderers themselves live in :mod:`.pdk_text`. ``pcell-check``,
``stackup`` and ``em-limits`` are the exceptions: they defer to
:func:`klayout_tools.pdk_pcell.list_pdk_pcells`,
:func:`klayout_tools.pdk_stackup.stackup` and :func:`klayout_tools.pdk_em.em_limits`
respectively, since the PyCell-import probe, the curated stackup table and the tech-LEF
EM parser each live alongside their module's machinery, not in :mod:`klayout_tools.pdk`.
"""

import argparse

from ..pdk import (
    PdkNotFoundError,
    drc_decks,
    find_pdk,
    list_corners,
    list_hard_macro_libraries,
    list_pdks,
)
from ..pdk_asap7_models import Asap7ModelsError, acquire_asap7_models
from ..pdk_cells import list_cell_libraries
from ..pdk_em import em_limits
from ..pdk_pcell import PdkPCellError, list_pdk_pcells
from ..pdk_root_token import portable_pdk_report
from ..pdk_stackup import PdkStackupError, stackup
from .output import (
    ERROR_EXIT_CODE,
    EXIT_USAGE_ERROR,
    emit_error,
    emit_success,
)
from .pdk_expect import bundle_expectation, expectations_exit
from .pdk_text import (
    _print_asap7_models_text,
    _print_cells_text,
    _print_check_text,
    _print_corners_text,
    _print_decks_text,
    _print_em_limits_text,
    _print_env_text,
    _print_find_text,
    _print_list_text,
    _print_macros_text,
    _print_pcell_check_text,
    _print_stackup_text,
)

#: `klt pdk cells --supply` exit code when no library is compatible (ran
#: fine, just no match) -- distinct from 1 (PdkNotFoundError) and 2 (argparse
#: usage errors), so this can gate CI the way `klt drc`'s violations exit
#: code does. See ``docs/cli/pdk.md``.
EXIT_NO_COMPATIBLE_LIBRARY = 3

#: `klt pdk check` exit code when the resolved install's asset directories
#: contain one or more dangling symlinks (issue #1406) -- ran fine, resolved
#: an install, but part of it cannot actually be opened. Distinct from every
#: other `klt pdk` exit code (1 PdkNotFoundError, 2 argparse usage errors, 3
#: EXIT_NO_COMPATIBLE_LIBRARY) so a CI gate can tell "no PDK" apart from "a
#: PDK, but a broken one" apart from "a supply mismatch". See docs/cli/pdk.md.
EXIT_BROKEN_SYMLINKS = 4

#: `klt pdk pcell-check` exit code when one or more of the resolved variant's
#: KLayout PyCell packages could not be imported here (issue #1610) -- ran
#: fine, resolved an install, but part of its PCell library is unusable in
#: this environment. Distinct from every other `klt pdk` exit code so a CI
#: gate can tell this apart from "no PDK"/"a broken symlink"/"a supply
#: mismatch". A PDK shipping no PyCell library at all (`pcell_lib_dir` is
#: `null`) is still exit `0` -- there is nothing to import, so nothing is
#: unavailable. See docs/cli/pdk.md.
EXIT_PCELL_UNAVAILABLE = 5

#: `klt pdk find`/`check --expect-version` exit code when the installed
#: identity is a `mismatch` or `unknown` (fail closed) against the caller's
#: pin (issue #3810). The normal payload is still emitted. Lower codes win:
#: `check`'s EXIT_BROKEN_SYMLINKS (4) is returned in preference. The same
#: code serves `check --expect-bundle-sha256` (issue #5624). See
#: docs/cli/pdk.md.
EXIT_VERSION_MISMATCH = 6


def run_find(args: argparse.Namespace) -> int:
    try:
        report = find_pdk(
            variant=args.pdk, root=args.pdk_root, expect_version=args.expect_version
        )
    except PdkNotFoundError as exc:
        return emit_error("pdk find", str(exc), args.format)

    if args.portable_paths:
        report = portable_pdk_report(report)
    emit_success(report, args.format, _print_find_text)

    return expectations_exit(report, EXIT_VERSION_MISMATCH)


def run_list(args: argparse.Namespace) -> int:
    report = list_pdks(root=args.pdk_root)
    emit_success(report, args.format, _print_list_text)
    return 0


def run_env(args: argparse.Namespace) -> int:
    try:
        report = find_pdk(variant=args.pdk, root=args.pdk_root)
    except PdkNotFoundError as exc:
        return emit_error("pdk env", str(exc), args.format)

    emit_success(report, args.format, _print_env_text)
    return 0


def run_check(args: argparse.Namespace) -> int:
    try:
        report = find_pdk(
            variant=args.pdk, root=args.pdk_root, expect_version=args.expect_version
        )
    except PdkNotFoundError as exc:
        return emit_error("pdk check", str(exc), args.format)

    bundle_expectation(report, args.expect_bundle_sha256)
    emit_success(report, args.format, _print_check_text)

    expectation_exit = expectations_exit(report, EXIT_VERSION_MISMATCH)
    if report["broken_symlinks"]:
        return EXIT_BROKEN_SYMLINKS
    return expectation_exit


def run_cells(args: argparse.Namespace) -> int:
    try:
        report = list_cell_libraries(
            variant=args.pdk, root=args.pdk_root, supply=args.supply
        )
    except PdkNotFoundError as exc:
        return emit_error("pdk cells", str(exc), args.format)

    emit_success(report, args.format, _print_cells_text)

    if args.supply is not None and not report["any_compatible"]:
        return EXIT_NO_COMPATIBLE_LIBRARY
    return 0


def run_macros(args: argparse.Namespace) -> int:
    try:
        report = list_hard_macro_libraries(variant=args.pdk, root=args.pdk_root)
    except PdkNotFoundError as exc:
        return emit_error("pdk macros", str(exc), args.format)

    emit_success(report, args.format, _print_macros_text)
    return 0


def run_decks(args: argparse.Namespace) -> int:
    try:
        report = drc_decks(variant=args.pdk, root=args.pdk_root)
    except PdkNotFoundError as exc:
        return emit_error("pdk decks", str(exc), args.format)

    emit_success(report, args.format, _print_decks_text)
    return 0


def run_corners(args: argparse.Namespace) -> int:
    try:
        report = list_corners(variant=args.pdk, root=args.pdk_root)
    except PdkNotFoundError as exc:
        return emit_error("pdk corners", str(exc), args.format)

    emit_success(report, args.format, _print_corners_text)
    return 0


def run_em_limits(args: argparse.Namespace) -> int:
    try:
        report = em_limits(variant=args.pdk, root=args.pdk_root)
    except PdkNotFoundError as exc:
        return emit_error("pdk em-limits", str(exc), args.format)

    emit_success(report, args.format, _print_em_limits_text)
    return 0


def run_stackup(args: argparse.Namespace) -> int:
    try:
        report = stackup(
            variant=args.pdk,
            root=args.pdk_root,
            corner=args.corner,
            thickness=args.thickness,
        )
    except (PdkNotFoundError, PdkStackupError) as exc:
        return emit_error("pdk stackup", str(exc), args.format)

    emit_success(report, args.format, _print_stackup_text)
    return 0


def run_pcell_check(args: argparse.Namespace) -> int:
    try:
        report = list_pdk_pcells(variant=args.pdk, root=args.pdk_root)
    except PdkPCellError as exc:
        return emit_error("pdk pcell-check", str(exc), args.format)

    emit_success(report, args.format, _print_pcell_check_text)

    if report["unavailable"]:
        return EXIT_PCELL_UNAVAILABLE
    return 0


def run_asap7_models(args: argparse.Namespace) -> int:
    try:
        report = acquire_asap7_models(cache_dir=args.cache_dir, url_base=args.url_base)
    except Asap7ModelsError as exc:
        usage_error = exc.code == "asap7_models_bad_source"
        return emit_error(
            "pdk asap7-models",
            str(exc),
            args.format,
            exit_code=EXIT_USAGE_ERROR if usage_error else ERROR_EXIT_CODE,
            code=exc.code,
            details=exc.details,
        )

    emit_success(report, args.format, _print_asap7_models_text)
    return 0
