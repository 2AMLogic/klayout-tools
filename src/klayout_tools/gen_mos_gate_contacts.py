"""How a ``mos_array`` folded unit's gate comb is contacted (issue #10573).

``klt gen mos_array`` with ``finger_topology="parallel"`` and ``fingers > 1``
ties every gate stripe into one poly comb above the diffusion. With
``gate_contact`` that comb is the gate terminal: poly-to-local-metal cuts
under a local-metal pad, where ``U<i>_G`` is reported. The comb is also the
only path the gate current of an interior finger takes, so one cut at its
centre leaves an outer finger tens of poly squares from the terminal --
several hundred ohms on a wide folded device, where a cut at every finger
is a few.

``params.gate_contacts`` names the contacting mode (:data:`GATE_CONTACTS_MODES`):

- ``"single"`` (the default) is the pre-#10573 cell: one cut at the comb's
  centre under one contact-region pad, whatever the finger count.
- ``"per_finger"`` puts one cut on the comb directly above every finger and
  stretches that pad into one continuous strap enclosing all of them.

Split out of :mod:`klayout_tools.gen` (file-size ratchet): ``gen.py`` draws
the comb through :func:`gate_comb` and guards the mode through
:func:`check_gate_contacts`; :mod:`klayout_tools.gen_describe` validates a
request through :func:`validate_gate_contacts` and reports the mode through
:func:`gate_contacts_note`.
"""

from __future__ import annotations

from typing import Any

from .gen_base import CONTACT_SIZE_UM, ENCLOSURE_MARGIN_UM, GenError

#: Accepted values of ``mos_array``'s ``gate_contacts`` param, in the order
#: the error message for an unknown mode lists them.
GATE_CONTACTS_MODES = ("single", "per_finger")


def per_finger_requirement(
    gate_contact: bool, finger_topology: str, fingers: int
) -> str | None:
    """The setting a ``gate_contacts='per_finger'`` unit lacks, or ``None``
    when it has a contacted parallel comb for the cuts to sit on."""
    if not gate_contact:
        return (
            "params.gate_contact=true "
            "(the comb's cuts and strap are drawn only with it)"
        )
    if finger_topology != "parallel":
        return "params.finger_topology='parallel' (a 'series' unit has no gate comb)"
    if fingers < 2:
        return "params.fingers > 1 (a single-finger unit's comb takes one cut)"
    return None


def check_gate_contacts(
    gate_contacts: str, gate_contact: bool, finger_topology: str, fingers: int
) -> None:
    """Reject a ``gate_contacts`` mode the unit device cannot draw: an
    unsupported name, or ``"per_finger"`` on a unit without a contacted
    parallel comb. The message names the missing setting and all three the
    mode needs, so one error is enough to fix the request."""
    if gate_contacts not in GATE_CONTACTS_MODES:
        raise GenError(
            "generator 'mos_array': params.gate_contacts must be "
            + " or ".join(repr(mode) for mode in GATE_CONTACTS_MODES)
        )
    if gate_contacts != "per_finger":
        return
    missing = per_finger_requirement(gate_contact, finger_topology, fingers)
    if missing is not None:
        raise GenError(
            "generator 'mos_array': params.gate_contacts='per_finger' requires a "
            "contacted parallel gate comb: params.gate_contact=true, "
            "params.finger_topology='parallel' and params.fingers > 1; missing "
            + missing
        )


def validate_gate_contacts(params: dict[str, Any]) -> None:
    """:func:`check_gate_contacts` over a resolved ``mos_array`` params dict."""
    check_gate_contacts(
        params["gate_contacts"],
        params["gate_contact"],
        params["finger_topology"],
        params["fingers"],
    )


def gate_comb(
    boxes: dict[str, list[tuple[float, float, float, float]]],
    poly_positions: list[tuple[float, float]],
    comb_y: tuple[float, float],
    gate_contacts: str | None,
) -> None:
    """Draw onto ``boxes`` (in place) the poly gate comb that ties a parallel
    unit's ``poly_positions`` (each stripe's ``(x0, x1)``) together, spanning
    ``comb_y`` -- and, unless ``gate_contacts`` is ``None`` (a bare-poly gate),
    the comb's cuts and the one local-metal strap enclosing them.

    ``"single"`` is the pre-#10573 geometry, expression for expression: one
    cut at the comb's centre -- where ``U<i>_G`` is reported in every mode --
    under a square of ``CONTACT_SIZE_UM + 2 * ENCLOSURE_MARGIN_UM``.

    ``"per_finger"`` puts one cut on the comb centred above each stripe and
    grows the square along the comb into a strap enclosing the first and last
    cut by that same ``ENCLOSURE_MARGIN_UM``. A stripe narrower than a cut
    would leave those two overhanging the comb's ends, so the comb grows under
    the strap by exactly as much: it stays symmetric about its centre, keeps
    its height, and its ends stay well inside the unit's own extent, so the
    reported terminal, the cell's extent and every pitch are unchanged.
    Adjacent cuts end up one finger pitch less a cut apart -- wider than the
    gap between the S/D pads either side of a gate, since a cut is narrower
    than its pad -- so no cut-spacing rule binds that those pads did not
    already clear."""
    comb_y0, comb_y1 = comb_y
    comb_x0, comb_x1 = poly_positions[0][0], poly_positions[-1][1]
    if gate_contacts is not None:
        contact_half = CONTACT_SIZE_UM / 2.0
        pad_half = (CONTACT_SIZE_UM + 2 * ENCLOSURE_MARGIN_UM) / 2.0
        g_cx = (poly_positions[0][0] + poly_positions[-1][1]) / 2.0
        g_cy = (comb_y0 + comb_y1) / 2.0
        cut_cxs = (
            [(px0 + px1) / 2.0 for (px0, px1) in poly_positions]
            if gate_contacts == "per_finger"
            else [g_cx]
        )
        comb_x0 = min(comb_x0, cut_cxs[0] - pad_half)
        comb_x1 = max(comb_x1, cut_cxs[-1] + pad_half)
        boxes["contact"].extend(
            (
                cx - contact_half,
                g_cy - contact_half,
                cx + contact_half,
                g_cy + contact_half,
            )
            for cx in cut_cxs
        )
        boxes["metal"].append(
            (
                cut_cxs[0] - pad_half,
                g_cy - pad_half,
                cut_cxs[-1] + pad_half,
                g_cy + pad_half,
            )
        )
    boxes["poly"].append((comb_x0, comb_y0, comb_x1, comb_y1))


def gate_contacts_note(params: dict[str, Any], notes: list[str]) -> None:
    """Add the ``drc_hints.notes`` entry describing ``per_finger`` contacting.
    ``"single"`` adds nothing, so every report that predates the param is
    unchanged."""
    if params["gate_contacts"] != "per_finger":
        return
    notes.append(
        "params.gate_contacts is 'per_finger': each unit device's gate comb "
        f"carries one contact above each of its {params['fingers']} fingers, "
        "all enclosed by one continuous local-metal strap; U<i>_G is still "
        "reported once per unit, at the strap's centre"
    )
