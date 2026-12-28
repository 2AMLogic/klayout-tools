"""Module parameters when ``klt equiv`` cuts several opaque instances in one
proof (issue #11639): only a parameterized instance is probed, each at its own
values. Needs Yosys."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.equiv_opaque_multi import INSTANCES_FIELD
from test_equiv_opaque_cut import _ROM_BLACKBOX, needs_yosys
from test_equiv_opaque_cut_multi import (
    _BOTH,
    _ROM_PORTS,
    _TWO,
    _TWO_MODULES,
    _entry,
    _stage1_script,
)
from test_synthesize_equiv_gate import _write, _write_request

_MODED = """\
(* blackbox *)
module sram_256x32 #(parameter W = 4, parameter MODE = 0)
  (input wire [W-1:0] A, input wire clk, output wire [W-1:0] Q);
endmodule
"""


def _declared(
    tmp_path: Path, declarations: str, gold_rtl: str, gate_rtl: str, selected: list[str]
) -> str:
    """A cut request whose two sides each read ``declarations`` as their
    blackbox Verilog."""
    for label, rtl in (("gold", gold_rtl), ("gate", gate_rtl)):
        _write(tmp_path / f"{label}_bb.v", declarations)
        _write(tmp_path / f"{label}.v", rtl)
    request = {"engine": "yosys-sequential", "opaque_cut": selected}
    for label in ("gold", "gate"):
        request[label] = {
            "sources": [f"{label}.v"],
            "top": "seq",
            "blackbox_verilog": [f"{label}_bb.v"],
        }
    return _write_request(tmp_path / "declared.json", request)


def _moded(
    tmp_path: Path, gold_modes: tuple[str, str], gate_modes: tuple[str, str]
) -> str:
    """A two-instance request over ``_MODED``, each side instantiating
    ``u_mem_a`` / ``u_mem_b`` with the ``MODE`` overrides given."""
    sides = []
    for modes in (gold_modes, gate_modes):
        rtl = _TWO
        for instance, mode in zip(("u_mem_a", "u_mem_b"), modes, strict=True):
            rtl = rtl.replace(
                f"sram_256x32 {instance}", f"sram_256x32 #(.MODE({mode})) {instance}"
            )
        sides.append(rtl)
    return _declared(tmp_path, _MODED, sides[0], sides[1], _BOTH)


@needs_yosys
def test_each_instance_elaborates_with_its_own_parameters(tmp_path):
    with pytest.raises(
        equiv.EquivError,
        match="parameter 'MODE' of 'sram_256x32' is 1 on gold but 0 on gate",
    ):
        equiv.run_equiv(_moded(tmp_path, ("0", "1"), ("0", "0")))
    assert not _stage1_script(tmp_path).exists()

    assert (
        equiv.run_equiv(_moded(tmp_path, ("0", "1"), ("0", "1")))["status"]
        == "equivalent"
    )


@needs_yosys
@pytest.mark.parametrize("directory", ["plain", "cut dir; #1"])
def test_a_parameterized_and_a_parameterless_macro_are_cut_in_one_proof(
    tmp_path, directory
):
    """Only the parameterized SRAM needs a parameter probe; the ROM beside it
    keeps its declared interface and must not enter the probe module."""
    declarations = _MODED + _ROM_BLACKBOX
    selected = ["u_sram", "u_rom"]
    cut_dir = tmp_path / directory
    cut_dir.mkdir()
    # Yosys embeds the source path in the adder's generated RTLIL name.
    rtl = _TWO_MODULES.replace("r <= d;", "r <= d + 4'd3;")
    request = _declared(cut_dir, declarations, rtl, rtl, selected)

    report = equiv.run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["gold"]["opaque_cut"] == {
        INSTANCES_FIELD: [_entry("u_rom", "rom_256x8", _ROM_PORTS), _entry("u_sram")],
        "assumes_same_macro": True,
    }
    assert equiv.run_equiv(request, resume=True)["resume"]["resumed_stage"] == 1

    gate = rtl.replace("sram_256x32 u_sram", "sram_256x32 #(.MODE(1)) u_sram")
    with pytest.raises(
        equiv.EquivError,
        match="parameter 'MODE' of 'sram_256x32' is 0 on gold but 1 on gate",
    ):
        equiv.run_equiv(_declared(cut_dir, declarations, rtl, gate, selected))


@needs_yosys
def test_a_parameter_only_a_later_instance_sets_is_still_type_checked(tmp_path):
    """The declaration check runs once per module but covers every parameter
    the module declares, so ``MODE``, set only by the second instance, is not
    skipped."""
    rtl = _TWO.replace("sram_256x32 u_mem_a", "sram_256x32 #(.W(4)) u_mem_a").replace(
        "sram_256x32 u_mem_b", "sram_256x32 #(.W(4), .MODE(1)) u_mem_b"
    )
    control = _declared(tmp_path, _MODED, rtl, rtl, _BOTH)
    assert equiv.run_equiv(control)["status"] == "equivalent"

    refused = tmp_path / "signed"
    refused.mkdir()
    declarations = _MODED.replace("parameter MODE", "parameter signed MODE")
    request = _declared(refused, declarations, rtl, rtl, _BOTH)
    with pytest.raises(
        equiv.EquivError, match="parameter 'MODE' of 'sram_256x32' has a type"
    ):
        equiv.run_equiv(request)
    assert not _stage1_script(refused).exists()
