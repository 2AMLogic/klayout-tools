"""The composed stream's output path, checked before anything is written
(issues #10753, #10962).

``klt gen-compose`` builds one new top cell that instantiates every block's
own cell, each read from ``blocks[].gds_path``, and writes it to
``options.output``. The shared writer follows that name to the file it
denotes -- a symbolic link to its target, a ``file:`` name to the path after
the scheme -- and replaces that file. An output spelled as one of the block
streams therefore replaced that block with the composition and exited ``0``.
The output is now compared with every block's stream as a file and refused
first, as ``klt cut`` and ``klt fill`` refuse an output that is their input
(#10764).

A name that selects KLayout's Magic writer is refused before that, as those
two verbs refuse it (#10748): a Magic layout is one file per cell, which
KLayout writes beside the output path under each cell's own name rather than
into the output, so the write reaches files the output never named, and one
that fails leaves the output emptied.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from ._c_stdout import magic_output_problem, require_distinct_output
from .gen_compose_base import GenComposeError


def check_output_path(output_path: str, blocks: Mapping[str, dict[str, Any]]) -> None:
    """Refuse an ``output_path`` whose name selects KLayout's Magic writer,
    whose directory is missing or that names the stream of a ``blocks[block_id]``;
    raises :class:`GenComposeError` before anything is written.

    ``output_path`` is relative to the working directory, as it is written.
    Each block's ``gds_path`` is the parsed one, exactly as the block reader
    takes it: ``cell.gds_path`` resolved against the request's directory, a
    ``generator_report.gds_path`` as spelled.
    """
    if problem := magic_output_problem(output_path):
        raise GenComposeError(problem)
    output_dir = os.path.dirname(os.path.abspath(output_path))
    if output_dir and not os.path.isdir(output_dir):
        raise GenComposeError(f"output directory does not exist: {output_dir}")
    for block_id, block in blocks.items():
        require_distinct_output(
            block["gds_path"],
            output_path,
            GenComposeError,
            "request.options.output must differ from the gds_path of block "
            f"'{block_id}': klt gen-compose writes a new layout, it never edits "
            "a block's stream in place",
        )
