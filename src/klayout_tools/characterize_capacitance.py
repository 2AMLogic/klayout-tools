"""What ``klt characterize`` says about input pin capacitance: which value a
pin carries, and where the measured one was taken.

**Which value (issue #2512).** :func:`_resolve_pin_capacitance`.

**Where (issue #11919).** Every input pin of every cell is probed at one
operating point: the grid's first input transition and first output load
(``docs/cli/characterize.md``, "Pin capacitance"). The value moves by tens of
percent with that transition, so two runs whose grids start differently are not
comparable. The deck builder, the report and the ``.lib`` header all take the
point from :func:`probe_point`, so what a run states is what it measured.
"""

from __future__ import annotations

from typing import Any


def probe_point(grid: dict[str, tuple[float, ...]]) -> dict[str, float]:
    """The probe's ``input_transition_ns`` and ``output_load_pf``, in the same
    terms as the request's ``grid``. The axes are strictly ascending, so these
    are also their smallest values."""
    return {
        "input_transition_ns": grid["input_transition_ns"][0],
        "output_load_pf": grid["output_load_pf"][0],
    }


def _resolve_pin_capacitance(
    pin: dict[str, Any], measured: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Decide what one pin's ``capacitance`` is, and say where it came from.

    Precedence (issue #2512): a caller-declared ``pins[].capacitance_pf``
    always wins -- overriding a measurement with a known-good number is a
    legitimate thing to do, and an override that the tool quietly discarded
    would be worse than no override at all. Otherwise the measured value is
    used. Output pins have neither.

    The returned dict is both what the emitter reads and what the response
    reports, so the two can never disagree about which source won.
    """
    declared = pin["capacitance_pf"] if pin["direction"] == "input" else None
    entry = measured.get(pin["name"]) if pin["direction"] == "input" else None
    measured_pf = entry["capacitance_pf"] if entry else None
    if declared is not None:
        source = "declared"
        effective = declared
    elif measured_pf is not None:
        source = "measured"
        effective = measured_pf
    else:
        source = None
        effective = None
    return {
        "capacitance_pf": effective,
        "capacitance_source": source,
        "declared_capacitance_pf": declared,
        "measured_capacitance_pf": measured_pf,
        "measured_rise_capacitance_pf": (
            entry["rise_capacitance_pf"] if entry else None
        ),
        "measured_fall_capacitance_pf": (
            entry["fall_capacitance_pf"] if entry else None
        ),
    }


def header_note(
    grid: dict[str, tuple[float, ...]], results: list[dict[str, Any]]
) -> str:
    """The text (with its leading space) that states the probe point in the
    ``.lib`` header. It belongs on the comment's first line, the only one
    ``liberty_writer`` copies into the Liberty ``comment`` attribute.

    ``""`` when the file carries no measured value (every input pin declares
    ``capacitance_pf``). Otherwise each declared pin is named, so that none
    reads as measured at this point.
    """
    sources = {
        f"{result['cell']['name']}/{pin['name']}": _resolve_pin_capacitance(
            pin, result["pin_capacitance"]
        )["capacitance_source"]
        for result in results
        for pin in result["cell"]["pins"]
    }
    if "measured" not in sources.values():
        return ""
    point = probe_point(grid)
    note = (
        " Input pin capacitance measured at input transition "
        f"{point['input_transition_ns']} ns, output load "
        f"{point['output_load_pf']} pF."
    )
    declared = [name for name, source in sources.items() if source == "declared"]
    if declared:
        note += f" Declared by the request, not measured: {', '.join(declared)}."
    return note
