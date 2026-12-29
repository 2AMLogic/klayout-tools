"""The ``antenna_summary`` of a ``--pdk`` ``--omit-antenna-tables`` report."""

from __future__ import annotations

from typing import Any

from .erc_antenna_gate import graded_levels

#: ``gates[].antenna_verdict`` values the ``--pdk`` projection drops: the
#: report keeps every gate a reader must still see (issue #10216).
DROPPED_VERDICTS = frozenset({"pass", "pass_partial"})

#: ``levels[].verdict`` values a limit was applied to.
_GRADED = frozenset({"pass", "violate"})


def project_gates(gates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``gates[]`` a graded projection keeps: every ``violate``,
    ``unchecked`` and exempt gate, as the same objects (so byte-identical
    to the unprojected run); ``pass`` and ``pass_partial`` gates are dropped.
    """
    return [
        gate
        for gate in gates
        if "antenna_exemption" in gate
        or gate["antenna_verdict"] not in DROPPED_VERDICTS
    ]


def antenna_summary(gates: list[dict[str, Any]]) -> dict[str, Any]:
    """What the dropped ``gates[]`` rows said, as counts (issue #10216).

    ``gates`` counts every gate once by ``antenna_verdict``, with
    ``pass_partial`` (a gate-wide rollup) beside the level verdicts and
    ``exempt`` counting the gates carrying ``antenna_exemption`` only there.
    ``levels`` has one entry per graded stackup role (every non-gate role
    over the non-exempt gates, and the gate role over every gate under
    ``gate_antenna``, where an exempt gate that violates it counts as
    ``violate``), in fabrication order: the ``pass``/``violate``/``unchecked``
    counts, ``gates_with_conductor`` (a nonzero ``step_area_um2``) and the
    worst ``antenna_ratio`` among the graded ones with its ``gate_id`` --
    ``None`` when none is graded, the lowest ``gate_id`` on a tie.
    """
    counted: dict[str, int] = dict.fromkeys(
        ("pass", "pass_partial", "violate", "unchecked", "exempt"), 0
    )
    levels: dict[str, dict[str, Any]] = {}
    for gate in gates:
        exempt = "antenna_exemption" in gate and gate["antenna_verdict"] != "violate"
        counted["exempt" if exempt else gate["antenna_verdict"]] += 1
        for level in graded_levels(gate):
            entry = levels.setdefault(
                level["layer"],
                {
                    "layer": level["layer"],
                    "pass": 0,
                    "violate": 0,
                    "unchecked": 0,
                    "gates_with_conductor": 0,
                    "worst": None,
                },
            )
            entry[level["verdict"]] += 1
            if level["step_area_um2"]:
                entry["gates_with_conductor"] += 1
            worst = entry["worst"]
            if level["verdict"] in _GRADED and (
                worst is None or level["antenna_ratio"] > worst["antenna_ratio"]
            ):
                entry["worst"] = {
                    "antenna_ratio": level["antenna_ratio"],
                    "gate_id": gate["gate_id"],
                }
    return {"gates": counted, "levels": list(levels.values())}
