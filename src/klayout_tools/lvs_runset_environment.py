"""The ``environment`` block of a ``klayout-runset`` report (issue #9551).

Split out of :mod:`klayout_tools.lvs_runset` to keep that module within the
file-size ratchet, as :mod:`klayout_tools.lvs_runset_census` and
:mod:`klayout_tools.lvs_runset_power` were. ``lvs_runset`` imports this
module, so :data:`~klayout_tools.lvs_runset.RUNSET_ENGINE` is imported lazily.

Beside the engine's identity and the two input digests, the block pins the
reference's ``.include`` closure through the recorder the ``klayout`` engine
uses (:func:`klayout_tools.lvs_include_closure.reference_closure`). The
runset reads a *prepared copy* of the reference -- converted, renamed, source
cards removed -- but both the digest and the closure are taken from the file
on disk the request named, and the closure's paths are anchored on the
layout's checkout like the report's ``layout`` field.

``extracted_netlist`` is the path ``options.keep_extracted`` wrote the
layout-side netlist to (issue #11103, :mod:`klayout_tools.lvs_runset_netlist`),
or ``None`` when the option was off.
"""

from __future__ import annotations

import os
from typing import Any

from ._provenance import sha256_file
from .env_provenance_repo import checkout_root_for
from .lvs_include_closure import reference_closure


def runset_environment(
    binary: str,
    runset_block: dict[str, Any],
    layout: str,
    reference: str,
    reference_spec: dict[str, Any],
    extracted_netlist: str | None = None,
) -> dict[str, Any]:
    """``environment`` of a ``klayout-runset`` report: the engine and the
    binary that ran it, the layout and reference digests, the reference's
    include closure (or why it was not recorded), and ``extracted_netlist``
    -- ``None`` unless ``options.keep_extracted`` retained the layout-side
    netlist the runset left in its ``.lvsdb`` (issue #11103)."""
    from .lvs_runset import RUNSET_ENGINE

    return {
        "engine": RUNSET_ENGINE,
        "engine_version": runset_block["klayout_application_version"],
        # Issue #5795: basename in both modes; version in engine_version.
        "klayout_binary": os.path.basename(binary),
        "netgen_binary": None,
        "layout_sha256": sha256_file(layout),
        "reference_sha256": sha256_file(reference),
        # Issue #9551: the reference's `.include` closure (or why not).
        **reference_closure(
            reference,
            reference_spec.get("form", "plain-element"),
            checkout_root_for(layout),
        ),
        "extracted_netlist": extracted_netlist,
    }
