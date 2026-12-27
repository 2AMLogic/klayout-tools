"""A proof that stops at a declared opaque module (issue #9652).

A side may declare modules it has no logic for (``blackbox_verilog`` /
``blackbox_liberty`` -- a hard macro, see
:func:`klayout_tools.equiv_report._resolve_side`). Elaboration then succeeds,
but the SAT / ``equiv_make`` proof cannot reason through such an instance and
Yosys aborts with ``No SAT model available for cell <name> (<type>)``. That
is not a tool failure: the honest answer is ``"inconclusive"``, naming the
opaque cell, never an ``EquivError`` and never ``"equivalent"``.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from ._yosys_error_messages import yosys_error_message
from .equiv_errors import EquivError

#: Yosys's refusal to model a cell: ``<name>`` is the (miter-prefixed)
#: instance, ``<type>`` the module it instantiates.
_NO_SAT_MODEL_RE = re.compile(r"No SAT model available for cell (\S+) \((\S+)\)")

#: The side fields that declare an opaque module.
_BLACKBOX_KEYS = ("blackbox_verilog", "blackbox_liberty")


def opaque_cell_diagnostic(
    stdout: str, stderr: str, gold: dict[str, Any], gate: dict[str, Any]
) -> dict[str, str] | None:
    """The ``opaque_cell_unprovable`` diagnostic for a failed Yosys run that
    stopped at an instance of a declared opaque module, else ``None``.

    Only a request that declared blackboxes on a side is reclassified: for any
    other request a "no SAT model" abort stays the application error it always
    was, so no existing run changes.
    """
    if not any(side.get(key) for side in (gold, gate) for key in _BLACKBOX_KEYS):
        return None
    for stream in (stderr, stdout):
        match = _NO_SAT_MODEL_RE.search(stream)
        if match:
            cell, cell_type = match.groups()
            return {
                "severity": "error",
                "code": "opaque_cell_unprovable",
                "message": (
                    f"cell '{cell}' instantiates '{cell_type}', a declared "
                    "blackbox with no logic model (a hard macro): the proof "
                    "cannot reason through it, so equivalence is neither "
                    "proven nor refuted -- inconclusive, not 'equivalent'"
                ),
            }
    return None


def stage1_failure_report(
    report_ctx: Any,
    stage1: Any,
    *,
    elapsed_s: float,
    diagnostics: list[dict[str, str]],
    blacklist_path: str | None,
) -> dict[str, Any]:
    """What ``"yosys-sequential"`` returns when its stage 1 exits nonzero.

    A genuine elaboration/build error raises :class:`EquivError` (this engine
    has no sequential-cell guard -- it is *for* sequential designs), except a
    stop at a declared opaque instance, which is the ``"inconclusive"`` report
    from ``report_ctx`` (a ``_SequentialReportContext``) with the
    ``opaque_cell_unprovable`` diagnostic appended to ``diagnostics``.
    """
    opaque = opaque_cell_diagnostic(
        stage1.stdout, stage1.stderr, report_ctx.gold, report_ctx.gate
    )
    if opaque is None:
        raise EquivError(
            yosys_error_message(stage1.stdout, stage1.stderr, stage1.returncode)
        )
    return replace(report_ctx, stage1_completed=False).build(
        status="inconclusive",
        elapsed_s=elapsed_s,
        counterexample=None,
        diagnostics=diagnostics + [opaque],
        stage1_blacklist_path=blacklist_path,
    )
