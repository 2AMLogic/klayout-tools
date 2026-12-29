"""Text rendering of a routed-DEF refusal of T1 item 11 (issue #11569).

Its own module, beside :mod:`.signoff_tier_text` which calls it, to keep that
one under its size ratchet (see ``scripts/README.md``).
"""

from __future__ import annotations

from ..signoff_text_line import print_report_line
from ._stdout_encoding import escaped


def _routed_path(value: object) -> str:
    """A recorded artifact path; ``portable_paths`` writes ``{path, scope}``."""
    if isinstance(value, dict):
        value = value.get("path") or f"<{value.get('scope')}>"
    return escaped(str(value))


def print_routed_def(item: dict) -> None:
    """Issue #11569: what a routed-DEF refusal of item 11 is about (the DEF,
    the GDS, the missing tie), so it reads without the JSON."""
    detail = item.get("detail") or {}
    for supply in detail.get("supplies_without_grid") or []:
        print_report_line(
            f"        supply without a measured grid: {escaped(str(supply))}"
        )
    block = detail.get("routed_def")
    if not block:
        return
    print_report_line(
        f"        routed DEF: {_routed_path(block.get('def_path'))} "
        f"({block.get('def_content_hash')})"
    )
    gds_hash = block.get("gds_content_hash")
    if gds_hash is not None:
        print_report_line(
            f"        describes GDS: {_routed_path(block.get('gds_path'))} ({gds_hash})"
        )
    problem = block.get("problem")
    if problem:
        print_report_line(f"        problem: {problem}")
    for kind, value in (block.get("cited_layout_hashes") or {}).items():
        print_report_line(f"        cited {kind} layout hash: {value}")
    for side in ("def_only", "gds_only", "pdn_missing_layers"):
        for example in block.get(side) or []:
            print_report_line(f"        {side}: {escaped(str(example))}")
    if block.get("gds_top_cell") is not None:
        print_report_line(f"        GDS cell: {escaped(str(block['gds_top_cell']))}")
    for kind, value in (block.get("cited_tops") or {}).items():
        print_report_line(f"        cited {kind} top: {escaped(str(value))}")
