"""Text rendering of ``klt sta``'s power fields: ``estimated_power_mw``,
``power_breakdown_mw`` and ``power_basis``.

Own module because ``sta_cmd.py`` sits at the file-size limit.
"""

from __future__ import annotations


def print_power_fields(fields: dict, *, indent: str) -> None:
    """The total, its breakdown, then what the estimate was based on."""
    print(f"{indent}estimated_power_mw: {fields['estimated_power_mw']}")
    _print_power_breakdown(fields.get("power_breakdown_mw"), indent=indent)
    basis = fields.get("power_basis")
    if basis is None:
        return
    print(
        f"{indent}power_basis: activity_source={basis['activity_source']} "
        f"activity={basis['activity']} duty={basis['duty']} "
        f"parasitics={basis['parasitics']}"
    )
    if "activity_file" in basis:  # issue #12032
        file = basis["activity_file"]
        print(
            f"{indent}activity_file: dut_scope={file['dut_scope']} annotated="
            f"{file['design_nets_annotated']}/{file['design_nets_total']} nets "
            f"clock_period_mismatch={file['clock_period_mismatch']}"
        )


def _print_power_breakdown(block: dict | None, *, indent: str) -> None:
    """Issue #11113: the total's internal / switching / leakage terms (mW),
    then one line per cell group when the by-group split is available."""
    if block is None:
        return
    rows = [("power_breakdown_mw", block)] + [
        (f"  {group}", terms) for group, terms in (block["by_group"] or {}).items()
    ]
    for label, terms in rows:
        values = " ".join(
            f"{key}={terms[key]}"
            for key in ("internal", "switching", "leakage", "total")
        )
        print(f"{indent}{label}: {values}")
