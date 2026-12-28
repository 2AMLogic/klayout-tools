"""Wording and diagnostic builders for the MOS width bin-range heuristic.

The culprit search (``sim._find_width_ceiling_culprit``) stays in
:mod:`klayout_tools.sim`, reading cards through
:func:`klayout_tools.sim_model_bins.iter_mos_cards` like the bin lookup does;
this module owns the width threshold it selects on
(:data:`MODEL_WIDTH_CEILING_UM`) and only renders its result, shared by the
post-hoc ``model_bin_range`` message and the non-fatal pre-run
``model_bin_range_preflight`` warning (issue #4976). The selection keys on
``w`` as written: ``nf`` is reported but never multiplied in.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

from . import sim_model_bins

#: ``(instance, model, w_um, nf)`` as returned by the culprit search.
Culprit = tuple[str, str, float, float]

#: Width, in micrometres, at or above which a MOS instance's ``w`` as written
#: (``nf`` not multiplied in, issue #4976) is a plausible culprit for
#: ngspice's "could not find a valid modelname" failure. The true
#: per-instance bin range is a property of each PDK's own BSIM model cards
#: and cannot be derived from the netlist alone -- this is a conservative
#: empirical floor from the gf180mcu `nfet_06v0` case (observed ceiling
#: ~100-110 um, undocumented in the model file, see issue #1214), used only
#: to pick a plausible culprit instance for the diagnostic messages below,
#: never to reject a netlist outright.
MODEL_WIDTH_CEILING_UM = 100.0


MODELNAME_ABORT_RE = re.compile(
    r"(?:^Error:[ \t]*|^[ \t]*Error on line \d+ or its substitute:[ \t]*\n"
    r"[ \t]*m\S*(?:[ \t]+[^\s=]+){5}[ \t]+[^\n]*\b[wl]=[^\n]+\n)"
    r"could not find a valid modelname",
    re.IGNORECASE | re.MULTILINE,
)


def _cause(culprit: Culprit) -> str:
    _, _, w_um, nf_count = culprit
    return f"w={w_um:g}u" + (f" nf={nf_count:g}" if nf_count > 1 else "")


def message(culprit: Culprit) -> str:
    """Post-hoc wording for ngspice's ``could not find a valid modelname``."""
    inst_name, model_name, _, _ = culprit
    return (
        f'ngspice reported "could not find a valid modelname" -- likely '
        f"cause: instance '{inst_name}' ({model_name}) with {_cause(culprit)} "
        f"exceeds the model card's per-instance width bin range "
        f"(undocumented, ~{MODEL_WIDTH_CEILING_UM:g} um on gf180mcu, keyed on w as "
        "written; nf= does not widen it); use m= to parallel multiple "
        "smaller-width instances instead of a single large w= (see issues "
        "#1214, #4976)"
    )


def preflight_diagnostic(culprit: Culprit) -> dict[str, Any]:
    """Non-fatal pre-run ``model_bin_range_preflight`` warning entry."""
    inst_name, model_name, w_um, nf_count = culprit
    return {
        "severity": "warning",
        "code": "model_bin_range_preflight",
        "message": (
            f"preflight: instance '{inst_name}' ({model_name}) has "
            f"{_cause(culprit)}, at/above the ~{MODEL_WIDTH_CEILING_UM:g} um "
            "per-instance width bin range some PDKs enforce (keyed on w as "
            'written; nf= does not widen it); ngspice may abort with "could '
            'not find a valid modelname". Use m= to parallel smaller-width '
            "instances (see issue #4976)"
        ),
        "instance": inst_name,
        "model": model_name,
        "w_um": w_um,
        "nf": nf_count,
    }


def bin_miss_diagnostic(miss: dict[str, Any]) -> dict[str, Any]:
    """Non-fatal ``model_bin_range_preflight`` entry from a library bin miss."""
    nb = miss["nearest_bin"]
    wmax = "inf" if nb["wmax_um"] is None else f"{nb['wmax_um']:g}"
    lmax = "inf" if nb["lmax_um"] is None else f"{nb['lmax_um']:g}"
    return {
        "severity": "warning",
        "code": "model_bin_range_preflight",
        "message": (
            f"preflight: instance '{miss['instance']}' ({miss['model']}) with "
            f"w={miss['w_um']:g}u l={miss['l_um']:g}u falls inside no bin of "
            "the model library; nearest bin is "
            f"w {nb['wmin_um']:g}..{wmax} um, l {nb['lmin_um']:g}..{lmax} um. "
            'ngspice may abort with "could not find a valid modelname" '
            "(advisory; does not prove a local run would differ, see issue #5138)"
        ),
        "instance": miss["instance"],
        "model": miss["model"],
        "w_um": miss["w_um"],
        "l_um": miss["l_um"],
        "nearest_bin": nb,
        "source": "model_library_bins",
    }


def _decks(
    points: Sequence[Any], models_lib: str | None
) -> list[tuple[tuple[str, str], ...]]:
    """Each distinct corner deck's ``(library, section)`` cards."""
    decks = []
    for point in points:
        sections = point.process_sections
        if sections is None:
            sections = [point.process] if point.process else []
            pairs = [(models_lib, section) for section in sections]
        else:
            pairs = [
                (point.section_lib(index, models_lib), section)
                for index, section in enumerate(sections)
            ]
        decks.append(tuple((path, section) for path, section in pairs if path))
    return [deck for deck in dict.fromkeys(decks) if deck]


def preflight_with_bins(
    netlist_path: str,
    models_lib: str | None,
    find_culprit: Callable[[str], Culprit | None],
    param_file: str | None = None,
    points: Sequence[Any] = (),
) -> dict[str, Any] | None:
    """Bin-aware preflight; falls back to the width heuristic. Never raises."""
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except (OSError, ValueError):
        return None
    try:
        miss = sim_model_bins.find_miss(
            text,
            sim_model_bins.parse_bins(
                models_lib,
                netlist_path,
                netlist_text=text,
                param_file=param_file,
                decks=_decks(points, models_lib),
            ),
        )
    except Exception:  # advisory only
        miss = None
    if miss is not None:
        return bin_miss_diagnostic(miss)
    culprit = find_culprit(text)
    return None if culprit is None else preflight_diagnostic(culprit)
