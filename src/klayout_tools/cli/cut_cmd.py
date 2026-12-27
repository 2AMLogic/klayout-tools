"""``klt cut`` command: write a copy of a stream with selected shapes removed,
and serialise the result as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/cut.md`` for the full table):
    0 - the cut copy was written
    1 - failed to run (bad file, unknown --remove-cell/--top/--remove-layer,
        a malformed or degenerate --remove-box, rules that removed nothing,
        an --output whose name selects Magic output, that is the input or
        that cannot be written) -- returned by ``emit_error`` as
        ``output.ERROR_EXIT_CODE``; the removed-nothing case carries
        ``error.code`` ``nothing_removed``
    (2 is reserved for argparse usage errors, as with every other ``klt``
    subcommand.)
"""

from __future__ import annotations

import argparse

from .._layer_spec import parse_layer_spec
from .._region_box import load_region
from ..cut import CutError, run_cut
from .output import emit_error, emit_success, render_table


def run(args: argparse.Namespace) -> int:
    try:
        report = run_cut(
            args.file,
            args.output,
            layers=_load_layers(args.remove_layer),
            cell=args.remove_cell,
            top=args.top,
            box_um=_load_box(args.remove_box),
        )
    except CutError as exc:
        return emit_error(
            "cut", str(exc), args.format, code=exc.code, carried=(args.output,)
        )

    emit_success(report, args.format, _print_text)
    return 0


def _load_layers(specs: list[str] | None) -> list[tuple[int, int]]:
    """Every ``--remove-layer`` as an ``(layer, datatype)`` pair, in order.

    The empty list when the flag was not given: ``run_cut`` refuses it as a
    request that cannot remove anything.
    """
    return [parse_layer_spec(spec, "--remove-layer", CutError) for spec in specs or []]


def _load_box(value: str | None) -> tuple[float, float, float, float] | None:
    """Resolve ``--remove-box`` through the shared ``--region`` validator.

    Takes the documented ``x0,y0,x1,y1`` spelling and the inline JSON
    ``[left, bottom, right, top]`` array every ``--region`` flag already
    accepts -- the same two spellings ``klt inspect --window`` reads.
    """
    if value is None:
        return None
    if value.lstrip().startswith("["):
        return load_region(value, CutError, "--remove-box")
    return load_region("[" + value + "]", CutError, "--remove-box")


def _print_text(report: dict) -> None:
    print(f"file: {report['file']}")
    print(f"output: {report['output']}")
    if report["top"] is not None:
        print(f"top: {report['top']}")
    print(f"cell: {report['cell']}")
    if report["box_um"] is not None:
        left, bottom, right, top = report["box_um"]
        print(f"box_um: ({left},{bottom})-({right},{top})")
    print(f"dbu_um: {report['dbu_um']}")
    print(f"cell_count: {report['cell_count']}")
    print(f"removed_total: {report['removed_total']}")
    rows: list[tuple[str, str]] = [
        (f"{rule['layer'][0]}/{rule['layer'][1]}", str(rule["removed"]))
        for rule in report["rules"]
    ]
    render_table(("layer", "removed"), rows, left_aligned={0})
