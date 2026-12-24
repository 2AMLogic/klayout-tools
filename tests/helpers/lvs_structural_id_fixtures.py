"""Synthetic LVS reports whose ``layout_structural_id`` names anonymous
layout devices (issue #10819), shared by the two test modules of the rerun
comparison view: ``test_lvs_structural_id_handle_rerun.py`` (the view's own
behaviour) and ``test_evidence_canonicalize_rerun_equivalence.py`` (that
``klt evidence canonicalize --kind lvs`` and ``klt lvs --check … --rerun``
agree on it). The disclosure half of the view is
``test_lvs_anonymous_handle_rerun.py`` (issue #8736).
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from helpers.evidence_reports import base_report as _base_report

#: An unnamed driver ``$9`` (``d`` on the output, ``g`` on the input, ``s``
#: on the rail, ``b`` on the substrate) and the next stage's gate ``$2`` on
#: the output -- the handles of the issue's ``$2.g,$9.d`` output row.
DRIVER = "$9"
GATE = "$2"
DRIVER_NAME = "$anon<b@3+d@0+g@1+s@2>"
GATE_NAME = "$anon<g@0>"


def net_row(
    layout: str,
    layout_id: int | None,
    structural_id: str | None,
    reference: str | None = None,
    *,
    circuit: str = "TOP",
) -> dict[str, Any]:
    """A ``net_correspondence[]`` row in the reporter's ``pair`` shape: the
    layout net's name, ordinal and attachment list, its circuit, and the
    reference net it was paired with."""
    return {
        "layout": layout,
        "layout_id": layout_id,
        "layout_structural_id": structural_id,
        "layout_circuit": circuit,
        "layout_anchor": None,
        "reference": reference,
        "reference_id": layout_id,
        "reference_structural_id": f"M{reference}.d" if reference else None,
        "reference_circuit": "TOP",
        "reference_anchor": None,
        "pin": False,
    }


def inverter_rows() -> list[dict[str, Any]]:
    """Four nets of one circuit: output ``\\$1`` (``$2.g,$9.d``), ``IN``,
    ``VDD`` and ``GND``, each on its own reference net."""
    return [
        net_row("\\$1", 0, f"{DRIVER}.d,{GATE}.g", "OUT"),
        net_row("IN", 1, f"{DRIVER}.g", "IN"),
        net_row("VDD", 2, f"{DRIVER}.s", "VDD"),
        net_row("GND", 3, f"{DRIVER}.b", "GND"),
    ]


def structural_id_report(
    rows: list[dict[str, Any]], *, topology_on: int | None = 0, role: str = "layout"
) -> dict[str, Any]:
    """A LVS report whose ``net_correspondence[]`` is ``rows`` and whose one
    mismatch -- a ``topology`` warning -- carries a copy of row
    ``topology_on`` as its ``net`` (none when ``topology_on`` is ``None``)."""
    report = _base_report("lvs")
    report["provenance"]["input"] = {"role": role}
    report["net_correspondence"] = copy.deepcopy(rows)
    net = copy.deepcopy(rows[topology_on]) if topology_on is not None else None
    report["mismatches"] = [
        {
            "category": "topology",
            "severity": "warning",
            "description": "single-terminal net",
            "side": "both",
            "net": net,
            "device": None,
            "property": None,
            "details": None,
            "circuit": None,
            "instance": None,
            "subcircuit": None,
        }
    ]
    report["mismatch_count"] = 1
    return report


def renumber(report: dict[str, Any], handles: Mapping[str, str]) -> dict[str, Any]:
    """A deep copy of ``report`` with every anonymous device handle in every
    ``layout_structural_id`` replaced through ``handles``, each list sorted
    again the way the writer sorts it."""
    renamed = copy.deepcopy(report)
    for row in structural_id_rows(renamed):
        structural_id = row["layout_structural_id"]
        items = []
        for item in structural_id.split(","):
            handle, dot, terminal = item.rpartition(".")
            items.append(f"{handles.get(handle, handle)}{dot}{terminal}")
        row["layout_structural_id"] = ",".join(sorted(items))
    return renamed


def structural_id_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Every net row of ``report``: the ``net_correspondence[]`` rows, then
    the ``net`` of each mismatch that carries one."""
    rows = list(report.get("net_correspondence") or [])
    rows += [
        mismatch["net"]
        for mismatch in report.get("mismatches") or []
        if isinstance(mismatch, dict) and isinstance(mismatch.get("net"), dict)
    ]
    return rows


def structural_ids(report: dict[str, Any]) -> list[str | None]:
    """The ``layout_structural_id`` of every net row, in
    :func:`structural_id_rows` order, so one assertion covers both lists."""
    return [row.get("layout_structural_id") for row in structural_id_rows(report)]
