"""Report-level ``klt sim`` warnings read statically from the model libraries a
run's decks pull in: the frozen ``*_stat`` draws
(:mod:`klayout_tools.sim_mc_frozen_stat`, issue #9655) and, here, the
off-centre resistor mismatch model (issue #11914).

IHP-Open-PDK v0.3.0's ``resistors_mod_mismatch.lib`` sets ``sw_mman=1`` on each
``r3_cmc`` element and draws its sigma counts as
``nsmm_rsh='gauss(1, 1, (mm_ok != 1 ? 0 : 1))'`` (likewise ``nsmm_w`` and
``nsmm_l``). The mean of that draw is ``1``, not ``0``, so ``rsil``/``rppd``/
``rhigh`` are centred one sigma away from the nominal ``res_<corner>`` value: a
gated ``mm_ok=0`` instance sits exactly there, a randomised one is distributed
around it. The model is upstream's: it is read, never patched. IHP-Open-PDK
v.0.4.0 keeps the section names and draws ``agauss(0, 1, ...)``, so the check
reads the model text, not the section name or a PDK version.

Only regions a ``res_*_mismatch`` section or the request's own netlist and
parameter file put in the deck are read, whether or not the run has a
``monte_carlo`` block. No other section is walked, so a run selecting none pays
for no library.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from . import sim_mc_frozen_stat, sim_mismatch_declarations
from .sim_include_expand import MAX_FILES, Card, DeckExpansion
from .sim_include_reader import ClosureReader
from .sim_model_paths import resolve_lib_ref

#: ``diagnostics[].code`` for a run reading a resistor mismatch model whose
#: draws are not centred on the nominal value (issue #11914).
RES_OFFSET_CODE = "res_mismatch_offset"

#: The codes this module's :func:`warnings_for` can emit.
CODES = (sim_mc_frozen_stat.FROZEN_STAT_CODE, RES_OFFSET_CODE)

_RES_MISMATCH_SECTION_RE = re.compile(r"res_\w*_mismatch", re.IGNORECASE)
#: An ``r3_cmc`` sigma count drawn by ``gauss``/``agauss``: the parameter and
#: the draw's first argument, which is the mean of either function.
_SIGMA_DRAW_RE = re.compile(
    r"\b(nsmm_(?:rsh|w|l))\s*=\s*['{]?\s*a?gauss\s*\(\s*([^,()]+?)\s*,",
    re.IGNORECASE,
)
#: ``sw_mman``, the ``r3_cmc`` switch that applies the sigma counts.
_SWITCH_RE = re.compile(r"\bsw_mman\s*=\s*['{]?\s*([^\s'{}]+)", re.IGNORECASE)


@dataclass(frozen=True)
class OffsetElement:
    """One element line whose sigma counts are drawn off centre."""

    #: Absolute, as the library walk resolved it; never reported as such.
    path: str
    #: 1-based physical line the element starts on.
    line: int
    #: The ``.subckt`` holding the element, or ``None`` outside one.
    subckt: str | None
    terms: tuple[str, ...]
    #: The draws' mean, in sigma.
    mean: float


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def offset_draws(code: str) -> list[tuple[str, float]]:
    """``(parameter, mean)`` for each sigma count one logical line draws around
    a non-zero mean while applying it. ``code`` is comment-free. A line with no
    ``sw_mman``, or a literal ``sw_mman=0``, applies none; a mean that is not a
    plain number cannot be judged and is left out."""
    switch = _SWITCH_RE.search(code)
    if switch is None or _number(switch.group(1)) == 0:
        return []
    draws = []
    for name, text in _SIGMA_DRAW_RE.findall(code):
        mean = _number(text)
        if mean:
            draws.append((name.lower(), mean))
    return draws


def _offset_elements(cards: Iterable[Card]) -> Iterator[OffsetElement]:
    subckts: list[str] = []
    for card in cards:
        code = card.code.strip()
        if card.kind == "section" or not card.raw or code.startswith("*"):
            continue
        tokens = code.split()
        keyword = tokens[0].lower() if tokens else ""
        if keyword == ".subckt" and len(tokens) > 1:
            subckts.append(tokens[1])
        elif keyword == ".ends" and subckts:
            subckts.pop()
        elif draws := offset_draws(code):
            yield OffsetElement(
                card.path,
                card.first + 1,
                subckts[-1] if subckts else None,
                tuple(name for name, _mean in draws),
                draws[0][1],
            )


def _without_other_sections(cards: list[Card] | None) -> list[Card]:
    """``cards`` minus their ``.lib`` cards naming anything but a resistor
    mismatch section, so those libraries are never walked."""
    return [
        card
        for card in cards or []
        if card.kind != "lib" or _RES_MISMATCH_SECTION_RE.fullmatch(card.section)
    ]


def scan_resistor_offsets(
    points: list[Any],
    models_lib_ref: str | None,
    resolve: Callable[[str | None], str | None],
    param_file_ref: str | None = None,
    netlist_path: str | None = None,
) -> tuple[OffsetElement, ...]:
    """Every off-centre element the decks of ``points`` read, each once. The
    arguments are :func:`klayout_tools.sim_mc_frozen_stat.scan`'s; a file this
    host cannot read contributes nothing."""
    found: dict[OffsetElement, None] = {}
    param_file = resolve(param_file_ref)
    for sections in sim_mismatch_declarations.corner_sections(
        points, resolve(models_lib_ref), resolve
    ) or [[]]:
        walk = DeckExpansion(
            ClosureReader(expand_variables=True), max_files=2 * MAX_FILES
        )
        param, netlist = walk.deck_reads(param_file, netlist_path)
        regions = [
            walk.body_cards(_without_other_sections(param)),
            walk.body_cards(_without_other_sections(netlist)),
        ]
        regions += [
            walk.section(path, name)
            for path, name in sections
            if _RES_MISMATCH_SECTION_RE.fullmatch(name)
        ]
        for cards in regions:
            found.update(dict.fromkeys(_offset_elements(cards)))
    return tuple(found)


def _offset_message(rows: list[dict[str, Any]]) -> str:
    subckts = dict.fromkeys(row["subckt"] for row in rows if row["subckt"])
    where = "/".join(subckts) or "resistor"
    return (
        f"the resistor mismatch model this run reads draws the {where} nsmm_* "
        f"sigma counts around {rows[0]['mean']:g}, not 0, so those resistors are "
        f"centred {rows[0]['mean']:g} sigma of rsh, w and l away from the "
        "nominal res_<corner> value: an instance with mm_ok=0 (including one "
        "monte_carlo.instances switched off) sits at that offset and a "
        "randomised one is distributed around it, so a delta against a nominal "
        "run is biased. The model is the PDK's and is not patched; "
        "IHP-Open-PDK v.0.4.0 draws these terms around 0."
    )


def resistor_offset_diagnostic(
    elements: Iterable[OffsetElement], *, pdk_root: str | None, repo_root: Any
) -> dict[str, Any] | None:
    """The :data:`RES_OFFSET_CODE` warning over ``elements``, or ``None`` when
    there is none. ``elements[]`` rows name no host directory."""
    rows = [
        {
            "file": sim_mc_frozen_stat.reference(
                element.path, pdk_root=pdk_root, repo_root=repo_root
            ),
            "line": element.line,
            "subckt": element.subckt,
            "terms": list(element.terms),
            "mean": element.mean,
        }
        for element in elements
    ]
    if not rows:
        return None
    return {
        "code": RES_OFFSET_CODE,
        "severity": "warning",
        "message": _offset_message(rows),
        "elements": rows,
    }


def warnings_for(
    request: dict[str, Any],
    request_dir: str,
    corner_points: list[Any],
    pdk: dict[str, Any] | None,
    repo_root: Any,
    netlist_path: str | None = None,
) -> list[dict[str, Any]]:
    """Every model-library warning one ``klt sim`` request earns, in
    :data:`CODES` order."""
    found = sim_mc_frozen_stat.warnings_for(
        request, request_dir, corner_points, pdk, repo_root, netlist_path
    )
    points, lib_ref, resolve, param_file = sim_mismatch_declarations.gate_context(
        request.get("models") or {}, request_dir, corner_points, resolve_lib_ref
    )
    offset = resistor_offset_diagnostic(
        scan_resistor_offsets(points, lib_ref, resolve, param_file, netlist_path),
        pdk_root=pdk["root"] if pdk else None,
        repo_root=repo_root,
    )
    return [*found, offset] if offset else found
