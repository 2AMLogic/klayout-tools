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


def _subcircuit_calls(text: str) -> set[str]:
    """Read X models before their parameter tails, including continued calls."""
    lines = (
        strip_spice_inline_comment(line.partition("//")[0])
        for line in text.splitlines()
        if not line.lstrip().startswith(("*", "#"))
    )
    cards = fold_spice_continuations([line for line in lines if line.strip()])
    called = set()
    for card in circuit_lines(cards):
        if card[0].lower() != "x":
            continue
        tokens = split_spice_tokens(card)
        if len(tokens) > 1:
            _, model = split_card_assignments(tokens[1:])
            called.add((model or tokens[-1]).lower())
    return called


def _record_missing_blocks(
    text: str, missing: set[str], definitions: dict[str, str]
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
        block = path = ""


def check_no_missing_schematic(
    stdout: str,
    stderr: str,
    work_dir: str,
    names: Sequence[str],
    *,
    raw_top: bytes = b"",
    black_box: Sequence[str] = (),
) -> None:
    """An open failure matters when the exported hierarchy calls its empty block."""
    missing = {
        os.path.normpath(path)
        for stream in (stderr, stdout)
        for path in _MISSING_SCHEMATIC.findall(stream)
    }
    if not missing and not black_box:
        return
    top_text = raw_top.decode("utf-8", errors="replace")
    calls = _subcircuit_calls(top_text)
    for name in black_box:
        if name.lower() not in calls:
            raise NetlistError(
                f"--black-box {name!r} matches no subcircuit call in the exported deck"
            )
    if not missing:
        return
    definitions: dict[str, str] = {}
    for name in names:
        try:
            text = (Path(work_dir) / name).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise NetlistError(
                f"Could not check {name} for missing schematics: {exc}"
            ) from exc
        calls.update(_subcircuit_calls(text))
        _record_missing_blocks(text, missing, definitions)
    # A single-file export leaves out split siblings. Declarations may therefore
    # refer to a call in the top whose empty definition was in an omitted file.
    for name in black_box:
        definitions.pop(name.lower(), None)
    # The retained top still carries xschem's original schematic paths.
    _record_missing_blocks(top_text, missing, definitions)
    for block, path in definitions.items():
        if block in calls:
            raise NetlistError(
                f"xschem could not open {path}. The netlist calls {block}, whose "
                ".subckt body is empty. Restore the schematic, set type=primitive "
                "or spice_sym_def on the symbol (not the instance), or pass "
                f"--black-box {block} and supply its definition separately. "
                "Nothing was written.",
                code=MISSING_SCHEMATIC_CODE,
                details={"schematic": path},
            )
