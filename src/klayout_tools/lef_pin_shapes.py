"""Read the ``PORT`` geometry statements of one LEF macro's pins (issue #10922).

:mod:`klayout_tools.lef_header` reads each ``PORT`` shape as a bounding box. A
caller that has to know where a ``POLYGON`` actually runs, as the pin-on-track
check in :mod:`klayout_tools.place_and_route_pin_tracks` does, needs its
vertices. They are read here with that module's own block patterns.

Headless: pure Python text parsing, no ``pya``/``klayout.db``.
"""

from __future__ import annotations

from .lef_header import (
    _BLOCK_RE,
    _PIN_RE,
    _PORT_BLOCK_RE,
    _PORT_STATEMENT_RE,
    _strip_comments,
)

#: ``(layer, "RECT" | "POLYGON", coordinates)``, in macro-local micrometres.
Shape = tuple[str, str, list[float]]


def _modelled(kind: str, coords: list[float]) -> bool:
    """Whether the coordinates are a ``RECT``, or a ``POLYGON`` with every edge
    along an axis."""
    if kind == "RECT":
        return len(coords) == 4
    points = list(zip(coords[0::2], coords[1::2], strict=False))
    return (
        len(coords) >= 6
        and len(coords) % 2 == 0
        and all(
            x0 == x1 or y0 == y1
            for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1], strict=True)
        )
    )


def _port_shapes(body: str) -> list[Shape] | None:
    """One :data:`Shape` per geometry statement of a PORT body.

    ``None`` when the body holds geometry this reader does not model: a
    ``PATH``, a ``VIA``, an ``ITERATE``, a 45-degree ``POLYGON`` or a malformed
    statement. The router reads pin shapes from a ``PATH``, a ``VIA`` and every
    ``ITERATE`` copy, so leaving one out could call a pin off-track that is not.
    """
    layer: str | None = None
    shapes: list[Shape] = []
    for keyword, raw_args in _PORT_STATEMENT_RE.findall(body):
        key = keyword.upper()
        args = raw_args.replace("(", " ").replace(")", " ").split()
        if key == "LAYER":
            layer = args[0] if args else None
        elif key in ("PATH", "VIA"):
            return None
        elif key in ("RECT", "POLYGON"):
            if args and args[0].upper() == "MASK":
                args = args[2:]
            try:
                coords = [float(token) for token in args]
            except ValueError:  # ITERATE ... DO ... BY ... STEP
                return None
            if layer is None or not _modelled(key, coords):
                return None
            shapes.append((layer, key, coords))
    return shapes


def read_lef_macro_pin_shapes(
    path: str, master: str
) -> dict[str, list[Shape] | None] | None:
    """The shapes of each pin of ``MACRO master`` in the LEF file at ``path``,
    in source order.

    ``None`` when the file cannot be read, has no such ``MACRO``, or holds a
    ``PORT`` that cannot be carved out: none of those is evidence about the
    pins. A pin with geometry this reader does not model (see
    :func:`_port_shapes`) maps to ``None``, one without geometry to ``[]``.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = _strip_comments(handle.read())
    except OSError:
        return None
    body = next(
        (
            block
            for kind, name, block in _BLOCK_RE.findall(text)
            if kind == "MACRO" and name == master
        ),
        None,
    )
    if body is None:
        return None
    pins: dict[str, list[Shape] | None] = {}
    for pin, pin_body in _PIN_RE.findall(body):
        ports = _PORT_BLOCK_RE.findall(pin_body)
        if len(ports) != pin_body.upper().replace(";", " ").split().count("PORT"):
            return None
        shapes = pins.setdefault(pin, [])
        for port_body in ports:
            found = _port_shapes(port_body)
            shapes = None if shapes is None or found is None else shapes + found
        pins[pin] = shapes
    return pins


__all__ = ["Shape", "read_lef_macro_pin_shapes"]
