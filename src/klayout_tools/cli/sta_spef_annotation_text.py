"""Text rendering of ``klt sta``'s ``spef_annotation`` block.

Own module because ``sta_cmd.py`` sits at the file-size limit.
"""

from __future__ import annotations


def print_spef_annotation(annotation: dict | None, *, indent: str) -> None:
    if annotation is None:
        return
    print()
    print(
        "spef_annotation: "
        f"{annotation['design_nets_annotated']}/"
        f"{annotation['design_nets_total']} design nets annotated "
        f"(complete={annotation['annotation_complete']})"
    )
    print(f"{indent}delay_changed: {annotation.get('delay_changed')}")
    print(f"{indent}reader_warning_count: {annotation.get('reader_warning_count')}")
    print(
        f"{indent}unannotated_driver_count: "
        f"{annotation.get('unannotated_driver_count')} "
        f"(partial: {annotation.get('partially_unannotated_driver_count')})"
    )
    if annotation["annotation_warning"]:
        print(f"{indent}warning: {annotation['annotation_warning']}")
    missing_sample = annotation.get("design_nets_missing_sample")
    if missing_sample:
        print(f"{indent}missing nets (sample): {', '.join(missing_sample)}")
    for key, label in (
        ("unannotated_driver_sample", "unannotated drivers (sample)"),
        ("partially_unannotated_driver_sample", "partial drivers (sample)"),
        ("floating_driver_sample", "floating no-net drivers (sample)"),
    ):
        pins = annotation.get(key)
        if pins:
            print(f"{indent}{label}: {', '.join(pins)}")
    warning_sample = annotation.get("reader_warning_sample")
    if warning_sample:
        print(f"{indent}reader warnings (sample):")
        for line in warning_sample:
            print(f"{indent}  {line}")
