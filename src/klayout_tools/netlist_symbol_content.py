"""Check xschem's loaded top-sheet symbols and its missing-schematic reports."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path

from ._spice_text import (
    circuit_lines,
    fold_spice_continuations,
    strip_spice_inline_comment,
)
from ._spice_tokens import split_card_assignments, split_spice_tokens
from ._tcl import tcl_literal
from .netlist_export import NetlistError
from .netlist_sources import SYMBOL_SOURCES_REPORT

EMPTY_SYMBOL_CODE = "empty_symbol"
MISSING_SCHEMATIC_CODE = "missing_schematic"

# Keep diagnostic files outside the directory listing that selects the netlist.
_REPORT = Path(".klt") / "empty-symbol"
_MISSING_SCHEMATIC = re.compile(
    r"load_schematic\(\): unable to open file: (.+?), ffname="
)


def symbol_probe(work_dir: str) -> str:
    """Tcl startup command. Only fixed code and klt's private paths enter Tcl."""
    script = Path(__file__).with_suffix(".tcl")
    report = Path(work_dir) / _REPORT
    sources = Path(work_dir) / SYMBOL_SOURCES_REPORT
    return (
        f"source {tcl_literal(str(script))}; trace add variable ::netlist_dir read "
        f"[list klt_check_loaded_symbols {tcl_literal(str(report))}]; "
        "trace add variable ::lvs_netlist read "
        f"[list klt_symbol_sources::before_spice {tcl_literal(str(sources))}]"
    )


def check_symbol_content(work_dir: str) -> None:
    try:
        name, ref = (
            (Path(work_dir) / _REPORT).read_text(encoding="utf-8").split("\0", 1)
        )
    except FileNotFoundError:
        return
    raise NetlistError(
        f"Instance {name[:120] or '?'} refers to {ref[:200]}, which xschem loaded "
        "without symbol properties, pins or visible geometry. Restore the symbol "
        "or its generator. Nothing was written.",
        code=EMPTY_SYMBOL_CODE,
        details={"instance": name, "symbol": ref},
    )


def _record_missing_blocks(
    text: str, missing: set[str], definitions: dict[str, str], calls: set[str]
) -> None:
    """Bind a failed sch_path to its exported .subckt name, including redirects."""
    path = ""
    block = ""
    for line in circuit_lines(fold_spice_continuations(text.splitlines())):
        if line.startswith("** sch_path: "):
            path = os.path.normpath(line.removeprefix("** sch_path: "))
            continue
        if line.startswith("*"):
            continue
        tokens = split_spice_tokens(strip_spice_inline_comment(line))
        if not tokens:
            continue
        keyword = tokens[0].lower()
        if keyword == ".subckt" and len(tokens) > 1 and path in missing:
            block = tokens[1].lower()
            continue
        if keyword == ".ends" and block:
            definitions[block] = path
        if keyword.startswith("x") and len(tokens) > 1:
            _, model = split_card_assignments(tokens[1:])
            calls.add((model or tokens[-1]).lower())
        block = path = ""


def check_no_missing_schematic(
    stdout: str, stderr: str, work_dir: str, names: Sequence[str]
) -> None:
    """An open failure matters when the exported hierarchy calls its empty block."""
    missing = {
        os.path.normpath(path)
        for stream in (stderr, stdout)
        for path in _MISSING_SCHEMATIC.findall(stream)
    }
    if not missing:
        return
    definitions: dict[str, str] = {}
    calls: set[str] = set()
    # Read the original sch_path comments even when --relative-paths or
    # --canonical-wrap has already transformed the top deck for its destination.
    for name in names:
        try:
            text = (Path(work_dir) / name).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise NetlistError(
                f"Could not check {name} for missing schematics: {exc}"
            ) from exc
        _record_missing_blocks(text, missing, definitions, calls)
    for block, path in definitions.items():
        if block in calls:
            raise NetlistError(
                f"xschem could not open {path}. The netlist calls {block}, whose "
                ".subckt body is empty. Restore the schematic or declare the symbol "
                "a black box (type=primitive or spice_sym_def). Nothing was written.",
                code=MISSING_SCHEMATIC_CODE,
                details={"schematic": path},
            )
