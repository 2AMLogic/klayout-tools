"""Generate parallel-prefix adder RTL from an N x N binary **cell map**.

Pure library: :func:`run_arith_gen` returns plain Python data (a ``dict`` of
JSON-serialisable primitives) and writes files, but never prints --
serialisation and human-readable formatting live in the CLI command module
(``cli/arith_gen_cmd.py``), mirroring ``synthesize.py``/``equiv.py``.

**No dependency, no engine.** This module is pure Python string generation:
there is no Yosys/ABC/OpenROAD invocation anywhere in it. That is deliberate
-- the adder structures here are textbook, so the only thing worth measuring
is what *synthesis* does with them (see ``klt synthesize``'s ``arithmetic``
request field and ``docs/cli/synthesize.md``'s "Arithmetic architecture"
section), not the generator itself.

Background (issue #1722). Lai et al., *Scalable and Effective Arithmetic Tree
Generation for Adder and Multiplier Designs* (NeurIPS 2024,
`arXiv:2405.06758 <https://arxiv.org/abs/2405.06758>`_) represent an N-bit
prefix adder as an N x N binary matrix recording which prefix cells exist,
emit Verilog from that matrix, and score candidates by running them through a
real synthesis flow. Their *search* is RL/MCTS and their repo is unlicensed;
neither is reimplemented here. What is transferable -- and what this module
implements from scratch -- is the **representation** (the cell map) and the
**measured-in-loop selection** (``klt synthesize``'s side). At the bit widths
this repo's digital canaries use, the classical trees below need no search.

Representation
--------------

A prefix node ``(i, j)`` (``i >= j``) carries the group generate/propagate
pair over bits ``i`` down to ``j``::

    (G, P)_(i:j) = (g_i, p_i) o (g_{i-1}, p_{i-1}) o ... o (g_j, p_j)

under the associative prefix operator (the more-significant operand on the
left)::

    (g, p) o (g', p') = (g | (p & g'), p & p')

with ``g_i = a_i & b_i`` and ``p_i = a_i ^ b_i`` the bitwise
generate/propagate pair. The cell map is the N x N matrix ``M`` where
``M[i][j] == 1`` iff node ``(i, j)`` exists. The diagonal (``M[i][i]``, the
bitwise pairs) is always ``1``, the strict upper triangle is always ``0``,
and column ``0`` must be fully populated (``M[i][0] == 1`` for every ``i``)
-- those are the carries the adder actually needs.

A cell map is *structural*: it says which nodes exist, not how they are
wired. The wiring is recovered by the standard legalisation rule
(:func:`build_prefix_graph`): node ``(i, j)`` with ``i > j`` takes its upper
input from ``(i, k)``, where ``k`` is the **smallest** column ``> j`` that
exists in row ``i``, and its lower input from ``(k - 1, j)``. A map whose
``(k - 1, j)`` is missing is illegal and is rejected with a message naming
the offending node -- never silently "repaired".

Architectures
-------------

:data:`ARCHITECTURES` are emitted as cell maps by
:func:`cell_map_for_architecture`; all five are classical, and the
reconstruction rule above recovers exactly the textbook wiring for each:

``ripple``
    The serial prefix chain -- ``N - 1`` cells, ``N - 1`` levels. The
    smallest, slowest structure; the useful low-area end of the sweep.
``sklansky``
    Recursive doubling -- minimum depth (``ceil(log2 N)``), minimum cell
    count for that depth, but high fanout (up to ``N/2``).
``brent-kung``
    A reduce tree followed by an expand tree -- minimum cell count and
    fanout at the cost of roughly ``2 * log2 N`` depth.
``kogge-stone``
    Minimum depth with fanout capped at 2, paid for with the largest cell
    count (and the most wiring).
``han-carlson``
    Kogge-Stone over the odd bit positions, bracketed by one Brent-Kung-style
    stage at each end -- half Kogge-Stone's cells for one extra level.

Emitted artifacts
-----------------

:func:`run_arith_gen` writes four Verilog files plus a ready-to-run ``klt
equiv`` request next to each other:

``<module>.v``
    The structural prefix adder itself (``a``/``b``/``cin`` ->
    ``sum``/``cout``).
``<module>_ref.v``
    A behavioural reference with **identical ports** -- ``assign {cout, sum}
    = a + b + cin;`` -- so it can be the ``gold`` side of a ``klt equiv``
    proof against the structural module with no ``port_map``.
``<module>_tb.v``
    A self-checking testbench instantiating both, exhaustive for widths where
    that is cheap and pseudo-random otherwise.
``<module>_techmap.v``
    A Yosys ``techmap -map`` rule file defining ``\\$add`` in terms of the
    generated adder(s), guarded by ``_TECHMAP_FAIL_`` so only the widths
    actually generated are substituted. This is the file ``klt synthesize``'s
    ``arithmetic`` request field feeds into the synthesis script; it is
    emitted here too so the substitution is reproducible by hand.
``<module>_equiv_request.json``
    A ``klt equiv`` request pairing ``<module>_ref.v`` (gold) against
    ``<module>.v`` (gate), so acceptance is a single follow-up command.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ._paths import _load_request_json
from .arith_gen_graph import (
    ARCHITECTURES,
    MAX_WIDTH,
    ArithGenError,
    PrefixGraph,
    PrefixNode,
    _validate_width,
    build_prefix_graph,
    cell_map_for_architecture,
    nodes_to_cell_map,
    normalize_architecture,
    validate_cell_map,
)
from .arith_gen_verilog import (
    default_module_name,
    emit_adder_verilog,
    emit_reference_verilog,
    emit_techmap_verilog,
    emit_testbench_verilog,
    module_identifier,
)

__all__ = [
    "ARCHITECTURES",
    "MAX_WIDTH",
    "SCHEMA_VERSION",
    "ArithGenError",
    "PrefixGraph",
    "PrefixNode",
    "build_prefix_graph",
    "cell_map_for_architecture",
    "default_module_name",
    "emit_adder_verilog",
    "emit_reference_verilog",
    "emit_techmap_verilog",
    "emit_testbench_verilog",
    "generate_adder",
    "module_identifier",
    "nodes_to_cell_map",
    "normalize_architecture",
    "run_arith_gen",
    "validate_cell_map",
]

SCHEMA_VERSION = 1


def generate_adder(
    *,
    width: int,
    architecture: str | None = None,
    cell_map: Any = None,
    module_name: str | None = None,
) -> dict[str, Any]:
    """Build the graph + Verilog text for one adder, without writing files.

    Exactly one of ``architecture`` / ``cell_map`` selects the structure: a
    named architecture builds its own cell map, an explicit cell map is used
    as given (and ``width`` must match its dimension). Returns a dict with
    the resolved ``architecture`` (``"custom"`` for an explicit map),
    ``cell_map``, ``graph``, metrics, and the four Verilog texts.
    """
    if (architecture is None) == (cell_map is None):
        raise ArithGenError(
            "exactly one of architecture or cell_map must be given "
            "(a named architecture builds its own cell map)"
        )

    if cell_map is not None:
        resolved_map = validate_cell_map(cell_map)
        if width is not None and width != len(resolved_map):
            raise ArithGenError(
                f"width {width} does not match the {len(resolved_map)}x"
                f"{len(resolved_map)} cell map"
            )
        width = len(resolved_map)
        resolved_arch = "custom"
    else:
        width = _validate_width(width)
        resolved_arch = normalize_architecture(str(architecture))
        resolved_map = cell_map_for_architecture(resolved_arch, width)

    graph = build_prefix_graph(resolved_map)

    if module_name is None:
        module_name = (
            f"klt_add_custom_{width}"
            if resolved_arch == "custom"
            else default_module_name(resolved_arch, width)
        )
    module_identifier(module_name)
    reference_name = f"{module_name}_ref"

    return {
        "architecture": resolved_arch,
        "width": width,
        "module_name": module_name,
        "reference_name": reference_name,
        "cell_map": resolved_map,
        "graph": graph,
        "metrics": graph.metrics(),
        "verilog": emit_adder_verilog(graph, module_name, architecture=resolved_arch),
        "reference_verilog": emit_reference_verilog(reference_name, width),
        "testbench_verilog": emit_testbench_verilog(module_name, reference_name, width),
        "techmap_verilog": emit_techmap_verilog({width: module_name}),
    }


def run_arith_gen(
    *,
    width: int | None = None,
    architecture: str | None = None,
    cell_map_path: str | None = None,
    module_name: str | None = None,
    output_dir: str | None = None,
    include_cell_map: bool = False,
) -> dict[str, Any]:
    """Generate a prefix adder and write its artifacts to ``output_dir``.

    ``cell_map_path`` names a JSON file holding either a bare N x N matrix or
    an object with a ``cell_map`` key (the shape this command's own
    ``--format json`` payload emits with ``--include-cell-map``, so a payload
    can be round-tripped straight back in).

    Returns the documented ``klt arith-gen`` payload (see
    ``docs/cli/arith-gen.md``). Raises :class:`ArithGenError` for a bad
    width/architecture/cell map or an unwritable output directory.
    """
    cell_map: Any = None
    if cell_map_path is not None:
        if architecture is not None:
            raise ArithGenError(
                "--arch and --cell-map are mutually exclusive -- a cell map "
                "already fixes the structure"
            )
        cell_map = _load_cell_map(cell_map_path)

    if cell_map is None and architecture is None:
        raise ArithGenError("one of --arch or --cell-map is required")
    if cell_map is None and width is None:
        raise ArithGenError("--width is required with --arch")

    built = generate_adder(
        width=width if width is not None else len(cell_map),
        architecture=architecture,
        cell_map=cell_map,
        module_name=module_name,
    )

    resolved_dir = os.path.abspath(output_dir or os.getcwd())
    try:
        os.makedirs(resolved_dir, exist_ok=True)
    except OSError as exc:
        raise ArithGenError(
            f"could not create output directory '{resolved_dir}': {exc}"
        ) from exc

    module = built["module_name"]
    paths = {
        "verilog_path": os.path.join(resolved_dir, f"{module}.v"),
        "reference_path": os.path.join(resolved_dir, f"{module}_ref.v"),
        "testbench_path": os.path.join(resolved_dir, f"{module}_tb.v"),
        "techmap_path": os.path.join(resolved_dir, f"{module}_techmap.v"),
    }
    _write_text(paths["verilog_path"], built["verilog"])
    _write_text(paths["reference_path"], built["reference_verilog"])
    _write_text(paths["testbench_path"], built["testbench_verilog"])
    _write_text(paths["techmap_path"], built["techmap_verilog"])

    equiv_request_path = os.path.join(resolved_dir, f"{module}_equiv_request.json")
    equiv_request = {
        "schema": "klt.equiv.request/1",
        "engine": "yosys",
        "gold": {"sources": [paths["reference_path"]], "top": built["reference_name"]},
        "gate": {"sources": [paths["verilog_path"]], "top": module},
    }
    _write_text(equiv_request_path, json.dumps(equiv_request, indent=2) + "\n")

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "architecture": built["architecture"],
        "width": built["width"],
        "module_name": module,
        "reference_module_name": built["reference_name"],
        "prefix_cells": built["metrics"]["prefix_cells"],
        "logic_levels": built["metrics"]["logic_levels"],
        "max_fanout": built["metrics"]["max_fanout"],
        "output_dir": resolved_dir,
        "equiv_request_path": equiv_request_path,
        "cell_map": built["cell_map"] if include_cell_map else None,
    }
    payload.update(paths)
    return payload


def _load_cell_map(path: str) -> list[list[int]]:
    document = _load_request_json(path, ArithGenError)

    if isinstance(document, dict):
        document = document.get("cell_map")
        if document is None:
            raise ArithGenError(
                f"cell map file '{path}' is a JSON object with no 'cell_map' key"
            )
    return validate_cell_map(document)


def _write_text(path: str, text: str) -> None:
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise ArithGenError(f"could not write '{path}': {exc}") from exc
