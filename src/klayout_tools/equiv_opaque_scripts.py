"""Yosys scripts that inspect and then expose a validated opaque cut."""

from __future__ import annotations

import os
from typing import Any

from ._yosys_script import yosys_path_token
from .equiv_errors import EquivError
from .equiv_flatten import flatten_command
from .equiv_opaque_buffers import TAG_BUFFERS_LINE
from .equiv_opaque_interface import PROBE_MODULE, Interface, probe_source
from .equiv_opaque_marker import declaration_marker_lines
from .equiv_yosys import OPAQUE_CUT_READY, _port_rename_lines, _top_rename_lines

STORED = "equiv_opaque_cut_stored"


def dump_paths(work_dir: str, name: str, label: str) -> tuple[str, str]:
    """One side's (JSON, RTLIL) paths for the run named ``name``."""
    stem = os.path.join(work_dir, f"{name}_{label}")
    return f"{stem}.json", f"{stem}.il"


def dump_lines(paths: tuple[str, str]) -> list[str]:
    json_path, rtlil_path = paths
    return [
        f"write_json {yosys_path_token(json_path)}",
        f"write_rtlil {yosys_path_token(rtlil_path)}",
    ]


def inspect_lines(
    side: dict[str, Any],
    label: str,
    port_map: dict[str, str],
    original_json: str,
    paths: tuple[str, str],
    hierarchy_json: str,
    marker: str,
) -> list[str]:
    """Preserve the direction of assignments while flattening the design."""
    return [
        f"hierarchy -check -top {side['top']}",
        *_top_rename_lines(side),
        *declaration_marker_lines(marker),
        "insbuf",
        "proc -noopt -norom",  # Keep each 'case' recognisable as one.
        # Flatten can erase a declared stub with blackbox=0.
        f"write_json {yosys_path_token(hierarchy_json)}",
        TAG_BUFFERS_LINE,  # A flattened Liberty buffer looks like an assignment.
        flatten_command(side),
        "opt_expr -keepdc t:$meminit*",  # Resolve constant memory init enables.
        "memory_collect",
        "insbuf",  # Include assignments from lowering and flattening.
        *([f"write_json {yosys_path_token(original_json)}"] if port_map else []),
        *_port_rename_lines(label, side["top"], port_map),
        *dump_lines(paths),
        "design -reset",
    ]


def expose_lines(
    work_dir: str, label: str, top: str, rtlil_path: str, names: list[str]
) -> list[str]:
    """Expose the selected cells in the exact snapshot the planner inspected."""
    stored_il = dump_paths(work_dir, STORED, label)[1]
    return [
        f"read_rtlil {yosys_path_token(rtlil_path)}",
        f"select -module {top}",
        *[f"select -assert-count 1 c:{name}" for name in names],
        "expose -evert " + " ".join(f"c:{name}" for name in names),
        "select -clear",
        # Directional buffers have served their purpose in pin validation.
        # Restore assignments before opt_clean can drop a buffer driven by Z.
        "techmap -map +/simcells.v t:$_BUF_",
        "memory_map",
        "opt_clean",
        f"write_rtlil {yosys_path_token(stored_il)}",
        "opt -noff",
        *dump_lines(dump_paths(work_dir, OPAQUE_CUT_READY, label)),
        "design -reset",
    ]


def probe_lines(
    reads: dict[str, list[str]],
    selected: dict[str, list[Interface]],
    work_dir: str,
    name: str,
) -> list[str]:
    """Derive each macro using the captured reads and its own overrides."""
    lines: list[str] = []
    for label, interfaces in selected.items():
        source = os.path.join(work_dir, f"{name}_{label}_cell.il")
        write_script(source, probe_source(*(iface.probe for iface in interfaces)))
        lines.extend(
            [
                *reads[label],
                f"read_rtlil {yosys_path_token(source)}",
                f"hierarchy -top {PROBE_MODULE}",
                *dump_lines(dump_paths(work_dir, name, label)),
                "design -reset",
            ]
        )
    return lines


def write_script(path: str, text: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise EquivError(f"could not write equiv script '{path}': {exc}") from exc
