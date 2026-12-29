"""``klt synthesize``'s generic-gate target: synthesis with no standard-cell
library (issue #12001).

``request.pdk.cell_library: "generic"`` stops Yosys at its own gates: ``synth``
followed by ``abc -g simple``. No PDK is resolved and no liberty is read, so
the script has no ``read_liberty``, ``dfflibmap``, ``-liberty`` or ``hilomap``.

This module holds what differs for that target: which request and run options
need a library and are therefore rejected, the ``abc`` line, the response
fields that have no value without a library, and the ``--check`` row. The rest
of the run is ``synthesize.py``'s own, which passes :data:`NO_LIBERTY` where it
would pass the resolved liberty path.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from typing import Any

from .synthesize_abc import AbcMapping, FastMode, unmapped_comb_cells
from .synthesize_abc_stages import SynthesizeError

#: The ``request.pdk.cell_library`` value selecting this target.
GENERIC_CELL_LIBRARY = "generic"

#: What the generic target passes wherever a resolved liberty path is taken.
NO_LIBERTY = ""

#: The ``(liberty_path, corner, pdk_info)`` of a run that resolves no library.
NO_LIBRARY: tuple[str, str, dict[str, Any]] = (NO_LIBERTY, "", {"root": None})

#: The combinational cells ``abc -g simple`` maps onto. Flip-flop and latch
#: cells come from ``synth`` and are not part of this list.
GENERIC_GATE_SET: tuple[str, ...] = (
    "$_AND_",
    "$_MUX_",
    "$_NOT_",
    "$_OR_",
    "$_XOR_",
)

#: The response's ``sta_unavailable_reason`` for this target.
STA_UNAVAILABLE_NO_LIBRARY = (
    "the generic target has no standard-cell library to time the netlist against"
)


def is_generic_request(request: dict[str, Any]) -> bool:
    """Whether ``request`` selects the generic target."""
    pdk = request.get("pdk")
    return isinstance(pdk, dict) and pdk.get("cell_library") == GENERIC_CELL_LIBRARY


def _reject(option: str, why: str) -> None:
    raise SynthesizeError(
        f"{option} is not supported with request.pdk.cell_library "
        f"'{GENERIC_CELL_LIBRARY}': {why}"
    )


def _object(request: dict[str, Any], key: str) -> dict[str, Any]:
    """``request[key]`` when it is an object, else ``{}`` -- a malformed value
    is left for that field's own validator to report."""
    value = request.get(key)
    return value if isinstance(value, dict) else {}


def _library_options(request: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """``(option, reason)`` for every option of ``request`` that needs a
    standard-cell library."""
    if _object(request, "pdk").get("corner") is not None:
        yield "request.pdk.corner", "there is no liberty corner to select"
    for key, value in _object(request, "constraints").items():
        # `null` and `[]` constrain nothing.
        if value is not None and value != []:
            yield (
                f"request.constraints.{key}",
                "there is no library timing or cell to apply it to",
            )
    for key, why in (
        ("latch_map", "there is no library latch cell to map onto"),
        ("arithmetic", "candidate selection measures area and delay in a library"),
    ):
        if request.get(key) is not None:
            yield f"request.{key}", why
    if _object(request, "preplacement_repair").get("enabled"):
        yield (
            "request.preplacement_repair",
            "electrical repair needs library cells and LEF",
        )
    if _object(request, "baseline").get("netlist_path") is not None:
        yield (
            "request.baseline.netlist_path",
            "re-measuring a netlist needs a liberty; use baseline.response_path",
        )
    synthesis = _object(request, "synthesis")
    if synthesis.get("abc_genlib"):
        yield "request.synthesis.abc_genlib", "the genlib is generated from a liberty"
    if "abc_script" in synthesis:
        yield (
            "request.synthesis.abc_script",
            "a custom script replaces the mapping onto the stated gate set",
        )
    yield from _macro_library_options(request.get("macros"))


def _macro_library_options(macros: Any) -> Iterator[tuple[str, str]]:
    if not isinstance(macros, list):
        return
    for index, macro in enumerate(macros):
        if isinstance(macro, dict) and macro.get("lib") is not None:
            yield (
                f"request.macros[{index}].lib",
                "no liberty is read; declare the macro with verilog_blackbox or lef",
            )


def reject_library_options(request: dict[str, Any]) -> None:
    """Raise :class:`SynthesizeError` naming the first option of a generic
    ``request`` that needs a library. A no-op for every other request."""
    if not is_generic_request(request):
        return
    for option, why in _library_options(request):
        _reject(option, why)


def reject_run_options(
    request: dict[str, Any],
    *,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    restructure_timing: bool = False,
) -> None:
    """:func:`reject_library_options` for the run's own flags."""
    if not is_generic_request(request):
        return
    for option, given, why in (
        ("--pdk", pdk_variant is not None, "no PDK is resolved"),
        ("--pdk-root", pdk_root is not None, "no PDK is resolved"),
        ("--restructure-timing", restructure_timing, "there is no timing to meet"),
    ):
        if given:
            _reject(option, why)


def abc_command(fast: FastMode) -> str:
    """The script's mapping pass: ``abc -g simple``, keeping the two
    ``request.synthesis.abc_fast`` forms."""
    if fast == "native":
        return "abc -fast -g simple"
    if fast == "inline":
        return "abc -g simple -script +strash;dretime;map"
    return "abc -g simple"


def with_target(
    mapping: AbcMapping | None, request: dict[str, Any]
) -> AbcMapping | None:
    """``mapping`` marked as generic, so its disclosure does not name a
    ``liberty`` pass that never ran."""
    if mapping is None or not is_generic_request(request):
        return mapping
    return dataclasses.replace(mapping, generic=True)


def _target_block(counts: dict[str, int] | None) -> dict[str, Any]:
    """The response's ``target`` field. ``cells_outside_gate_set`` lists the
    combinational Yosys primitives in ``counts`` that ``abc`` did not map
    (``$_TBUF_``, for one); ``null`` when there are no mapped counts."""
    return {
        "cell_library": GENERIC_CELL_LIBRARY,
        "gate_set": list(GENERIC_GATE_SET),
        "cells_outside_gate_set": (
            None
            if counts is None
            else [
                cell
                for cell in unmapped_comb_cells(counts)
                if cell not in GENERIC_GATE_SET
            ]
        ),
    }


def apply_target(response: dict[str, Any], liberty_path: str) -> None:
    """For a generic run (``liberty_path`` is :data:`NO_LIBERTY`), set every
    library-derived field of ``response`` to ``None`` -- never ``0`` -- and add
    ``target``. A library run's response is left untouched."""
    if liberty_path:
        return
    response.update(
        area_um2=None,
        sequential_area_um2=None,
        leakage_power_nw=None,
        leakage_by_type_nw=None,
        cells_without_area=None,
        modules=[
            {**row, "area_um2": None, "sequential_area_um2": None}
            for row in response["modules"]
        ],
        target=_target_block(response["instance_counts_by_type"]),
    )


def with_partial_target(report: dict[str, Any], liberty_path: str) -> dict[str, Any]:
    """The ABC-timeout report of a generic run, naming its target."""
    if not liberty_path:
        report["target"] = _target_block(None)
    return report


def check_rows(
    committed: dict[str, Any], request: dict[str, Any], checks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """``klt synthesize --check``'s rows for the target. When the committed
    report or the request is generic, a ``target`` row compares the two. A
    generic request has no liberty, so it has no deck row."""
    recorded = committed.get("target")
    generic = is_generic_request(request)
    if recorded is None and not generic:
        return checks
    expected = None
    if isinstance(recorded, dict):
        expected = {key: recorded.get(key) for key in ("cell_library", "gate_set")}
    actual = None
    if generic:
        actual = {
            "cell_library": GENERIC_CELL_LIBRARY,
            "gate_set": list(GENERIC_GATE_SET),
        }
        checks = [
            row for row in checks if row["field"] != "provenance.deck.content_hash"
        ]
    return [
        *checks,
        {
            "field": "target",
            "expected": expected,
            "actual": actual,
            "match": expected == actual,
        },
    ]
