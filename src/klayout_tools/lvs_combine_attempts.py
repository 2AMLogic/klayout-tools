"""Retry-budget disclosure for the ``options.combine_devices`` subsystem
(issues #1185, #1412, #8977).

Both ``device.combine_incomplete`` warnings ``klt lvs`` emits when a combine
retry budget is exhausted -- whole-netlist ``options.combine_devices``
(:func:`klayout_tools.lvs_combine._combine_devices_safely`) and per-circuit
``options.combine_devices_per_circuit``
(:func:`klayout_tools.lvs_combine._combine_circuit_devices_safely`) -- describe
the exhaustion with the same two clauses: how many attempts were made, and
which option raises that budget. Split out of ``lvs_combine.py`` (the same
decomposition as ``lvs_power.py``/``lvs_mismatch.py``).
"""

from __future__ import annotations


def _combine_attempts_disclosure(max_attempts: int) -> str:
    """The retry clause of an exhausted-budget ``device.combine_incomplete``
    description (issue #1185): how many attempts were made. Empty on the
    single-attempt path, which has no retries to disclose."""
    if max_attempts <= 1:
        return ""
    return (
        f" after {max_attempts} attempts against independent netlist "
        "copies (issue #1185)"
    )


def _combine_attempts_remedy(max_attempts: int) -> str:
    """The closing sentence of an exhausted-budget ``device.combine_incomplete``
    description (issue #8977), appended after the parenthesised KLayout error
    text: names ``options.combine_devices_max_attempts`` and the budget that
    was spent, so a caller who does not know the option does not read
    ``status: "inconclusive"`` plus un-combined device counts as a
    connectivity failure. Empty on the single-attempt path, whose budget was
    set to 1 explicitly."""
    if max_attempts <= 1:
        return ""
    return (
        ". Raise options.combine_devices_max_attempts "
        f"(was {max_attempts}) and re-run to give the combine more attempts "
        "(see docs/cli/lvs.md, 'device.combine_incomplete')."
    )
