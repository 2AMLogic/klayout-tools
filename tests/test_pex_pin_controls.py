"""``klt pex``'s three pin-promotion controls (issue #9556) at the library
level: ``--top-cell-pins``, ``--def-pins`` and ``--pin-source-cells``.

``klt pex`` forwarded ``--pins``/``--rename-declared-pins``/``--tie-declared-pins``
to the DUT extraction but none of the three controls that decide *which net a
promoted pin is*. A block composed with ``klt gen-compose`` -- port labels in a
sub-cell, placed macros carrying colliding labels of their own -- therefore got
an over-promoted ``.SUBCKT`` and a ``pin_count_mismatch`` on every ``delta[]``
row, with no way to reach the control that fixes it.

``run_sim`` is monkeypatched throughout, so every test here runs without
ngspice; the extractions are real. The composed-block layouts are
``tests/test_extract.py``'s own issue #1513 fixtures, so a control's meaning is
pinned against the same geometry ``klt extract``'s tests pin it on. The CLI
surface, the dry run and the runset-engine refusals live in
``tests/test_pex_pin_controls_cli.py`` (file-size ratchet).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.extract import run_extract
from klayout_tools.pex import _subckt_interfaces, run_pex
from klayout_tools.pex_runset import DEFAULT_EXTRACT_OPTIONS
from test_extract import (
    _make_gen_compose_style_layout,
    _make_pin_source_cells_ambiguity_layout,
)
from test_pex import _install_two_call_fake_run_sim, _write_gds, _write_request
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request

#: The parasitics-free ``run_extract`` options the ``--device-only-leg``
#: extraction serves (issue #3298): the nine it always did plus the three
#: pin-promotion controls (issue #9556), so that leg declares the interface
#: the parasitic one does, plus the coefficient file (issue #11236) -- with
#: no ``--deck`` it is that leg's only source of layers. Pinned by name -- a
#: control added to the bundle but not here would leave the third leg
#: over-promoted.
DEVICE_ONLY_KEYS = {
    "top",
    "pdk_variant",
    "pdk_root",
    "deck_options",
    "declared_pins",
    "rename_declared_pins",
    "tie_declared_pins",
    "top_cell_pins_only",
    "def_pins",
    "pin_source_cells",
    "label_layers",
    "device_models",
    "parasitics_file",
}

#: The three ``extraction` echo fields, one per control.
_ECHO_FIELDS = {"top_cell_pins", "def_pins", "pin_source_cells"}


@pytest.fixture
def composed_block(tmp_path):
    """The issue #9556 shape: ``tests/test_extract.py``'s two-macro layout
    whose two gate nets both carry a ``CLK`` label component, only one of
    which (``A|CLK``, its ``CLK`` drawn in the ``route`` cell) is the real
    port -- the other (``B|CLK``) is a macro's own internal label that
    happens to spell a port name. The schematic DUT declares that ONE port.

    Returns ``(layout_path, request_path)``.
    """
    layout = _write_gds(_make_pin_source_cells_ambiguity_layout(), tmp_path / "top.gds")
    dut = tmp_path / "dut.spice"
    dut.write_text(".SUBCKT TOP CLK\nR1 CLK 0 289.2\n.ENDS TOP\n")
    testbench = tmp_path / "tb.spice"
    testbench.write_text(
        f'.include "{dut}"\n.model res_generic_po r\nVdd CLK 0 DC 1.8\nXtop CLK TOP\n'
    )
    return layout, str(_write_request(tmp_path / "request.json", testbench, node="CLK"))


def _pins(path: str) -> dict[str, list[str]]:
    """The ``.SUBCKT`` pin lists of the netlist at ``path``, by lowercased
    subcircuit name."""
    return {
        name: pins
        for name, (_as_written, pins) in _subckt_interfaces(
            Path(path).read_text()
        ).items()
    }


def _run(tmp_path, inputs, name: str, **kwargs):
    """One ``run_pex`` on ``inputs`` writing ``<name>.spice``, in its own
    artifacts directory; returns ``(report, netlist_path)``."""
    netlist = str(tmp_path / f"{name}.spice")
    report = run_pex(
        inputs[0],
        [inputs[1]],
        "sky130",
        output=netlist,
        artifacts_dir=str(tmp_path / f"art-{name}"),
        **kwargs,
    )
    return report, netlist


# --------------------------------------------------------------------------- #
# Forwarding: the control reaches the DUT extraction, with klt extract's meaning
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "controls",
    [
        {"top_cell_pins_only": True},
        {"def_pins": frozenset({"CLK"}), "rename_declared_pins": True},
        {"declared_pins": frozenset({"CLK"}), "pin_source_cells": frozenset({"route"})},
        # An unknown cell name is not an error on `klt extract`: nothing is
        # reached from it, so every promoted pin is demoted. `klt pex` forwards
        # it verbatim and reports the same finding.
        {"pin_source_cells": frozenset({"no_such_cell"})},
    ],
    ids=["top-cell-pins", "def-pins", "pin-source-cells", "unknown-cell"],
)
def test_the_written_subckt_is_klt_extract_s_own(
    tmp_path, composed_block, monkeypatch, controls
):
    """Same syntax and semantics as `klt extract`: for each control the
    `.SUBCKT` `klt pex` writes is the one `klt extract --parasitics` writes
    with the same argument."""
    _install_two_call_fake_run_sim(monkeypatch)
    standalone = str(tmp_path / "extract.spice")
    run_extract(
        composed_block[0], "sky130", output=standalone, parasitics=True, **controls
    )

    _report, netlist = _run(tmp_path, composed_block, "pex", **controls)

    assert _pins(netlist) == _pins(standalone)


def test_run_pex_passes_the_three_controls_to_the_dut_extraction(
    tmp_path, composed_block, monkeypatch
):
    """Each control reaches ``run_extract`` under its own ``klt extract``
    parameter name, unmodified."""
    import klayout_tools.pex_runset as pex_runset_module

    seen: list[dict] = []
    real = pex_runset_module.run_extract
    keys = ("top_cell_pins_only", "def_pins", "pin_source_cells")

    def _recording_run_extract(*args, **kwargs):
        seen.append({key: kwargs[key] for key in keys})
        return real(*args, **kwargs)

    monkeypatch.setattr(pex_runset_module, "run_extract", _recording_run_extract)
    _install_two_call_fake_run_sim(monkeypatch)
    controls = {
        "top_cell_pins_only": True,
        "def_pins": frozenset({"CLK"}),
        "pin_source_cells": frozenset({"route"}),
    }

    _run(tmp_path, composed_block, "pex", **controls)

    assert seen == [controls]


def test_pin_source_cells_yields_exactly_the_declared_pin_count(
    tmp_path, composed_block, monkeypatch
):
    """The issue's own report, end to end. ``--pins CLK`` promotes any net
    carrying that label component, so the macro's internal ``B|CLK`` is
    promoted too and the one-port schematic DUT cannot bind; adding
    ``--pin-source-cells route`` leaves exactly the declared pin and the
    extracted leg runs."""
    calls = _install_two_call_fake_run_sim(monkeypatch)

    over_promoted, over_netlist = _run(
        tmp_path,
        composed_block,
        "over",
        declared_pins=frozenset({"CLK"}),
        rename_declared_pins=True,
    )
    assert sorted(_pins(over_netlist)["top"]) == ["B|CLK", "CLK"]
    mismatch = over_promoted["pin_count_mismatch"]
    assert (mismatch["schematic"]["pin_count"], mismatch["extracted"]["pin_count"]) == (
        1,
        2,
    )
    assert over_promoted["status"] == "error"
    assert calls["n"] == 1  # the extracted side was skipped

    fixed, fixed_netlist = _run(
        tmp_path,
        composed_block,
        "fixed",
        declared_pins=frozenset({"CLK"}),
        rename_declared_pins=True,
        pin_source_cells=frozenset({"route"}),
    )
    assert _pins(fixed_netlist)["top"] == ["CLK"]
    assert fixed["pin_count_mismatch"] is None
    # The one-resistor stand-in DUT holds none of the layout's devices, so
    # the passing row is qualified by the model-set finding (#9443).
    assert (fixed["status"], fixed["passed"]) == ("not_checked", 1)
    assert calls["n"] == 3  # both sides ran this time


def test_top_cell_pins_demotes_every_label_drawn_only_in_sub_cells(
    tmp_path, monkeypatch
):
    """``--top-cell-pins`` is a per-cell-depth filter: on a composition whose
    labels all live in instanced sub-cells it demotes every one of them --
    which is exactly why ``docs/cli/extract.md`` points a composed block at
    ``--pin-source-cells`` instead. Forwarded faithfully, not second-guessed."""
    layout = _write_gds(_make_gen_compose_style_layout(), tmp_path / "compose.gds")
    dut = tmp_path / "dut.spice"
    dut.write_text(".SUBCKT TOP TOP_A TOP_X\nR1 TOP_A TOP_X 289.2\n.ENDS TOP\n")
    testbench = tmp_path / "tb.spice"
    testbench.write_text(
        f'.include "{dut}"\n.model res_generic_po r\n'
        "Vdd TOP_A 0 DC 1.8\nXtop TOP_A TOP_X TOP\n"
    )
    inputs = (
        layout,
        str(_write_request(tmp_path / "request.json", testbench, node="TOP_X")),
    )
    _install_two_call_fake_run_sim(monkeypatch)

    baseline, baseline_netlist = _run(
        tmp_path, inputs, "baseline", declared_pins=frozenset({"TOP_A", "TOP_X"})
    )
    assert _pins(baseline_netlist)["top"] == ["TOP_A", "TOP_X"]
    assert baseline["pin_count_mismatch"] is None

    demoted, demoted_netlist = _run(
        tmp_path,
        inputs,
        "demoted",
        declared_pins=frozenset({"TOP_A", "TOP_X"}),
        top_cell_pins_only=True,
    )
    assert _pins(demoted_netlist)["top"] == []
    assert demoted["pin_count_mismatch"]["extracted"]["pin_count"] == 0


def test_def_pins_declares_the_pin_set_from_a_def_pins_section(
    tmp_path, composed_block, monkeypatch
):
    """``--def-pins`` derives the declared set from the DEF's own ``PINS``
    section -- here the same over-permissive ``CLK`` component match
    ``--pins CLK`` gives -- and composes with ``--pin-source-cells``, which
    only further restricts it."""
    _install_two_call_fake_run_sim(monkeypatch)

    over_promoted, over_netlist = _run(
        tmp_path,
        composed_block,
        "over",
        def_pins=frozenset({"CLK"}),
        rename_declared_pins=True,
    )
    assert sorted(_pins(over_netlist)["top"]) == ["B|CLK", "CLK"]
    assert over_promoted["pin_count_mismatch"]["extracted"]["pin_count"] == 2

    fixed, fixed_netlist = _run(
        tmp_path,
        composed_block,
        "fixed",
        def_pins=frozenset({"CLK"}),
        rename_declared_pins=True,
        pin_source_cells=frozenset({"route"}),
    )
    assert _pins(fixed_netlist)["top"] == ["CLK"]
    assert fixed["pin_count_mismatch"] is None


# --------------------------------------------------------------------------- #
# The `extraction` echo: additive, and absent when the flag is not given
# --------------------------------------------------------------------------- #


def test_extraction_echoes_each_control_only_when_given(
    tmp_path, composed_block, monkeypatch
):
    """Without the flags the ``extraction`` object carries none of the three
    keys, so a default envelope is byte-identical to before issue #9556."""
    _install_two_call_fake_run_sim(monkeypatch)

    plain, _netlist = _run(tmp_path, composed_block, "plain")
    assert not _ECHO_FIELDS & set(plain["extraction"])

    flagged, _netlist = _run(
        tmp_path,
        composed_block,
        "flagged",
        top_cell_pins_only=True,
        def_pins=frozenset({"CLK"}),
        pin_source_cells=frozenset({"route", "other"}),
    )
    extraction = flagged["extraction"]
    assert extraction["top_cell_pins"] is True
    assert extraction["def_pins"] == ["CLK"]
    assert extraction["pin_source_cells"] == ["other", "route"]


def test_device_only_leg_carries_the_same_pin_controls(
    tmp_path, composed_block, monkeypatch
):
    """The parasitic-free third leg is the testbench's DUT on another run, so
    it has to declare the same interface as the parasitic leg: the controls
    reach that extraction too."""
    calls = _install_two_call_fake_run_sim(monkeypatch)

    report, netlist = _run(
        tmp_path,
        composed_block,
        "pex",
        declared_pins=frozenset({"CLK"}),
        rename_declared_pins=True,
        pin_source_cells=frozenset({"route"}),
        device_only_leg=True,
    )

    assert _pins(netlist)["top"] == ["CLK"]
    assert _pins(str(Path(netlist).with_suffix(".device-only.spice")))["top"] == ["CLK"]
    assert report["pin_count_mismatch"] is None
    assert calls["n"] == 3


def test_device_only_options_carry_the_pin_promotion_controls():
    """The device-only leg's ``run_extract`` call is built from the same
    bundle, so it serves the three controls beside the nine options it
    always did (``tests/test_pex_runset.py`` asserts the same set).
    """
    device_only = DEFAULT_EXTRACT_OPTIONS.device_only_kwargs()

    assert set(device_only) == DEVICE_ONLY_KEYS
    assert {"top_cell_pins_only", "def_pins", "pin_source_cells"} <= set(device_only)


# --------------------------------------------------------------------------- #
# Multi-top: each top is extracted with the caller's flags unchanged
# --------------------------------------------------------------------------- #


def test_multi_top_applies_the_controls_to_every_top(tmp_path, monkeypatch):
    """Each top is extracted exactly as a single-top run with the same flags
    would extract it, and the echo appears at the top level and per top."""
    layout = _write_gds(
        _make_two_top_resistor_layout(
            first_taps=("TAPA1", "TAPA2"), second_taps=("TAPB1", "TAPB2")
        ),
        tmp_path / "two_tops.gds",
    )
    request = _two_top_request(tmp_path)
    _install_two_call_fake_run_sim(monkeypatch)
    combined = str(tmp_path / "combined.spice")

    report = run_pex(
        layout,
        [str(request)],
        "sky130",
        top=["RESA", "RESB"],
        output=combined,
        artifacts_dir=str(tmp_path / "art"),
        # The labels are drawn in the top cells themselves, so naming those
        # cells keeps RA..RD and demotes each top's own extra taps.
        pin_source_cells=frozenset({"RESA", "RESB"}),
        top_cell_pins_only=True,
        def_pins=frozenset({"RA", "RB", "RC", "RD"}),
    )

    assert _pins(combined) == {"resa": ["RA", "RB"], "resb": ["RC", "RD"]}
    assert report["pin_count_mismatch"] is None
    assert report["status"] == "pass"
    for extraction in (
        report["extraction"],
        *(top["extraction"] for top in report["tops"]),
    ):
        assert extraction["top_cell_pins"] is True
        assert extraction["def_pins"] == ["RA", "RB", "RC", "RD"]
        assert extraction["pin_source_cells"] == ["RESA", "RESB"]
