"""What a ``klt equiv`` request says about the opaque cut: the two-state
opt-in (issue #12039), and how ``--check`` compares the request's cut with a
committed report's (issues #10869, #12039).

The cut shares each macro output as an unconstrained 0 or 1, but a real macro
may release it (``z``) or leave it unknown, so by default the planner refuses
logic that could tell those apart. ``request.opaque_cut_two_state_outputs``
states that no cut macro output is ever ``z`` or ``x``. The premise of those
refusals is then gone and the planner skips them; the proof itself is
unchanged. The report records the assumption beside ``assumes_same_macro``.
"""

from __future__ import annotations

from typing import Any

from ._report_verify import get_path
from .equiv_errors import EquivError
from .equiv_opaque_multi import request_key, selection_key
from .equiv_opaque_parameters import TWO_STATE_ECHO, TWO_STATE_FIELD


def resolve_two_state(request_doc: dict[str, Any]) -> bool:
    """``request.opaque_cut_two_state_outputs``: a boolean, ``False`` when
    omitted. ``True`` needs a cut to apply to, so it is refused without
    ``opaque_cut`` rather than ignored (a cut in turn requires the
    ``"yosys-sequential"`` engine)."""
    value = request_doc.get(TWO_STATE_FIELD, False)
    if not isinstance(value, bool):
        raise EquivError(f"request.{TWO_STATE_FIELD} must be a boolean")
    if value and "opaque_cut" not in request_doc:
        raise EquivError(
            f"request.{TWO_STATE_FIELD} requires request.opaque_cut: it states "
            "an assumption on the outputs of cut macros, and this request cuts none"
        )
    return value


def opaque_cut_checks(
    committed: dict[str, Any], request_doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """The cheap-mode ``checks[]`` entries for the cut: ``gold.opaque_cut``
    and ``gate.opaque_cut``, each the committed report's own ``gold``/``gate``
    echo of the selection against the value this request gives -- one instance
    name, or the names of a list in order (issues #10869, #11639) -- followed
    by the two-state assumption's (:func:`_two_state_checks`).

    The selection is a request value, not a file, so no content hash covers
    it -- the rule ``defines``/``parameters`` follow (issue #9668). A report
    or request that carries no cut contributes nothing on that side, so a
    request without ``opaque_cut`` keeps its payload unchanged; a value on
    only one side reports ``drifted`` naming ``<side>.opaque_cut``. An
    explicit ``null`` is a value, not an omission: a run would reject it.
    """
    selected = request_doc.get("opaque_cut")
    given = "opaque_cut" in request_doc
    actual = request_key(selected)
    checks = []
    for label in ("gold", "gate"):
        recorded = get_path(committed, (label, "opaque_cut"))
        if recorded is None and not given:
            continue
        expected = selection_key(recorded)
        checks.append(
            {
                "field": f"{label}.opaque_cut",
                "expected": expected,
                "actual": actual,
                "match": given == (recorded is not None) and expected == actual,
            }
        )
    return checks + _two_state_checks(committed, request_doc)


def _two_state_checks(
    committed: dict[str, Any], request_doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """``<side>.opaque_cut.assumes_two_state_outputs`` (issue #12039): what
    the committed verdict assumed against what this request states. Nothing is
    added when neither has the assumption, so such a payload is unchanged."""
    actual = request_doc.get(TWO_STATE_FIELD, False)
    checks = []
    for label in ("gold", "gate"):
        path = (label, "opaque_cut", TWO_STATE_ECHO)
        expected = get_path(committed, path) is True
        if not expected and actual is False:
            continue
        checks.append(
            {
                "field": ".".join(path),
                "expected": expected,
                "actual": actual,
                "match": actual is expected,
            }
        )
    return checks
