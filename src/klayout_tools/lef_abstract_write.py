"""LEF text emission for ``klt lef-abstract`` (:mod:`klayout_tools.lef_abstract`):
:func:`_write_lef` and the two coordinate formatters it uses.

Extracted as a pure move from ``lef_abstract.py`` (issue #9153) so that file,
pinned by ``file-size-baseline.json``'s ratchet, does not grow. ``lef_abstract``
imports ``_write_lef`` back by name, so tests that monkeypatch
``lef_abstract._write_lef`` are unaffected. The writer takes the verb's
``error`` exception class as a parameter (mirroring
:func:`klayout_tools._layout.load_layout` and the sibling
``lef_abstract_no_layout`` helpers) so this module never imports
``lef_abstract`` -- no import cycle.

The ``FOREIGN <macro> <x> <y>`` statement carries the macro's frame shift
(issue #9153): the point in the source GDS cell that the macro-local origin
(the lower-left corner of the ``SIZE`` box) sits on -- the same shift every
emitted ``PIN``/``OBS`` coordinate already received. A reader that honours
``FOREIGN`` lands the GDS content on the placed ``SIZE`` box; the ``0 0`` the
writer used to emit unconditionally lands a block drawn away from the origin
``(x, y)`` off it, silently. See ``docs/cli/lef-abstract.md``, "GDS frame
alignment".
"""

from __future__ import annotations

from typing import Any


def _rect_line(x0: float, y0: float, x1: float, y1: float) -> str:
    coords = " ".join(_fmt_num(v) for v in (x0, y0, x1, y1))
    return f"        RECT {coords} ;"


def _fmt_num(value: float) -> str:
    """Format a micrometre coordinate for LEF text: fixed 4-decimal
    precision -- e.g. ``1.5`` -> ``"1.5000"``, ``0.375`` -> ``"0.3750"``.
    A trailing run of zeros is harmless LEF syntax; fixed precision (rather
    than trimming) keeps every emitted coordinate the same width and avoids
    ever emitting a bare integer token some LEF readers are stricter about."""
    return f"{value:.4f}"


def _write_lef(
    *,
    output_path: str,
    macro_name: str,
    macro_class: str,
    symmetry: list[str],
    width_um: float,
    height_um: float,
    foreign_um: tuple[float, float],
    pin_groups: list[list[dict[str, Any]]],
    obs: list[tuple[str, list[dict[str, Any]]]],
    error: type[Exception],
) -> None:
    """Write the ``MACRO`` abstract as LEF text to ``output_path``.

    ``foreign_um`` is the ``FOREIGN`` point in micrometres. Raises ``error``
    (the caller's exception class) when the file cannot be written."""
    lines: list[str] = [
        "VERSION 5.7 ;",
        'BUSBITCHARS "[]" ;',
        'DIVIDERCHAR "/" ;',
        "",
        f"MACRO {macro_name}",
        f"  CLASS {macro_class} ;",
        f"  FOREIGN {macro_name} {_fmt_num(foreign_um[0])} {_fmt_num(foreign_um[1])} ;",
        "  ORIGIN 0 0 ;",
        f"  SIZE {_fmt_num(width_um)} BY {_fmt_num(height_um)} ;",
    ]
    if symmetry:
        lines.append(f"  SYMMETRY {' '.join(symmetry)} ;")

    for group in pin_groups:
        name = group[0]["name"]
        lines.append(f"  PIN {name}")
        lines.append(f"    DIRECTION {group[0]['direction']} ;")
        lines.append(f"    USE {group[0]['use']} ;")
        for pin in (pin for pin in group if pin["rects_um"]):
            lines += ["    PORT", f"      LAYER {pin['lef_layer']} ;"]
            lines += [_rect_line(*rect) for rect in pin["rects_um"]]
            lines.append("    END")
        lines.append(f"  END {name}")

    for lef_layer, shapes in obs:
        if not shapes:
            continue
        lines.append("  OBS")
        lines.append(f"    LAYER {lef_layer} ;")
        for shape in shapes:
            if shape["kind"] == "rect":
                lines.append(_rect_line(*shape["rect_um"]))
            else:
                coords = " ".join(
                    f"{_fmt_num(x)} {_fmt_num(y)}" for x, y in shape["points_um"]
                )
                lines.append(f"        POLYGON {coords} ;")
        lines.append("  END")

    lines.append(f"END {macro_name}")
    lines.append("END LIBRARY")

    try:
        with open(output_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise error(f"could not write LEF abstract '{output_path}': {exc}") from exc
