"""``klt gen`` command: run a layout generator request, or list generators.

Four modes, all emitting through the shared envelope helpers in
:mod:`.output` -- see ``docs/json-contract.md``:

- ``--list`` — enumerate klt's own built-in generators.
- ``--list-pdk-pcells`` — enumerate the PCell libraries the **resolved PDK
  itself** ships under ``libs.tech/klayout/python/`` or
  ``tech/pymacros/`` (issue #1535).
- ``--pdk-pcell <library>/<cell>`` — instantiate one of those vendor PCells.
- ``<generator>`` — run one of klt's own built-in generators.

The ``cmos_row`` generator takes a SPICE subcircuit rather than PCell
parameters and publishes its own ``klt.cmos_row.report/1`` document
(:mod:`klayout_tools.gen_cmos_row`, ``docs/cli/gen-cmos-row.md``).

Exit codes (see ``docs/cli/gen.md`` for the full table):
    0 - generation succeeded (or a --list*/enumeration succeeded)
    1 - application error: unknown generator, unknown PDK PCell
        library/cell, a PDK PCell package that cannot be imported here,
        unresolvable PDK, invalid params, or a write failure -- returned by
        ``emit_error`` as ``output.ERROR_EXIT_CODE``
    2 - usage error (missing generator name with no mode flag, two mode
        flags at once, a generator name alongside --pdk-pcell, bad --format
        value) -- from argparse or this module's own usage check

The two usage errors this module detects itself (rather than argparse) are
reported through ``emit_error`` with ``exit_code=EXIT_USAGE_ERROR``, so they
carry the documented JSON envelope under ``--format json`` while keeping
exit 2 distinct from an application error's exit 1 (issue #2029). Argparse's
own usage errors stay plain text, per ``docs/json-contract.md``'s carve-out.
"""

import argparse
import os
import sys
from contextlib import ExitStack
from functools import partial

from .._broken_pipe import silence
from ..cmos_row import RowError
from ..gen import (
    REQUEST_SCHEMA,
    GenError,
    generate,
    list_generators,
    load_params_arg,
)
from ..gen_cmos_row import GENERATOR as CMOS_ROW
from ..gen_cmos_row import RowOutputs, generate_row, list_entry
from ..gen_params import load_params_source
from ..pdk_pcell import generate_pdk_pcell, list_pdk_pcells
from .output import EXIT_USAGE_ERROR, emit_error, emit_success


def run(args: argparse.Namespace) -> int:
    if args.list:
        report = list_generators()
        report["generators"] = sorted(
            [*report["generators"], list_entry()], key=lambda g: g["name"]
        )
        emit_success(report, args.format, _print_list_text)
        return 0

    if args.list_pdk_pcells:
        try:
            report = list_pdk_pcells(variant=args.pdk, root=args.pdk_root)
        except GenError as exc:
            return emit_error("gen", str(exc), args.format)
        emit_success(report, args.format, _print_pdk_pcell_list_text)
        return 0

    if args.pdk_pcell:
        if args.generator:
            return emit_error(
                "gen",
                "--pdk-pcell instantiates the PDK's own PCell, so a "
                f"generator name ('{args.generator}') cannot be given too",
                args.format,
                exit_code=EXIT_USAGE_ERROR,
            )
        return _run_pdk_pcell(args)

    if not args.generator:
        return emit_error(
            "gen",
            "a generator name is required (or pass --list, "
            "--list-pdk-pcells, or --pdk-pcell)",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )

    if args.generator == CMOS_ROW:
        return _run_cmos_row(args)

    try:
        params = load_params_arg(args.params)
    except GenError as exc:
        return emit_error("gen", str(exc), args.format)

    request = {
        "schema": REQUEST_SCHEMA,
        "generator": args.generator,
        "pdk": {"variant": args.pdk, "root": args.pdk_root},
        "params": params,
        "options": {"cell_name": args.cell_name, "output": args.output},
    }

    try:
        report = generate(request)
    except GenError as exc:
        return emit_error("gen", str(exc), args.format)

    emit_success(report, args.format, _print_text)
    return 0


def _run_cmos_row(args: argparse.Namespace) -> int:
    """``cmos_row`` mode: a GDS and row report from a SPICE subcircuit.

    It draws from klt's curated rules and reads no PDK install, so
    ``--pdk-root`` is refused rather than ignored. A row failure carries its
    documented code as ``error.code``.
    """
    if args.pdk_root:
        return emit_error(
            "gen",
            "--pdk-root does not apply to cmos_row, which reads no PDK install",
            args.format,
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        with ExitStack() as files:
            params, source = load_params_source(args.params, files)
            generate_row(
                params,
                pdk=args.pdk or os.environ.get("PDK"),
                cell_name=args.cell_name,
                output=args.output,
                params_file=args.params if source else None,
                params_source=source,
                deliver=partial(_deliver_row, args.format),
            )
    except GenError as exc:
        return emit_error("gen", str(exc), args.format, code="invalid_params")
    except RowError as exc:
        return emit_error("gen", str(exc), args.format, code=exc.code)
    return 0


def _deliver_row(format: str, outputs: RowOutputs) -> None:
    """Print the result while the publication can still be undone. As for every
    verb, an absent stdout or a reader that has gone is not a failure."""
    try:
        emit_success(outputs.report, format, lambda _: _print_row_text(outputs))
    except OSError as exc:
        silence(sys.stdout, restore=True)  # else the exit flush fails again
        raise OSError(exc.errno, exc.strerror, "<stdout>") from exc


def _run_pdk_pcell(args: argparse.Namespace) -> int:
    """``--pdk-pcell`` mode: instantiate a PCell the resolved PDK ships.

    ``PdkPCellError`` subclasses ``GenError``, so every failure here lands in
    the same application-error envelope (exit 1) an unknown built-in
    generator name does -- including a vendor package whose own top-level
    imports fail, which is reported naming the missing module, never as a
    traceback.
    """
    try:
        params = load_params_arg(args.params)
    except GenError as exc:
        return emit_error("gen", str(exc), args.format)

    request = {
        "schema": REQUEST_SCHEMA,
        "pdk_pcell": args.pdk_pcell,
        "pdk": {"variant": args.pdk, "root": args.pdk_root},
        "params": params,
        "options": {"cell_name": args.cell_name, "output": args.output},
    }

    try:
        report = generate_pdk_pcell(request)
    except GenError as exc:
        return emit_error("gen", str(exc), args.format)

    emit_success(report, args.format, _print_pdk_pcell_text)
    return 0


def _print_list_text(report: dict) -> None:
    generators = report["generators"]
    if not generators:
        print("no generators available")
        return
    for index, generator in enumerate(generators):
        if index:
            print()
        print(f"{generator['name']}  -  {generator['summary']}")
        for param in generator["params"]:
            print(
                f"  {param['name']} ({param['type']}, default={param['default']!r})"
                f"  {param['description']}"
            )


def _print_row_text(outputs: RowOutputs) -> None:
    report = outputs.report
    print(f"generator: {CMOS_ROW}")
    print(f"cell_name: {report['cell']}")
    print(f"gds_path: {outputs.gds_path}")
    print(f"report_path: {outputs.report_path}")
    print(f"pdk: {report['pdk']}")
    print(f"width_dbu: {report['width_dbu']}  (dbu_um: {report['dbu_um']})")
    breaks = report["break_counts"]
    print(f"breaks: n={breaks['n']} p={breaks['p']}")
    print(f"aligned_pairs: {report['aligned_pair_count']}")
    print()
    print("ports:")
    for port in report["ports"]:
        print(
            f"  {port['name']}  edge={port['edge']}  x_dbu={port['x_dbu']}  "
            f"y_dbu={port['y_dbu']}  layer={port['layer']}"
        )


def _print_pdk_pcell_list_text(report: dict) -> None:
    pdk = report["pdk"]
    print(f"pdk: {pdk['variant']} ({pdk['version'] or '-'})")
    print(f"pcell_lib_dir: {report['pcell_lib_dir'] or '-'}")

    libraries = report["libraries"]
    if not libraries:
        if report["pcell_lib_dir"] is None:
            searched = report.get("searched_dirs") or []
            print(
                "no PDK PCell libraries loaded; searched: "
                + (", ".join(searched) if searched else "(no klayout asset dir)")
            )
        else:
            print("no PDK PCell libraries loaded")
    for library in libraries:
        print()
        print(f"{library['library']}  (package: {library['package']})")
        if library["description"]:
            print(f"  {library['description']}")
        for cell in library["cells"]:
            print(f"  {library['library']}/{cell['name']}")
            for param in cell["params"]:
                suffix = "" if param["settable"] else "  [not settable]"
                detail = f"{param['type']}, default={param['default']!r}"
                if param["choices"]:
                    detail += f", choices={param['choices']!r}"
                print(f"    {param['name']} ({detail})  {param['description']}{suffix}")

    unavailable = report["unavailable"]
    if unavailable:
        print()
        print("unavailable packages:")
        for item in unavailable:
            print(f"  {item['package']}: {item['reason']}")


def _print_pdk_pcell_text(report: dict) -> None:
    ref = report["pdk_pcell"]
    print(f"pdk_pcell: {ref['library']}/{ref['cell']}  (package: {ref['package']})")
    if "source" in ref:
        print(f"source: {ref['source']}  ({ref['substitute']['summary']})")
    _print_text(report)


def _print_text(report: dict) -> None:
    print(f"generator: {report['generator']}")
    print(f"cell_name: {report['cell_name']}")
    print(f"gds_path: {report['gds_path']}")
    pdk = report["pdk"]
    print(f"pdk: {pdk['variant']} ({pdk['version'] or '-'})")
    print(f"dbu_um: {report['dbu_um']}")
    bbox = report["bbox_um"]
    print(f"bbox_um: ({bbox['x0']}, {bbox['y0']}) - ({bbox['x1']}, {bbox['y1']})")
    print(f"device_count: {report['device_count']}")

    ports = report["ports"]
    if ports:
        print()
        print("ports:")
        for port in ports:
            print(
                f"  {port['name']}  x={port['x_um']}  y={port['y_um']}  "
                f"width={port['width_um']}  dir={port['direction_deg']}"
            )

    warnings = report["warnings"]
    if warnings:
        print()
        print("warnings:")
        for warning in warnings:
            print(f"  {warning}")
