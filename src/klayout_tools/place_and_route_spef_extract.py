"""The extraction half of ``request.post_route_spef``: ``klt extract
--parasitics`` on the merged GDS, or OpenRCX on the routed DEF (issue #12654),
writing the SPEF the timing session reads.

A pass of the post-route log of its own (issue #11743): on a large block it
runs for a long time, much of it in calls that print nothing, so it is named
before it starts and its extraction stages are narrated.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .place_and_route_base import (
    PlaceAndRouteError,
    _require_extract_deck_for_cell_library,
)
from .place_and_route_post_route import post_route_step
from .place_and_route_spef_macros import abstract_cell_kwargs
from .place_and_route_spef_openrcx import OpenRcxPass


def write_routed_spef(
    openrcx: OpenRcxPass | None,
    engine_logs: list[dict[str, Any]] | None,
    gds_path: str,
    cell_library: str,
    library: dict[str, Any] | None,
    *,
    def_path: str,
    spef_path: str,
    **klt_extract: Any,
) -> tuple[list[str], dict[str, Any]]:
    """Write the routed design's SPEF to ``spef_path`` with the request's one
    engine: OpenRCX when ``openrcx`` is given, else :func:`extract_routed_spef`
    with ``klt_extract``. Returns the net names the SPEF declares and the
    fields the engine adds to ``spef_sta`` (none for ``klt extract``)."""
    if openrcx is not None:
        return openrcx.extract(
            def_path=def_path, spef_path=spef_path, engine_logs=engine_logs
        )
    extraction = extract_routed_spef(
        gds_path,
        _require_extract_deck_for_cell_library(cell_library, library),
        def_path=def_path,
        spef_path=spef_path,
        **klt_extract,
    )
    return sorted({entry["net"] for entry in extraction["parasitics"]["nets"]}), {}


@post_route_step("spef_extraction")
def extract_routed_spef(
    gds_path: str,
    extract_deck: str,
    *,
    def_path: str,
    top: str,
    spice_path: str,
    spef_path: str,
    declared_pins_of: Callable[[str], frozenset[str] | None],
    macros: Sequence[Mapping[str, Any]] | None,
    pdk_info: Mapping[str, Any] | None,
    cell_lef: str | None,
    io_lefs: tuple[str, ...] = (),
) -> dict[str, Any]:
    """``run_extract``'s report for the routed ``gds_path``, with the SPEF at
    ``spef_path``. Each argument is explained in
    :func:`~klayout_tools.place_and_route_sta._post_route_spef_metrics`,
    whose ``_def_pin_net_names`` is ``declared_pins_of``.

    ``abstract_cell_kwargs`` abstracts macros with resolvable pins (#9312) and
    the core and I/O library cells (#9324, #12387). Macro and I/O LEF pins use
    the resolved PDK (#9323). FinFET decks extract flat (#10309)."""
    # Local import (mirrors `_merge_def_to_gds`'s own local `klayout.db`
    # import): keeps `extract.py`'s own (heavier) import cost out of every
    # `place_and_route.py` import that never exercises this opt-in path.
    from .extract import ExtractError, def_net_instance_pins, run_extract

    # Issue #961: the DEF's own `PINS` section is the ground truth for real ports
    # (`None` = no parseable `PINS`, so no `declared_pins` restriction is passed), and
    # its `NETS` section names each net's real `(instance, pin)` connections (`{}` =
    # no parseable `NETS`, never `None`).
    declared_pins = declared_pins_of(def_path)
    net_instance_pins = def_net_instance_pins(def_path)
    abstract = abstract_cell_kwargs(
        macros, gds_path, extract_deck, pdk_info, cell_lef=cell_lef, io_lefs=io_lefs
    )
    try:
        return run_extract(
            gds_path,
            extract_deck,
            output=spice_path,
            top=top,
            parasitics=True,
            spef_output=spef_path,
            # Issue #951: name every routed net from the DEF net name KLayout's LEF/DEF
            # reader left on its geometry (GDS shape property 1) when
            # `_merge_def_to_gds` produced this GDS, rather than from text labels --
            # which the merge only emits for top-level pins. This is what makes the
            # SPEF's `*D_NET` names the same strings the OpenSTA session has
            # linked, and so what makes `read_spef` annotate anything at all.
            def_net_names=True,
            # Issue #961: restrict the promoted-pin set (and so the written SPEF's
            # `*PORTS`/`*P` entries) to the DEF's own declared ports. `None` is
            # `run_extract`'s own "no restriction" default, i.e. exactly the
            # pre-#961 behaviour.
            declared_pins=declared_pins,
            # Issue #961: real cell-instance `*CONN`/`*RES` correlation.
            def_net_connections=net_instance_pins,
            # Issue #11743: the extraction's own stage lines, on stderr.
            progress=True,
            **abstract,
        )
    except ExtractError as exc:
        raise PlaceAndRouteError(
            f"request.post_route_spef: klt extract --parasitics failed on "
            f"the routed GDS '{gds_path}': {exc}"
        ) from exc
