"""``request.ignore_gold_x`` of ``klt equiv``'s combinational engine (#11742):
an ``x`` on a gold output bit is a don't-care.

The relaxed policy is Yosys's ``miter -equiv -ignore_gold_x``, which masks,
per input assignment, only the gold output bits that are ``x`` there. Its
``sat`` run also needs ``-enable_undef -set-def-inputs``: without undef
modelling a gate-only ``x`` is solved as ``0`` and passes against a gold
``0``.

This module holds the policy itself: the request field, the proof's script
lines, the bit rule a counterexample is judged by, and the cheap-mode
``--check`` entry. The scan naming which gold outputs can be ``x`` is
``equiv_gold_x_scan``. Leaf module: ``equiv_yosys`` imports it.
"""

from __future__ import annotations

from typing import Any

from ._yosys_script import yosys_path_token
from .equiv_errors import EquivError
from .equiv_policy import UNDEF_SAT_FLAGS

#: The request field, and the report field that echoes it (only when on).
IGNORE_GOLD_X_FIELD = "ignore_gold_x"
#: The report field naming the gold outputs that can be ``x``.
GOLD_X_OUTPUTS_FIELD = "gold_x_outputs"

_SUPPORTED_ENGINE = "yosys"

# `$auto$miter*` names the cells `miter` itself created.
_COMPARISON_ONLY_OPT = "opt_expr -keepdc -undriven miter/c:$auto$miter* miter/w:*"


def resolve_ignore_gold_x(request_doc: dict[str, Any], engine: str) -> bool:
    """``request.ignore_gold_x`` (default ``False``), or :class:`EquivError`
    naming the field for a non-boolean value (``null`` included) and for
    ``true`` with an engine that cannot honour it."""
    value = request_doc.get(IGNORE_GOLD_X_FIELD, False)
    where = f"request.{IGNORE_GOLD_X_FIELD}"
    if not isinstance(value, bool):
        raise EquivError(f"{where} must be a boolean (true or false)")
    if value and engine != _SUPPORTED_ENGINE:
        raise EquivError(
            f"{where} is only supported by engine '{_SUPPORTED_ENGINE}', not '{engine}'"
        )
    return value


def miter_proof_lines(
    sat_timeout_s: int,
    miter_json_path: str | None,
    sat_flags: str = "",
    proof_lines: list[str] | None = None,
) -> list[str]:
    """The ``.ys`` lines that build the miter from ``gold``/``gate`` and prove
    it. ``miter_json_path`` selects the relaxed policy and is where the miter
    is also written for the scan; ``None`` is the strict proof.
    ``sat_flags`` adds ``sat`` options (``request.three_valued``), and
    ``proof_lines`` replaces the ``sat`` proof (``request.assume``).

    Either of the first two models unknowns, so ``miter -flatten`` is not
    used: its ``opt_expr`` rewrites the designs' logic and folds unknowns
    away. The ``opt_expr`` run instead is limited to the miter's own
    comparison cells (two constant ports still compare as written, ``z``
    included) and to tying undriven nets to ``x``."""
    relaxed = miter_json_path is not None
    ignore_x = "-ignore_gold_x " if relaxed else ""
    keep_x = relaxed or bool(sat_flags)
    flatten = "" if keep_x else "-flatten "
    lines = [
        f"miter -equiv {ignore_x}-make_assert -make_outputs {flatten}gold gate miter",
        "flatten miter",
        *([_COMPARISON_ONLY_OPT] if keep_x else []),
        "hierarchy -top miter",
    ]
    if miter_json_path is not None:
        lines.append(f"write_json {yosys_path_token(miter_json_path)}")
        sat_flags = UNDEF_SAT_FLAGS
    return lines + (
        proof_lines
        or [f"sat {sat_flags}-prove-asserts -show-ports -timeout {sat_timeout_s} miter"]
    )


def bits_differ(gold: str, gate: str, *masks: str) -> bool:
    """Whether ``gold`` and ``gate`` differ on a bit that neither ``gold``
    nor any of ``masks`` (other readings of the gold value) reports ``x``.
    Strings of unequal width cannot be aligned bit by bit and are compared
    whole."""
    if any(len(other) != len(gold) for other in (gate, *masks)):
        return gold != gate
    return any(
        left != right and "x" not in (left, *others)
        for left, right, *others in zip(gold, gate, *masks, strict=True)
    )


def ignore_gold_x_checks(
    committed: dict[str, Any], request_doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """The cheap-mode ``--check`` entry for the comparison policy, a request
    value no content hash covers. A report without the echo is a strict one,
    so strict against strict adds no entry and checks as it did before the
    field existed."""
    requested = resolve_ignore_gold_x(
        request_doc, request_doc.get("engine", _SUPPORTED_ENGINE)
    )
    recorded = committed.get(IGNORE_GOLD_X_FIELD, False)
    if recorded is False and not requested:
        return []
    return [
        {
            "field": IGNORE_GOLD_X_FIELD,
            "expected": recorded,
            "actual": requested,
            "match": recorded is requested,
        }
    ]
