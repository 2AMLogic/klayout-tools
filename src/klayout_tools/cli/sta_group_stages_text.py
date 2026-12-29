"""Text rendering of ``klt sta``'s ``path_group_stages`` block (issue #11855).

Own module because ``sta_cmd.py`` sits at the file-size limit.
"""

from __future__ import annotations


def print_path_group_stages(block: dict | None, *, indent: str) -> None:
    """Issue #11855: one line per path group's worst path, worst first, or the
    block's status and reason when the query did not run. The stage tables stay
    JSON-only; a row without one says so."""
    if not block:
        return
    if block["status"] != "ok":
        print(f"{indent}path_group_stages: {block['status']} ({block['reason']})")
        return
    for side in ("setup", "hold"):
        for index, row in enumerate(block[side]):
            stages = row["stages"]
            missing = (
                ""
                if stages["status"] == "ok"
                else f" stages={stages['status']} ({stages['reason']})"
            )
            print(
                f"{indent}path_group_stages.{side}[{index}]: "
                f"path_group={row['path_group']} {row['check_type']} "
                f"{row['startpoint']} -> {row['endpoint']} "
                f"slack_ns={row['slack_ns']}{missing}"
            )
