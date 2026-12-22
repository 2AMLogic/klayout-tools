"""The PEX artifact root: owning it, and what an extraction-only run writes
into it.

``klt pex`` keeps every file it generates under one root -- ``--outdir`` when
given, else ``.klt/pex/`` beside the layout
(:func:`klayout_tools.pex_multi_top._pex_work_dir`). Two policies hang off
that root and live here together:

- :func:`_own_pex_root` holds the root for the run's whole lifetime (issue
  #2770), moved here verbatim from :mod:`klayout_tools.pex` when that file
  stood at its file-size ratchet.
- :func:`_netlist_output` selects where an ``--extract-only`` run
  writes its netlist when ``-o`` is omitted (issue #10369): a PEX-specific
  ``<layout stem>_pex.spice`` under the root, never ``<layout>.spice``.

:mod:`klayout_tools.pex` resolves the extraction-only destination before it
calls :func:`~klayout_tools.pex_multi_top.extract_every_top`, so the
curated-deck, runset-engine and merged routes share the one policy and the
shared ``klt extract`` target resolver is left alone. This module imports
nothing from :mod:`klayout_tools.pex`.
"""

from __future__ import annotations

import contextlib
import os

from . import output_lock
from .pex_multi_top import _pex_work_dir


def _own_pex_root(
    ownership: contextlib.ExitStack, artifacts_dir: str | None, layout_path: str
) -> None:
    """Own the PEX artifact root (``artifacts_dir`` or ``.klt/pex/``) (#2770)."""
    ownership.enter_context(
        output_lock.hold_output_dir(
            artifacts_dir
            if artifacts_dir
            else os.path.join(
                os.path.dirname(os.path.abspath(layout_path)), ".klt", "pex"
            )
        )
    )


EXTRACT_ONLY_NETLIST_SUFFIX = "_pex.spice"


def _netlist_output(
    output: str | None,
    artifacts_dir: str | None,
    layout_path: str,
    *,
    extract_only: bool,
) -> str | None:
    """Keep extraction-only output separate from the conventional signoff netlist."""
    if output is not None or not extract_only:
        return output
    stem = os.path.splitext(os.path.basename(layout_path))[0]
    return os.path.join(
        _pex_work_dir(artifacts_dir, layout_path),
        f"{stem}{EXTRACT_ONLY_NETLIST_SUFFIX}",
    )
