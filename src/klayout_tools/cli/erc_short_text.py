"""Text rows of ``klt erc`` for where a metal ``erc.supply_short`` is."""

from __future__ import annotations

from ._stdout_encoding import escaped


def _where(bbox: dict) -> str:
    """A raw-database-unit box in the rendering ``klt drc``'s own text
    violations use."""
    return f"({bbox['left']},{bbox['bottom']})-({bbox['right']},{bbox['top']})"


def print_short_location(finding: dict) -> None:
    """Where a metal ``erc.supply_short`` is (issue #10716): the text view
    of ``labels`` -- the shorted island and the two labels the path runs
    between. Printed only for a finding that carries the fields, so every
    other rule, and every stored payload produced before they existed,
    renders exactly as before. The net and role names are the spec's, so
    each is fitted by ``escaped`` (issue #10761)."""
    labels = finding.get("labels")
    if labels is None:
        return
    if finding.get("bbox") is not None:
        print(
            f"    shorted island: {_where(finding['bbox'])}  "
            f"layer={escaped(finding['layer'])}"
        )
    ends = []
    for name in (finding["net"], finding["other_net"]):
        label = next((entry for entry in labels if entry["net"] == name), None)
        if label is None:
            ends.append(f"{escaped(name)} (no label reached)")
        else:
            ends.append(
                f"{escaped(name)} ({label['x']},{label['y']}) "
                f"on {escaped(label['layer'])}"
            )
    print(f"    labels: {' -> '.join(ends)}  ({finding['label_count']} on the island)")


def print_short_path(finding: dict) -> None:
    """The conductor path of a metal ``erc.supply_short`` (issue #10716):
    its length, its extent and its listed shapes, one line each."""
    path = finding.get("path")
    if path is None:
        if finding.get("labels") is not None:
            print("    path: none found between the labels")
        return
    count = finding["path_shape_count"]
    note = f"  (first and last of {count})" if len(path) < count else ""
    print(
        f"    path: {count} shape{'s' if count != 1 else ''} over "
        f"{_where(finding['path_bbox'])}{note}"
    )
    for shape in path:
        print(f"      {escaped(shape['layer'])} {_where(shape['bbox'])}")
