"""The PEX artifact root: owning it, and what an extraction-only run writes
into it.

``klt pex`` keeps every file it generates under one root -- ``--outdir`` when
given, else ``.klt/pex/`` beside the layout
(:func:`klayout_tools.pex_multi_top._pex_work_dir`). Two policies hang off
that root and live here together:

- :func:`_own_pex_root` holds the root for the run's whole lifetime (issue
  #2770), moved here verbatim from :mod:`klayout_tools.pex` when that file
  stood at its file-size ratchet.
- :func:`_extract_only_netlist_path` is where an ``--extract-only`` run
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


def _extract_only_netlist_path(artifacts_dir: str | None, layout_path: str) -> str:
    """Where an extraction-only run writes its netlist when ``-o`` is omitted
    (issue #10369): ``<root>/<layout stem>`` + :data:`EXTRACT_ONLY_NETLIST_SUFFIX`.

    ``klt extract``'s own default -- and so ``klt pex``'s whenever ``output``
    is ``None`` -- is ``<layout>`` with its extension replaced by ``.spice``,
    which is exactly where a committed ``klt extract -o <layout>.spice``
    signoff netlist conventionally sits. An extraction-only pass run as a
    prep step after signoff used to overwrite it, silently, and with fewer
    pins whenever ``--pins`` names a subset of the promoted ones. The
    ``_pex`` basename keeps the two apart even when ``--outdir`` is the
    layout's own directory, and resolving through :func:`_pex_work_dir`
    puts the file where every other generated artifact of the run lives,
    under the curated-deck and runset engines alike. An explicit ``-o`` is
    honoured unchanged, and the shared extract target resolver is not
    involved.
    """
    stem = os.path.splitext(os.path.basename(layout_path))[0]
    return os.path.join(
        _pex_work_dir(artifacts_dir, layout_path),
        f"{stem}{EXTRACT_ONLY_NETLIST_SUFFIX}",
    )
