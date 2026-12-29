"""`post_route_spef` also abstracts the platform's standard cells (issue #9324).

Abstracting only `request.macros` (issue #9312) left the pass's `klt extract
--parasitics` sitting in `device_extraction` for 44 minutes on a 120-cell top
with one SRAM. This pass never wants cell-internal parasitics, so it now hands
`run_extract` every `MACRO` the platform's own cell LEF declares as an
abstract-cell pattern too, with that LEF as the pin source -- always on, no
request knob. (It is not what makes that pass quick: the stage the stall sits
in is the parasitics computation over the routing metal an abstracted cell
keeps, about 20 s of device recognition either way -- see
`docs/cli/place-and-route.md`, "Hard macro with `post_route_spef`".)

Four tiers:

- **`abstract_cell_kwargs` itself**: the library's `MACRO`s follow the macros'
  patterns, their LEF follows the macros' LEFs, and a cell LEF that declares
  no `MACRO` adds nothing (neither a pattern nor a LEF path, which `run_extract`
  would otherwise refuse). On a FinFET deck it abstracts nothing at all
  (issue #10309).
- **Stubbed `run_extract`** through `run_place_and_route`: the resolved
  `cell_lef` reaches the extraction, with and without `request.macros`.
- **Real `run_extract`** on the macro fixture of
  `tests/test_place_and_route_spef_macro_extraction.py`: the inverter beside
  the macro is abstracted too, and the top-level nets' `*D_NET`/`*CONN`
  content is the same as it is with the inverter flat; a library cell with
  neither pin source fails the pass by name instead of being left flat.

The FinFET deck's own real-extractor lane, where none of this abstraction
applies, is `tests/test_place_and_route_spef_finfet.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools import extract as extract_module
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools._openroad_engine import write_sdf_line
from klayout_tools.extract_finfet import is_finfet_deck_name
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_spef_macros import abstract_cell_kwargs
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)
from test_place_and_route_spef_macro import _write_macro_lef_with_ports
from test_place_and_route_spef_macro_extraction import (
    _FIXTURE_DEF,
    _assert_macro_pins_in_spef,
    _make_routed_macro_layout,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_INVERTER = "sky130_fd_sc_hd__inv_1"
_FILLER = "sky130_fd_sc_hd__fill_1"
_INVERTER_PINS = {"A": (0.85, 1.35, 1.15, 1.65), "Y": (1.6, 0.2, 2.0, 0.8)}
_FILLER_PINS = {"VPWR": (0.0, 2.6, 0.65, 2.8), "VGND": (0.0, 0.1, 0.65, 0.3)}


def _write_library_lef(path: Path, cells: dict[str, dict]) -> Path:
    """A merged-library-shaped LEF: one ``MACRO`` per standard cell, every
    pin a ``li1`` ``PORT`` ``RECT`` in macro-local micrometres."""
    blocks = "".join(
        f"MACRO {name}\n"
        "  CLASS CORE ;\n"
        "  ORIGIN 0.000 0.000 ;\n"
        "  SIZE 1.380 BY 2.720 ;\n"
        + "".join(
            f"  PIN {pin}\n"
            "    DIRECTION INOUT ;\n"
            "    PORT\n"
            "      LAYER li1 ;\n"
            f"      RECT {x0} {y0} {x1} {y1} ;\n"
            "    END\n"
            f"  END {pin}\n"
            for pin, (x0, y0, x1, y1) in pins.items()
        )
        + f"END {name}\n"
        for name, pins in cells.items()
    )
    path.write_text("VERSION 5.7 ;\n" + blocks + "END LIBRARY\n", encoding="utf-8")
    return path


def _macro(lef_path: Path) -> dict:
    return {"cell_name": "macro_block", "lef": str(lef_path)}


def test_abstract_cell_kwargs_adds_every_library_macro_after_the_macros(tmp_path):
    """Issue #9324: with the platform's cell LEF, every ``MACRO`` it declares
    follows the macros' patterns -- in LEF order, each escaped as the literal
    a cell name is -- and the LEF itself follows the macros' LEFs, so a macro
    whose master a library LEF also declares keeps its own LEF's pins."""
    macro_lef = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef", "macro_block", {"A": (0.2, 0.2, 0.8, 0.8)}
    )
    library_lef = _write_library_lef(
        tmp_path / "library.lef",
        {_INVERTER: _INVERTER_PINS, "sky130_fd_sc_hd__bank[0]": _FILLER_PINS},
    )

    kwargs = abstract_cell_kwargs([_macro(macro_lef)], cell_lef=str(library_lef))

    assert kwargs["abstract_cell_patterns"] == (
        "macro_block",
        _INVERTER,
        "sky130_fd_sc_hd__bank[[]0]",
    )
    assert kwargs["abstract_cell_lef_paths"] == (str(macro_lef), str(library_lef))


def test_abstract_cell_kwargs_leaves_a_cell_lef_with_no_macro_out(tmp_path):
    """A cell LEF that declares no ``MACRO`` contributes nothing at all:
    `run_extract` refuses a `--abstract-cell-lef` without `--abstract-cells`,
    so an empty library must not leave a lone LEF path behind. Without
    `cell_lef` the result is exactly the pre-#9324 one."""
    empty_lef = tmp_path / "empty.lef"
    empty_lef.write_text("VERSION 5.7 ;\nEND LIBRARY\n", encoding="utf-8")
    macro_lef = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef", "macro_block", {"A": (0.2, 0.2, 0.8, 0.8)}
    )

    assert abstract_cell_kwargs([], cell_lef=str(empty_lef)) == {
        "abstract_cell_patterns": (),
        "abstract_cell_lef_paths": (),
    }
    expected = {
        "abstract_cell_patterns": ("macro_block",),
        "abstract_cell_lef_paths": (str(macro_lef),),
    }
    assert (
        abstract_cell_kwargs([_macro(macro_lef)], cell_lef=str(empty_lef)) == expected
    )
    assert abstract_cell_kwargs([_macro(macro_lef)]) == expected


_FLAT = {"abstract_cell_patterns": (), "abstract_cell_lef_paths": ()}


def test_abstract_cell_kwargs_abstracts_nothing_on_a_finfet_deck(tmp_path):
    """Issue #10309: `klt extract` refuses `--abstract-cells` and
    `--abstract-cell-lef` outright on a FinFET deck, before it looks at the
    layout, so the pass hands it neither -- not the macros' patterns, not the
    library's, no LEF -- nor, with no macro LEF left a pin source, a PDK. With
    a macro and a cell LEF both resolvable on a planar deck, `asap7` gets the
    empty abstraction the pass ran before #9312 and #9324, whichever of the
    three inputs is present."""
    macro_lef = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef", "macro_block", {"A": (0.2, 0.2, 0.8, 0.8)}
    )
    library_lef = _write_library_lef(
        tmp_path / "library.lef", {_INVERTER: _INVERTER_PINS, _FILLER: _FILLER_PINS}
    )
    pdk_info = {"variant": "asap7A", "root": str(tmp_path / "nowhere")}
    assert is_finfet_deck_name("asap7")

    assert (
        abstract_cell_kwargs(
            [_macro(macro_lef)],
            deck_name="asap7",
            pdk_info=pdk_info,
            cell_lef=str(library_lef),
        )
        == _FLAT
    )
    assert (
        abstract_cell_kwargs([], deck_name="asap7", cell_lef=str(library_lef)) == _FLAT
    )
    assert (
        abstract_cell_kwargs([_macro(macro_lef)], deck_name="asap7", pdk_info=pdk_info)
        == _FLAT
    )
    assert abstract_cell_kwargs([_macro(macro_lef)], deck_name="asap7") == _FLAT


def _run_stubbed_spef_route(tmp_path, monkeypatch, library_lef, **request_overrides):
    """The stubbed-`run_extract` route of `tests/test_place_and_route_spef_macro.py`
    with the fake PDK install's cell LEF replaced by ``library_lef`` first.
    Returns the pass's single `run_extract` call and the install's cell LEF
    path."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    request_path = _setup_success_env(
        tmp_path, monkeypatch, post_route_spef=True, **request_overrides
    )
    cell_lef = (
        tmp_path / "install" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "lef"
    ).joinpath("sky130_fd_sc_hd.lef")
    cell_lef.write_text(library_lef, encoding="utf-8")
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)

    run_place_and_route(request_path)

    assert len(extract_calls) == 1
    return extract_calls[0], cell_lef


def test_post_route_spef_forwards_the_resolved_cell_lef_and_its_macros(
    tmp_path, monkeypatch
):
    """Through the flow: the pass's extraction receives the resolved cell LEF
    as the last abstract-cell LEF and every `MACRO` it declares as patterns
    after the macros' own -- with no `request.macros` at all, the library's
    cells are the whole abstraction."""
    library = _write_library_lef(
        tmp_path / "library.lef", {_INVERTER: _INVERTER_PINS, _FILLER: _FILLER_PINS}
    ).read_text()

    call, cell_lef = _run_stubbed_spef_route(tmp_path / "plain", monkeypatch, library)

    assert call["abstract_cell_patterns"] == (_INVERTER, _FILLER)
    assert call["abstract_cell_lef_paths"] == (str(cell_lef),)
    assert "pdk_variant" not in call
    assert "pdk_root" not in call

    with_macro = tmp_path / "with_macro"
    with_macro.mkdir()
    macro_lef = _write_macro_lef_with_ports(
        with_macro / "macro_block.lef", "macro_block", {"A": (0.2, 0.2, 0.8, 0.8)}
    )
    call, cell_lef = _run_stubbed_spef_route(
        with_macro,
        monkeypatch,
        library,
        macros=[
            {"instance": "u_macro", "lef": "macro_block.lef", "x_um": 12.5, "y_um": 3.0}
        ],
    )

    assert call["abstract_cell_patterns"] == ("macro_block", _INVERTER, _FILLER)
    assert call["abstract_cell_lef_paths"] == (str(macro_lef), str(cell_lef))
    assert call["pdk_variant"] == "sky130A"
    assert call["pdk_root"] == str(with_macro / "install")


def _spef_connections(spef_text: str) -> dict[str, list[str]]:
    """``{<net>: [*CONN lines in order]}`` for every ``*D_NET`` block."""
    blocks = re.findall(r"\*D_NET (\S+) (.*?)\*END", spef_text, flags=re.S)
    return {
        net: [line for line in body.splitlines() if line.startswith(("*P ", "*I "))]
        for net, body in blocks
    }


def _run_real_spef_pass(tmp_path, monkeypatch, *, cell_lef: Path | None, labelled=True):
    """`_post_route_spef_metrics` over the macro fixture with the **real**
    `run_extract` (recorded, not stubbed) and the given cell LEF; only the
    OpenSTA session is stubbed. ``labelled=False`` strips the inverter's pin
    labels, so the LEF is its only pin source."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    gds_path = tmp_path / "TOP.gds"
    layout = _make_routed_macro_layout()
    if not labelled:
        layout.cell(_INVERTER).shapes(layout.layer(67, 5)).clear()
    layout.write(str(gds_path))
    lef_path = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef",
        "macro_block",
        {"A": (0.2, 0.2, 0.8, 0.8), "Y": (3.2, 3.2, 3.8, 3.8)},
    )
    def_path = tmp_path / "TOP.def"
    def_path.write_text(_FIXTURE_DEF, encoding="utf-8")

    extractions = []
    real_run_extract = extract_module.run_extract

    def recording_run_extract(path, deck_name, **kwargs):
        result = real_run_extract(path, deck_name, **kwargs)
        extractions.append((kwargs, result))
        return result

    monkeypatch.setattr(extract_module, "run_extract", recording_run_extract)
    _stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=True)
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    spef_sta = pnr_sta._post_route_spef_metrics(
        output_dir=str(output_dir),
        hdl_toplevel="TOP",
        gds_path=str(gds_path),
        def_path=str(def_path),
        cell_library="sky130_fd_sc_hd",
        liberty_path=str(tmp_path / "sky130_fd_sc_hd__tt_025C_1v80.lib"),
        clocks=ClockConstraints(port="clk", period_ns=1.1),
        checkpoint_in=str(tmp_path / "TOP_route.odb"),
        write_sdf=True,
        macros=[_macro(lef_path)],
        cell_lef=None if cell_lef is None else str(cell_lef),
    )

    ((kwargs, extraction),) = extractions
    spef_text = Path(spef_sta["spef_path"]).read_text(encoding="utf-8")
    return kwargs, extraction, spef_sta, spef_text


def test_post_route_spef_abstracts_the_standard_cells_and_keeps_the_top_level_nets(
    tmp_path, monkeypatch
):
    """Issue #9324 on the small fixture: the inverter beside the macro is
    abstracted too (no device is left to recognise), and the top-level nets'
    `*D_NET` blocks and their `*CONN` entries are exactly what they are with
    the inverter flat -- the entries come from the routed DEF's `NETS`
    section, not from the abstraction. A library `MACRO` the design does not
    instantiate is not reported. The SDF is still written by the session that
    reads this SPEF."""
    library_lef = _write_library_lef(
        tmp_path / "library.lef", {_INVERTER: _INVERTER_PINS, _FILLER: _FILLER_PINS}
    )

    kwargs, extraction, spef_sta, spef_text = _run_real_spef_pass(
        tmp_path / "abstracted", monkeypatch, cell_lef=library_lef
    )
    _flat_kwargs, flat, _flat_sta, flat_spef = _run_real_spef_pass(
        tmp_path / "flat", monkeypatch, cell_lef=None
    )

    assert kwargs["abstract_cell_patterns"] == ("macro_block", _INVERTER, _FILLER)
    assert kwargs["abstract_cell_lef_paths"][-1] == str(library_lef)
    assert [cell["cell"] for cell in extraction["abstracted_cells"]] == [
        "macro_block",
        _INVERTER,
    ]
    assert extraction["device_count"] == 0
    assert flat["device_count"] == 2

    assert _spef_connections(spef_text) == _spef_connections(flat_spef)
    assert list(_spef_connections(spef_text)) == ["in_a", "net_y", "out"]
    _assert_macro_pins_in_spef(spef_text)
    assert Path(spef_sta["sdf_path"]).is_file()
    script = (tmp_path / "abstracted" / "out" / "pnr_TOP_route_spef.tcl").read_text(
        encoding="utf-8"
    )
    lines = script.splitlines()
    read_spef = lines.index(f"read_spef {spef_sta['spef_path']}")
    marker, write = lines[read_spef + 1 : read_spef + 3]
    assert marker.startswith("catch {close [open ")  # #11743
    assert marker.endswith("/started w]}")
    assert write == write_sdf_line(spef_sta["sdf_path"])


def test_post_route_spef_fails_by_name_for_a_library_cell_with_no_resolvable_pins(
    tmp_path, monkeypatch
):
    """A library cell `klt extract` can resolve no pin for -- no `PORT` box
    in its LEF `MACRO` and no label on its own GDS cell -- is not quietly
    extracted flat (its internal devices would be back in a SPEF that is
    meant to carry none, with nothing to say so): the `post_route_spef` pass
    fails, naming itself and the cell, and writes no SPEF."""
    pathed_lef = _write_macro_lef_with_ports(
        tmp_path / "library.lef", _INVERTER, _INVERTER_PINS, shape="PATH"
    )

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _run_real_spef_pass(tmp_path, monkeypatch, cell_lef=pathed_lef, labelled=False)

    message = str(excinfo.value)
    assert "request.post_route_spef" in message
    assert f"matched cell type '{_INVERTER}'" in message
    assert not (tmp_path / "out" / "TOP_route.spef").exists()
