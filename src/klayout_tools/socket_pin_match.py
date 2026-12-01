"""The ``pins`` check's label matcher: does one declared pin have a text
label on its declared layer, within tolerance of its declared position?

Split out of :mod:`klayout_tools.socket_check` to respect its per-file size
ratchet when the per-pin ``label`` field was added (issue #8370). Pure: it
reads only the descriptor's validated pin dict and the text index
``socket_check`` builds from the layout, so it needs no ``klayout.db``.

Two names per pin (issue #8370). ``name`` is the *published* interface name
-- the one ``klt lef-abstract`` writes as ``PIN <name>`` and every
diagnostic reports. An optional ``label`` is the *physical* text drawn in
the layout, for a block whose internal labels (per-cell role names, say)
differ from its integrator-facing contract. The matcher looks up ``label``
when declared, else ``name`` -- one rule shared by the ``pins`` check and
the ``power_ports`` facts, so the two never disagree about whether a pin's
label was found. Two published pins may carry the same ``label`` (one
``ROLE_VDD`` text at each of two supply locations): each pin keeps its own
``layer``/``x``/``y``/``tolerance_um``, which is what tells the locations
apart -- the case a document-wide ``label -> name`` map cannot express.

Output rule: a violation's ``pin`` is always the published ``name``, never
the label. ``expected`` gains a ``label`` entry only when one is declared,
so a descriptor without ``label`` reports exactly what it always did.
"""

from __future__ import annotations

from typing import Any

from ._check_result import fmt_layer as _fmt_layer


def _pin_expected(pin: dict[str, Any]) -> dict[str, Any]:
    expected = {
        "layer": _fmt_layer(pin["layer"]),
        "x_um": pin["x"],
        "y_um": pin["y"],
        "tolerance_um": pin["tolerance_um"],
    }
    if pin["label"]:
        expected["label"] = pin["label"]
    return expected


def _text_actual(entry: dict[str, Any], dbu_um: float) -> dict[str, Any]:
    return {
        "layer": _fmt_layer(entry["layer"]),
        "x_um": entry["x_dbu"] * dbu_um,
        "y_um": entry["y_dbu"] * dbu_um,
        "cell": entry["cell"],
    }


def _pin_violation(
    pin: dict[str, Any],
    texts_by_name: dict[str, list[dict[str, Any]]],
    dbu_um: float,
) -> dict[str, Any] | None:
    """The ``pins`` check's violation for one declared pin, or ``None`` when
    its label is present on its declared layer within tolerance. Shared by
    ``socket_check``'s ``_check_pins`` and the ``power_ports`` facts (issue
    #2839), so the two never disagree about whether a pin's label was
    found."""
    matches = texts_by_name.get(pin["label"] or pin["name"], [])
    if not matches:
        return {
            "pin": pin["name"],
            "reason": "missing",
            "expected": _pin_expected(pin),
            "actual": [],
        }

    on_layer = [m for m in matches if m["layer"] == pin["layer"]]
    if not on_layer:
        actual = sorted(
            (_text_actual(m, dbu_um) for m in matches),
            key=lambda a: (a["cell"], a["layer"], a["x_um"], a["y_um"]),
        )
        return {
            "pin": pin["name"],
            "reason": "wrong_layer",
            "expected": _pin_expected(pin),
            "actual": actual,
        }

    expected_x_dbu = round(pin["x"] / dbu_um)
    expected_y_dbu = round(pin["y"] / dbu_um)
    tolerance_dbu = round(pin["tolerance_um"] / dbu_um)
    within_tolerance = [
        m
        for m in on_layer
        if abs(m["x_dbu"] - expected_x_dbu) <= tolerance_dbu
        and abs(m["y_dbu"] - expected_y_dbu) <= tolerance_dbu
    ]
    if not within_tolerance:
        actual = sorted(
            (_text_actual(m, dbu_um) for m in on_layer),
            key=lambda a: (a["cell"], a["layer"], a["x_um"], a["y_um"]),
        )
        return {
            "pin": pin["name"],
            "reason": "misplaced",
            "expected": _pin_expected(pin),
            "actual": actual,
        }
    return None
