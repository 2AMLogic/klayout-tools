"""The outcome record of the ``"yosys-sequential"`` engine's
register-transition correspondence proof (issue #8185).

:class:`TransitionOutcome` is what the check hands back on every path:
the report's ``transition_check`` object (:func:`_block`, carrying
``elapsed_s`` as well, #8204), the one ``diagnostics`` entry the check
contributes, and the artifact paths it wrote. :func:`_details` fills the
block once a map is established: each side's flip-flop count and the pairs
they form, and per pair the stable names identifying it and the flip-flops
of each side -- more than one where a duplicate proof joined them (issue
#11227). :func:`_outcome` and :func:`_fallback` build a proven outcome and
every other kind.

Split out of ``equiv_transition`` so that module stays under the 500-line
governed-source limit; ``equiv_transition`` re-exports
:class:`TransitionOutcome` for its callers.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .equiv_transition_latch import input_kind
from .equiv_transition_miter import Comparison, StateBit
from .equiv_yosys import _classify_sat_result, _parse_signal_table


@dataclass(frozen=True)
class TransitionOutcome:
    """What the transition stage established. ``status`` is ``proven``,
    ``not_proven``, ``unsupported`` or ``inconclusive``; ``block`` is the
    report's ``transition_check`` object, carrying ``elapsed_s`` as well
    (#8204); ``diagnostic`` is the one ``diagnostics`` entry the stage
    contributes; a path is ``None`` for whatever the stage never wrote."""

    status: str
    elapsed_s: float
    block: dict[str, Any]
    diagnostic: dict[str, str]
    miter_path: str | None = None
    script_path: str | None = None
    log_path: str | None = None
    #: ``(path, autoidx)`` of the analyzed design with a re-encoded pair's
    #: proven correspondence spelled as names, for the reset base case.
    named_design: tuple[str, int] | None = None

    def terminal_diagnostic(self) -> dict[str, str]:
        """Explain a fallback when the stage-1 timeout rules out stage 2; a
        proven outcome has nothing to explain and keeps its own diagnostic."""
        if self.status == "proven":
            return dict(self.diagnostic)
        summary = _fallback_summary(self.status, self.block["reason"])
        return {
            **self.diagnostic,
            "message": f"{summary}. Stage 2 was skipped after the stage 1 timeout.",
        }


def _diagnostic(severity: str, code: str, message: str) -> dict[str, str]:
    return {"severity": severity, "code": code, "message": message}


def _named(keys: Iterable[tuple[str, int]]) -> list[str]:
    return [f"{name}[{index}]" for name, index in sorted(keys)]


def _details(
    pairs: list[tuple[StateBit, StateBit, str]], compared: dict[str, int] | None
) -> dict[str, Any]:
    """The ``transition_check`` fields that describe an established map:
    each side's flip-flop count and the pairs they form, flip-flop types,
    compared bit counts, and per pair the stable names identifying it and
    the flip-flops of each side -- more than one where a duplicate proof
    joined them (issue #11227). A gate flip-flop ``request.register_map``
    paired is listed under its own name (issue #12115)."""

    types = Counter(left.type for left, _, _ in pairs)
    details: dict[str, Any] = {
        "registers": {
            "gold": sum(len(left.members) for left, _, _ in pairs),
            "gate": sum(len(right.members) for _, right, _ in pairs),
            "mapped": len(pairs),
        },
        "register_types": dict(sorted(types.items())),
        "compared": compared,
        "mapping": [
            {
                # Gold's own names for a pair no name identified.
                "names": _named(left.keys & right.keys or left.keys),
                "type": left.type,
                "gold": [_named(member.keys) for member in left.members],
                "gate": [
                    [member.stated_as] if member.stated_as else _named(member.keys)
                    for member in right.members
                ],
            }
            for left, right, _ in pairs
        ],
    }
    inactive = [
        {"side": side, "register": member.label, "control": member.inactive_control}
        for left, right, _ in pairs
        for side, state in (("gold", left), ("gate", right))
        for member in state.members
        if member.inactive_control
    ]
    if inactive:
        details["inactive_controls"] = inactive
    return details


def _complemented(pairs: list[tuple[StateBit, StateBit, str]]) -> list[str]:
    """The labels of the pairs compared as one bit stored inverted: the only
    pairs a map holds whose two flip-flop types differ (issue #12065)."""

    return [label for left, right, label in pairs if left.type != right.type]


def proven_message(
    pairs: list[tuple[StateBit, StateBit, str]],
    details: dict[str, Any],
    *,
    normalised: bool,
    stated: bool,
) -> str:
    """The ``equiv_transition_proven`` text: how the registers were paired --
    by name, as ``request.register_map`` states (issue #12115), through a
    duplicate proof (issue #11227), by simulation or as inverted storage
    (issue #12065) -- and what was compared."""

    joined = sum(
        len(left.members) > 1 or len(right.members) > 1 for left, right, _ in pairs
    )
    simulated = sum(not left.keys & right.keys for left, right, _ in pairs)
    names = "stable RTL names" + (" with '/' read as '.'" if normalised else "")
    names += " and request.register_map" if stated else ""
    how = f"mapped one-to-one by {names}"
    if simulated:
        named = len(pairs) - simulated
        how = f"mapped one-to-one, {named} by {names} and {simulated} by simulation"
    if joined:
        how = (
            f"mapped by {names}, {joined} of them joining flip-flops "
            f"proven duplicates ({details['registers']['gold']} gold and "
            f"{details['registers']['gate']} gate flip-flops)"
        )
        how += f", {simulated} by simulation" if simulated else ""
    if inverted := len(_complemented(pairs)):
        how += f", {inverted} stored complemented"
    compared = details["compared"]
    return (
        f"register-transition correspondence proof succeeded: {len(pairs)} "
        f"register pair(s) {how}; all {compared['output_bits']} primary output "
        f"bit(s) and {compared['register_input_bits']} {input_kind(pairs)} input "
        "bit(s) proven equal for every state and input"
    )


def proven_block(
    pairs: list[tuple[StateBit, StateBit, str]], details: dict[str, Any]
) -> dict[str, Any]:
    """The ``transition_check`` object of a proof, which alone establishes
    that the complemented pairs are one bit each."""

    block = _block("proven", details, None, [])
    block["complemented_registers"] = _complemented(pairs)
    return block


def _block(
    status: str,
    details: dict[str, Any],
    reason: str | None,
    violations: list[str] | None,
) -> dict[str, Any]:
    block: dict[str, Any] = {
        "status": status,
        "registers": None,
        "register_types": None,
        "compared": None,
        "mapping": None,
        "proven": None,
        "unproven": None,
        "violations": violations,
        "reason": reason,
        "hierarchy_separator_normalised": False,
        "complemented_registers": None,
    }
    block.update(details)
    return block


def _outcome(
    status: str,
    elapsed_s: float,
    block: dict[str, Any],
    diagnostic: dict[str, str],
    paths: dict[str, str | None],
) -> TransitionOutcome:
    # The stage's own elapsed time rides on every block (#8204), so a report
    # can be split between its stages: the envelope's `elapsed_s` is the sum.
    elapsed_s = round(elapsed_s, 3)
    block["elapsed_s"] = elapsed_s
    return TransitionOutcome(
        status,
        elapsed_s,
        block,
        diagnostic,
        paths["miter_path"],
        paths["script_path"],
        paths["log_path"],
    )


def _fallback_summary(status: str, reason: str) -> str:
    return (
        f"register-transition check {status.replace('_', ' ')}: {reason} -- "
        "not a mismatch verdict by itself"
    )


def _fallback(
    status: str,
    reason: str,
    elapsed_s: float,
    paths: dict[str, str | None],
    details: dict[str, Any] | None = None,
    violations: list[str] | None = None,
) -> TransitionOutcome:
    severity, code = {
        "not_proven": ("info", "equiv_transition_not_proven"),
        "unsupported": ("info", "equiv_transition_unsupported"),
    }.get(status, ("warning", "equiv_transition_inconclusive"))
    summary = _fallback_summary(status, reason)
    message = f"{summary}; the bounded counterexample search (stage 2) decides"
    return _outcome(
        status,
        elapsed_s,
        _block(status, details or {}, reason, violations),
        _diagnostic(severity, code, message),
        paths,
    )


def classify(
    stdout: str, comparisons: list[Comparison]
) -> tuple[str, list[str] | None, str | None]:
    """Map the solver's verdict on ``comparisons`` to ``(status,
    violations, reason)``: ``equivalent``, ``not_proven`` -- a found model,
    naming the differing bits, never a mismatch -- or ``inconclusive``."""

    status, diagnostics = _classify_sat_result(stdout)
    if status == "equivalent":
        return status, None, None
    if status == "counterexample":
        signals = _parse_signal_table(stdout)
        failed = [c.label for c in comparisons if signals.get(c.wire) == "0"]
        return (
            "not_proven",
            failed,
            "found a state and input where compared bits differ: "
            + (", ".join(failed) or "the solver did not report which"),
        )
    return (
        "inconclusive",
        None,
        "; ".join(d["message"] for d in diagnostics)
        or "the solver reported no verdict",
    )
