"""Find plain paths and gf180mcu-shaped ifnone pairs in the simulation sources.

A model edit applies to every instance of the type. Its replacement therefore
has zero placeholder delay, the delay Icarus gives the discarded edge paths
at instances without SDF. The caller commits edits only after checking the
SDF entries of the other instances, too.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from .functional_verification_sdf import (
    _VERILOG_DIRECTIVE_RE,
    _VERILOG_SPECIFY_BLOCK_RE,
    _parse_specify_path,
)
from .functional_verification_sdf_cond_model import (
    mask_escaped_names,
    module_ports,
    strip_comments,
)
from .sdf_syntax import NUMBER

Arc = tuple[str, str, str]
Edit = tuple[int, int, str | None]

_NAME = r"[A-Za-z_][\w$]*"
_HEADER = re.compile(rf"(?<![\w$\\])module\s+({_NAME})")
_MODULE = re.compile(_HEADER.pattern + r".*?(?<![\w$\\])endmodule(?![\w$])", re.S)
_TERMINALS = rf"{_NAME}(?:\s*,\s*{_NAME})*"
_PLAIN = re.compile(
    rf"\(\s*{_TERMINALS}\s*[+-]?(?:=>|\*>)\s*{_TERMINALS}\s*\)\s*=\s*\S+"
)
_PAIR_MEMBER = re.compile(
    rf"ifnone\s*\(\s*(posedge|negedge)\s+({_NAME})\s*=>\s*"
    rf"\(\s*({_NAME})\s*:\s*\2\s*\)\s*\)\s*=\s*"
    rf"(?:{NUMBER}|\(\s*{NUMBER}(?:\s*,\s*{NUMBER})?\s*\))\s*"
)


@dataclass
class ModelArc:
    plain: bool
    boundable: bool
    inputs: set[str]
    source_index: int
    edits: tuple[Edit, ...] = ()


@dataclass
class _Path:
    text: str
    start: int
    end: int


def _paths(chunk: str, offset: int) -> dict[tuple[str, str], list[_Path]]:
    """All paths touching each port pair, including paths we cannot rewrite."""
    blocks = list(_VERILOG_SPECIFY_BLOCK_RE.finditer(chunk))
    if len(blocks) != 1 or "`" in blocks[0][1]:
        return {}
    block = blocks[0]
    paths = defaultdict(list)
    for statement in re.finditer(r"([^;]+);", block[1]):
        raw = statement[1]
        path = _parse_specify_path(raw)
        if isinstance(path, str):
            return {}
        if path is None:
            continue
        start = (
            offset + block.start(1) + statement.start() + len(raw) - len(raw.lstrip())
        )
        end = offset + block.start(1) + statement.end()
        for src in path[2]:
            for dst in path[3]:
                paths[src, dst].append(_Path(raw.strip(), start, end))
    return paths


def _pair_edits(paths: list[_Path], src: str, dst: str) -> tuple[Edit, ...]:
    if len(paths) != 2:
        return ()
    matches = [_PAIR_MEMBER.fullmatch(path.text) for path in paths]
    if {match[1] for match in matches if match} != {"posedge", "negedge"}:
        return ()
    first, second = paths
    return (
        (first.start, first.end, f"({src} => {dst}) = 0;"),
        (second.start, second.end, None),
    )


def _model_arcs(
    chunk: str, offset: int, cell: str, index: int, can_copy: bool
) -> dict[Arc, ModelArc]:
    # gf180mcu's USE_POWER_PINS alternatives can share one module body.
    # The last header declares the logic pins. Preserve both original headers.
    headers = list(_HEADER.finditer(chunk))
    if any(header[1] != cell for header in headers):
        return {}
    body = _VERILOG_DIRECTIVE_RE.sub(" ", chunk[headers[-1].start() :])
    ports = module_ports(body) or []
    inputs = {p.name for p in ports if p.direction == "input"}
    outputs = {p.name for p in ports if p.direction == "output"}
    arcs = {}
    for (src, dst), paths in _paths(chunk, offset).items():
        plain = [bool(_PLAIN.match(path.text)) for path in paths]
        edits = (
            _pair_edits(paths, src, dst)
            if can_copy and src in inputs and dst in outputs
            else ()
        )
        if any(plain) or edits:
            arcs[cell, src, dst] = ModelArc(
                any(plain), all(plain) or bool(edits), inputs, index, edits
            )
    return arcs


def index_model_arcs(pairs: list[tuple[int, str, str]]) -> dict[Arc, ModelArc]:
    models: dict[Arc, ModelArc] = {}
    seen: set[str] = set()
    ambiguous: set[str] = set()
    for index, (_, _, raw) in enumerate(pairs):
        text = mask_escaped_names(strip_comments(raw))
        # Moving a file can change which header a relative include resolves
        # to. Keep those model files in their original include context.
        can_copy = re.search(r"`include\b", text) is None
        for module in _MODULE.finditer(text):
            cell = module[1]
            if cell in seen:
                ambiguous.add(cell)
            seen.add(cell)
            if "specify" in module[0]:
                models.update(
                    _model_arcs(module[0], module.start(), cell, index, can_copy)
                )
    return {arc: model for arc, model in models.items() if arc[0] not in ambiguous}
