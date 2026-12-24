"""Read the ``PORT`` geometry statements of one LEF macro's pins (issue #10922).

:mod:`klayout_tools.lef_header` reads each ``PORT`` shape as a bounding box. A
caller that has to know where a ``POLYGON`` actually runs, as the pin-on-track
check in :mod:`klayout_tools.place_and_route_pin_tracks` does, needs its
vertices. They are read here with that module's own block patterns.

Headless: pure Python text parsing, no ``pya``/``klayout.db``.
"""

from __future__ import annotations

from collections.abc import Iterator

from .lef_header import (
    _BLOCK_RE,
    _PIN_RE,
    _PORT_BLOCK_RE,
    _PORT_STATEMENT_RE,
    _strip_comments,
)

#: ``(layer, "RECT" | "POLYGON", coordinates)``, in macro-local micrometres.
Shape = tuple[str, str, list[float]]


def _port_shapes(body: str) -> Iterator[Shape]:
    """One :data:`Shape` per geometry statement of a PORT body. A ``PATH`` or
    ``VIA`` is left out: the router's on-track rule reads neither."""
    layer: str | None = None
    for keyword, raw_args in _PORT_STATEMENT_RE.findall(body):
        key = keyword.upper()
        args = raw_args.split()
        if key == "LAYER":
            layer = args[0] if args else None
        elif layer is not None and key in ("RECT", "POLYGON"):
            if args and args[0].upper() == "MASK":
                args = args[2:]
            coords = []
            for token in args:
                try:
                    coords.append(float(token))
                except ValueError:
                    continue
            if key == "RECT" and len(coords) >= 4:
                yield layer, "RECT", coords[:4]
            elif key == "POLYGON" and len(coords) >= 6 and len(coords) % 2 == 0:
                yield layer, "POLYGON", coords


def read_lef_macro_pin_shapes(path: str, master: str) -> dict[str, list[Shape]] | None:
    """The shapes of each pin of ``MACRO master`` in the LEF file at ``path``,
    in source order.

    ``None`` when the file cannot be read, has no such ``MACRO``, or holds a
    ``PORT`` that cannot be carved out: none of those is evidence about the
    pins. A pin without a ``RECT`` or ``POLYGON`` maps to ``[]``.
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
    pins: dict[str, list[Shape]] = {}
    for pin, pin_body in _PIN_RE.findall(body):
        ports = _PORT_BLOCK_RE.findall(pin_body)
        if len(ports) != pin_body.upper().replace(";", " ").split().count("PORT"):
            return None
        pins.setdefault(pin, []).extend(
            shape for port_body in ports for shape in _port_shapes(port_body)
        )
    return pins


__all__ = ["Shape", "read_lef_macro_pin_shapes"]
