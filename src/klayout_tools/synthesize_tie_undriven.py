"""Tie cells of `klt synthesize`: the per-library table its ``hilomap`` pass
uses, and the opt-in ``request.synthesis.tie_undriven`` pass (issue #12094).

``setundef -zero`` rewrites ``x`` *constants*; a net the written netlist leaves
with no driver at all has none, so ``hilomap`` never reaches it and the
open-input scan reports it (``structural.undriven_nets``, exit 3). The opt-in
pass runs after Yosys, on the netlist it wrote: it ties the bits the physical scan
identifies unambiguously to the library's tie-low cell, adds those cells to the run's
own statistics, and lists every bit in the response. An input pin no
connection names (``structural.open_input_pins``) is not a net, so it is never
tied here.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .liberty_parse import LibertyParseError, parse_liberty
from .netlist_connectivity_tie import tie_undriven_nets
from .synthesize_abc import AbcMapping
from .synthesize_abc_stages import SynthesizeError
from .synthesize_genlib_checks import check_undriven_outputs
from .synthesize_x_scan import open_input_scan

#: Per-cell-library tie-high/tie-low cell for Yosys's ``hilomap`` pass,
#: as ``((hi_cell, hi_port), (lo_cell, lo_port))`` -- issue #854.
#:
#: **Why this exists.** Yosys's ``synth``/``abc`` passes leave constant
#: drivers as bare Verilog literals (``assign q[5] = 1'h0;``, ``.D(1'h1)``).
#: OpenSTA's Verilog reader materialises one net per constant *value* when
#: it reads such a netlist -- conventionally named ``zero_``/``one_`` -- and
#: OpenROAD types those nets ``GROUND``/``POWER``. TritonRoute then refuses
#: them outright: ``[ERROR DRT-0305] Net zero_ of signal type GROUND is not
#: routable by TritonRoute. Move to special nets.`` So *any* design needing
#: a constant tie (i.e. almost any real design -- the repo's own ``gcd.v``
#: happening not to need one is the exception) was unroutable by ``klt
#: place-and-route`` end to end. ``hilomap`` replaces each constant driver
#: with a real, routable standard-cell instance before the netlist ever
#: leaves this command, so no such net is ever created downstream.
#:
#: This mirrors ORFS, which runs the same pass at the same point in its own
#: synthesis script (``flow/scripts/synth.tcl``: ``splitnets`` ->
#: ``opt_clean -purge`` -> ``hilomap -singleton -hicell {*}$::env(TIEHI_CELL
#: _AND_PORT) -locell {*}$::env(TIELO_CELL_AND_PORT)``), and the values below
#: are that flow's own ``TIEHI_CELL_AND_PORT``/``TIELO_CELL_AND_PORT`` per
#: platform, each cross-checked against the installed liberty (read
#: 2026-08-12 from ``The-OpenROAD-Project/OpenROAD-flow-scripts`` @
#: ``master``; liberty checks run against a real volare install):
#:
#: - ``sky130_fd_sc_hd`` -> ``sky130_fd_sc_hd__conb_1``, ports ``HI``/``LO``.
#:   One cell drives both constants: the installed
#:   ``sky130_fd_sc_hd__tt_025C_1v80.lib`` gives ``conb_1`` exactly two
#:   non-power pins, ``HI`` with ``function : "1"`` and ``LO`` with
#:   ``function : "0"`` (everything else is a ``pg_pin``). Present as
#:   ``MACRO sky130_fd_sc_hd__conb_1`` / ``CLASS CORE`` in that library's own
#:   LEF, and not matched by ``synthesize._ABC_DONT_USE_GLOBS``.
#: - ``gf180mcu_fd_sc_mcu9t5v0`` -> two **distinct** cells,
#:   ``gf180mcu_fd_sc_mcu9t5v0__tieh`` port ``Z`` (``function : "1"``) and
#:   ``gf180mcu_fd_sc_mcu9t5v0__tiel`` port ``ZN`` (``function : "0"``),
#:   confirmed in the installed ``gf180mcu_fd_sc_mcu9t5v0__tt_025C_5v00.lib``.
#:   Deliberately **not** sky130's single dual-output shape carried over by
#:   analogy -- this library has no ``conb``-equivalent, and its own
#:   ``__filltie`` cell is a well-tie filler, not a logic constant driver.
#: - ``gf180mcu_fd_sc_mcu7t5v0`` (issue #2088) -> ``__tieh`` port ``Z``
#:   and ``__tiel`` port ``ZN``. ORFS's same platform config resolves
#:   these with ``TRACK_OPTION=7t``; its pinned 7t liberty cited above
#:   confirms both cells and their respective ``"1"``/``"0"`` functions.
#: - ``sg13g2_stdcell`` (issue #1784) and ``sg13cmos5l_stdcell`` (issue
#:   #11776) -> two distinct cells each, ``*_tiehi`` port ``L_HI`` and
#:   ``*_tielo`` port ``L_LO``, from the same ``config.tcl`` files and checked
#:   against the liberty (same docs section). Same shape as gf180mcu --
#:   neither library has a ``conb``-equivalent.
#: - ``asap7sc7p5t_rvt`` and ``asap7sc7p5t_28_R`` (issue #4273) -> two
#:   distinct cells, ``TIEHIx1_ASAP7_75t_R`` port ``H`` and
#:   ``TIELOx1_ASAP7_75t_R`` port ``L``. Both keys name the same RVT
#:   library: the first is its directory under a structurally discovered
#:   lambdapdk tree (``libs/asap7sc7p5t_rvt``, which
#:   :func:`~klayout_tools.pdk_cells.resolve_liberty_for_cell_library`
#:   joins onto ``libs_ref``), the second is the key ``klt-pdk.json``
#:   descriptors use for its liberty mapping (``docs/cli/pdk.md``).
#:   Checked 2026-10-27 against lambdapdk 0.2.17: in
#:   ``asap7sc7p5t_RVT_TT_merged.lib`` ``TIEHIx1_ASAP7_75t_R``'s only
#:   output is ``H`` (``function "1"``) and ``TIELOx1_ASAP7_75t_R``'s is
#:   ``L`` (``function "0"``); both are ``CLASS CORE`` in
#:   ``asap7sc7p5t_28_R.lef``. Same two-distinct-cells shape as gf180mcu.
#:
#: **Deviation from ORFS: no ``-singleton``.** ORFS collapses every constant
#: in the design onto one tie-hi and one tie-lo instance, then splits that
#: (potentially design-wide) fanout back out at floorplan time with
#: ``repair_tie_fanout``, which only ever *duplicates cells that already
#: exist* (``Resizer::repairTieFanout`` iterates
#: ``findCellInstances(tie_cell, …)``). ``klt place-and-route`` runs no such
#: step, so ``-singleton`` here would hand P&R a single net with every
#: constant load on it. Yosys's default -- one tie instance per constant bit
#: -- distributes that fanout at the only stage this flow can, and any
#: residual high-fanout tie net is still picked up by the ``place`` stage's
#: existing ``repair_design``.
#:
#: A ``cell_library`` with no entry gets **no** ``hilomap`` pass at all
#: (byte-identical script to before #854) rather than a guessed cell name --
#: ``synthesize_warnings`` discloses that both ``setundef``
#: and ``hilomap`` were skipped, so bare constants can remain unroutable.
TIE_CELLS: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    "sky130_fd_sc_hd": (
        ("sky130_fd_sc_hd__conb_1", "HI"),
        ("sky130_fd_sc_hd__conb_1", "LO"),
    ),
    "gf180mcu_fd_sc_mcu9t5v0": (
        ("gf180mcu_fd_sc_mcu9t5v0__tieh", "Z"),
        ("gf180mcu_fd_sc_mcu9t5v0__tiel", "ZN"),
    ),
    "gf180mcu_fd_sc_mcu7t5v0": (
        ("gf180mcu_fd_sc_mcu7t5v0__tieh", "Z"),
        ("gf180mcu_fd_sc_mcu7t5v0__tiel", "ZN"),
    ),
    "sg13g2_stdcell": (
        ("sg13g2_tiehi", "L_HI"),
        ("sg13g2_tielo", "L_LO"),
    ),
    "sg13cmos5l_stdcell": (
        ("sg13cmos5l_tiehi", "L_HI"),
        ("sg13cmos5l_tielo", "L_LO"),
    ),
    "asap7sc7p5t_rvt": (
        ("TIEHIx1_ASAP7_75t_R", "H"),
        ("TIELOx1_ASAP7_75t_R", "L"),
    ),
    "asap7sc7p5t_28_R": (
        ("TIEHIx1_ASAP7_75t_R", "H"),
        ("TIELOx1_ASAP7_75t_R", "L"),
    ),
}


def require_tie_cell(mapping: AbcMapping | None, cell_library: str) -> None:
    """Refuse ``synthesis.tie_undriven`` for a ``cell_library`` with no
    :data:`TIE_CELLS` entry (the generic target included), before any engine
    runs: there is no verified cell to tie with."""
    if mapping is None or mapping.tie_undriven is None or cell_library in TIE_CELLS:
        return
    raise SynthesizeError(
        "request.synthesis.tie_undriven needs a tie-low cell, and there is no "
        f"verified one for pdk.cell_library '{cell_library}' (libraries with "
        f"one: {', '.join(sorted(TIE_CELLS))})"
    )


def _tie_driver_area(liberty_path: str, cell: str, port: str) -> float | None:
    """The numeric ``area`` of the tie-low ``cell``, ``None`` when it gives
    none. Raises :class:`SynthesizeError` unless the liberty at
    ``liberty_path`` has that cell with an output ``port`` whose function is
    constant 0: :data:`TIE_CELLS` is keyed by library name alone, so the views
    this run resolved may not provide the driver."""
    try:
        cells = parse_liberty(liberty_path).children("cell")
    except (LibertyParseError, OSError, UnicodeDecodeError) as exc:
        raise SynthesizeError(
            f"request.synthesis.tie_undriven cannot verify the tie-low cell in "
            f"liberty '{liberty_path}': {exc}"
        ) from exc
    group = next((found for found in cells if found.args[:1] == [cell]), None)
    if group is None or not any(
        pin.args[:1] == [port]
        and pin.attributes.get("direction") == "output"
        and pin.attributes.get("function") == "0"
        for pin in group.children("pin")
    ):
        raise SynthesizeError(
            f"request.synthesis.tie_undriven needs cell '{cell}' with a constant-0 "
            f"output pin '{port}', and liberty '{liberty_path}' has no such driver"
        )
    try:
        return float(group.attributes["area"])
    except (KeyError, ValueError):
        return None


def _add_to_stats(
    stats: dict[str, Any],
    added: dict[str, int],
    hdl_toplevel: str,
    cell: str,
    area: float | None,
) -> None:
    """Count the added cells in ``stats`` (``synthesize._read_stats``'s block):
    the top-level totals and each module's row. Every figure the engine
    reported stays as it was apart from the added cells' own share; a cell
    with no liberty ``area`` adds none (``cells_without_area`` names it)."""
    total = added.get(hdl_toplevel, 0)
    by_type = dict(stats.get("num_cells_by_type") or {})
    by_type[cell] = by_type.get(cell, 0) + total
    stats["num_cells"] += total
    stats["num_cells_by_type"] = by_type
    if area is not None:
        stats["area"] = round(stats["area"] + total * area, 6)
    for row in stats.get("module_rows") or ():
        share = added.get(row["module"], 0)
        row["instance_count"] += share
        if area is not None and row["area_um2"] is not None:
            row["area_um2"] = round(row["area_um2"] + share * area, 6)


def tie_netlist(
    mapping: AbcMapping | None,
    *,
    netlist_path: str,
    stats: dict[str, Any],
    cell_library: str,
    liberty_path: str,
    macros: Sequence[dict[str, Any]],
    hdl_toplevel: str,
) -> dict[str, Any]:
    """The ``synthesis.tie_undriven`` pass over one mapping's netlist. ``{}``
    when the request did not opt in: nothing is read or written. Otherwise
    rewrites ``netlist_path`` and updates ``stats`` in place when the scan
    finds undriven bits it can identify, and returns ``{"tied_undriven":
    {"cell", "port", "bits"}}`` -- ``bits`` empty when nothing was tied.
    Raises before writing when the liberty lacks the tie-low driver, or when
    a genlib mapping left a design output undriven."""
    if mapping is None or mapping.tie_undriven is None:
        return {}
    cell, port = TIE_CELLS[cell_library][1]
    scan = open_input_scan(netlist_path, liberty_path, macros, hdl_toplevel)
    # Issue #11964's genlib failure is judged before tying: an output the module
    # also reads is an undriven net too, and a tie would hide the lost driver.
    check_undriven_outputs(
        mapping.genlib_report, scan["undriven_outputs"], SynthesizeError
    )
    tied: list[dict[str, Any]] = []
    if scan["undriven_nets"]:
        try:
            with open(netlist_path, encoding="utf-8", errors="surrogateescape") as src:
                text = src.read()
            text, tied, added = tie_undriven_nets(
                text, scan["undriven_nets"], cell=cell, port=port
            )
            if tied:
                area = _tie_driver_area(liberty_path, cell, port)
                with open(
                    netlist_path, "w", encoding="utf-8", errors="surrogateescape"
                ) as out:
                    out.write(text)
                _add_to_stats(stats, added, hdl_toplevel, cell, area)
        except OSError as exc:
            raise SynthesizeError(
                f"could not tie the undriven nets of '{netlist_path}': {exc}"
            ) from exc
    return {"tied_undriven": {"cell": cell, "port": port, "bits": tied}}


__all__ = ["TIE_CELLS", "require_tie_cell", "tie_netlist"]
