"""The ``pins`` check's label matcher: does one declared pin have a text
label on its declared layer, within tolerance of its declared position?
Also home to :func:`classify_pin_by_name`, the supply-name heuristic that
``socket_check`` and ``socket_power_ports`` both read.

Split out of :mod:`klayout_tools.socket_check` to respect its per-file size
ratchet when the per-pin ``label`` field was added (issue #8370). Pure: it
reads only the descriptor's validated pin dict and the text index
``socket_check`` builds from the layout, so it needs no ``klayout.db``. It
is the import-graph leaf of the ``socket_check`` verb group (issue #8584):
``socket_descriptor`` and ``socket_power_ports`` may import it, never the
reverse, which keeps the group's internal modules acyclic.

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

One kind of entry has no label to match: ``conductor_only`` (issue #10916)
marks a second landing of a published pin, drawn conductor that ``klt
lef-abstract`` emits as a further ``PORT``. :func:`_conductor_violation`
writes its violation; the layout test itself is
``socket_pins_check._conductor_contains``.
"""

from __future__ import annotations

import re
from typing import Any

from ._check_result import fmt_layer as _fmt_layer

#: Name substrings (checked case-insensitively against each alphanumeric
#: token, e.g. ``AVDD33`` matches ``VDD``, ``VD`` does not) that classify a
#: pin as a supply when the descriptor does not declare an explicit
#: ``use``/``direction`` -- this repo's own documented heuristic, not an
#: open_pdks/LEF-spec convention. POWER is matched *before* GROUND so the
#: well tie ``VPW`` (a substring of sky130's ``VPWR``/``VPWRA``) cannot
#: reclassify the rail as ground (#5842). Shared by `klt lef-abstract`'s
#: emitted ``PIN USE`` and the ``power_ports`` check (issue #2839).
GROUND_NAME_TOKENS: tuple[str, ...] = ("VSS", "VGND", "GND", "VNB", "VPW")
POWER_NAME_TOKENS: tuple[str, ...] = ("VDD", "VPWR", "VCC", "VPB", "VNW")

_NAME_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


def classify_pin_by_name(name: str) -> tuple[str, str]:
    """``(direction, use)`` heuristic for a pin the descriptor does not
    explicitly classify. Name tokens are matched case-insensitively as whole
    alphanumeric runs (``AVDD33`` matches ``VDD``, ``VD`` does not) against
    :data:`POWER_NAME_TOKENS` first, then :data:`GROUND_NAME_TOKENS` -- the
    order keeps the well tie ``VPW`` from capturing sky130's ``VPWR`` as
    ground (issue #5842). Falls back to ``("INOUT", "ANALOG")`` -- LEF has
    no way to derive true signal direction from geometry alone, and
    ``ANALOG`` is the LEF-spec ``USE`` value for this class of pin (`klt
    lef-abstract`'s macros are analog blocks, per Epic #393's scope).
    """
    tokens = [tok.upper() for tok in _NAME_TOKEN_RE.findall(name)]
    for token in tokens:
        if any(marker in token for marker in POWER_NAME_TOKENS):
            return "INOUT", "POWER"
        if any(marker in token for marker in GROUND_NAME_TOKENS):
            return "INOUT", "GROUND"
    return "INOUT", "ANALOG"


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
    ``socket_pins_check``'s ``_check_pins`` and the ``power_ports`` facts
    (issue #2839), so the two never disagree about whether a pin's label was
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


def _conductor_violation(pin: dict[str, Any], drawn: bool) -> dict[str, Any] | None:
    """The ``pins`` check's violation for a ``conductor_only`` entry (issue
    #10916), or ``None`` when a drawn polygon contains its point. No text is
    looked up for such an entry, so ``expected`` carries ``conductor_only``
    to say what was graded instead -- and a report for a descriptor without
    the field never shows the key."""
    if drawn:
        return None
    return {
        "pin": pin["name"],
        "reason": "no_drawn_geometry",
        "expected": {**_pin_expected(pin), "conductor_only": True},
        "actual": [],
    }
