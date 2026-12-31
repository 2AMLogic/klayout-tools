"""`klt synthesize`'s `arithmetic` field with RTL that instantiates a standard
cell by name (issue #12332).

The arithmetic width probe re-elaborates the sources on its own and did not
load the request's cell library, so `hierarchy -check` rejected an instance the
mapping script accepts (issue #4205).

The library here is a fabricated PDK holding a few gates, so the real-Yosys
tests need only a `yosys` binary, not an installed PDK.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools.synthesize import run_synthesize

_CELL_LIBRARY = "klt_fabricated"
_CORNER = "tt_025C_1v80"
_VARIANT = "fabricatedA"

#: Defined only in the fabricated Liberty: no source file declares it.
_LIBRARY_CELL = "klt_fabricated__inv_1"


def _gate(name: str, inputs: str, function: str) -> str:
    pins = "".join(f"    pin ({pin}) {{ direction : input; }}\n" for pin in inputs)
    return (
        f"  cell ({_CELL_LIBRARY}__{name}) {{\n    area : 1.0;\n{pins}"
        f'    pin (Y) {{ direction : output; function : "{function}"; }}\n  }}\n'
    )


_LIBERTY = (
    f"library ({_CELL_LIBRARY}) {{\n"
    f'  default_operating_conditions : "{_CORNER}";\n'
    "  nom_process : 1.0;\n  nom_temperature : 25.0;\n  nom_voltage : 1.8;\n"
    + _gate("inv_1", "A", "(!A)")
    + _gate("buf_1", "A", "A")  # ABC crashes on a library with no buffer
    + _gate("nand2_1", "AB", "(!(A&B))")
    + _gate("nor2_1", "AB", "(!(A|B))")
    + "}\n"
)

_RTL = f"""\
module top(input [3:0] a, b, output [3:0] y, output z);
  assign y = a + b;
  {_LIBRARY_CELL} u (.A(a[0]), .Y(z));
endmodule
"""


@pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)
@pytest.mark.parametrize(
    "arithmetic",
    [
        {"adders": "kogge-stone", "min_width": 4},
        {"adders": "auto", "candidates": ["kogge-stone"], "min_width": 4},
    ],
    ids=["explicit", "auto"],
)
def test_arithmetic_with_a_library_cell_instance(tmp_path, arithmetic):
    pdk_root = tmp_path / "install"
    lib_dir = pdk_root / _VARIANT / "libs.ref" / _CELL_LIBRARY / "lib"
    lib_dir.mkdir(parents=True)
    (pdk_root / _VARIANT / "libs.tech").mkdir()
    (lib_dir / f"{_CELL_LIBRARY}__{_CORNER}.lib").write_text(_LIBERTY)
    (tmp_path / "top.v").write_text(_RTL)
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "sources": ["top.v"],
                "hdl_toplevel": "top",
                "pdk": {"cell_library": _CELL_LIBRARY, "corner": _CORNER},
                "arithmetic": arithmetic,
            }
        )
    )

    report = run_synthesize(
        str(request_path), pdk_variant=_VARIANT, pdk_root=str(pdk_root)
    )

    assert report["status"] == "ok"
    assert report["arithmetic"]["status"] == "ok"
    assert report["arithmetic"]["adder_widths"] == [4]
    if arithmetic["adders"] == "kogge-stone":
        assert report["arithmetic"]["selected_architecture"] == "kogge-stone"
    else:
        rows = report["arithmetic"]["candidates"]
        assert [row["disqualified_reason"] for row in rows] == [None, None]
        assert all(row["measured"] for row in rows)
    assert report["blackbox_modules"] == []
    netlists = list(tmp_path.glob(".klt/synthesize/*/top_synth.v"))
    assert len(netlists) == 1
    assert re.search(rf"\b{_LIBRARY_CELL}\s+u\s*\(", netlists[0].read_text())


@pytest.mark.parametrize(
    ("liberty_path", "library_reads"),
    [("/pdk/cells.lib", ["read_liberty -lib /pdk/cells.lib"]), ("", [])],
    ids=["cell-library", "generic-target"],
)
def test_probe_script_reads_the_cell_library_first(
    tmp_path, monkeypatch, liberty_path, library_reads
):
    """The mapping script's order: cell library, sources, macros, `hierarchy`.
    The generic target (issue #12001) has no library to read."""

    def fake_yosys(script_path: str, **_: object) -> str:
        Path(script_path).with_suffix(".json").write_text('{"modules": {}}')
        return ""

    monkeypatch.setattr(synthesize, "_run_yosys", fake_yosys)
    synthesize._probe_add_widths(
        resolved_sources=["/abs/design.v"],
        hdl_toplevel="top",
        output_dir=str(tmp_path),
        min_width=8,
        macro_inputs=(
            {"cell": "rom", "source": "verilog_blackbox", "path": "/m/rom.v"},
        ),
        liberty_path=liberty_path,
    )

    lines = (tmp_path / "probe_top.ys").read_text().splitlines()
    assert lines[: lines.index("hierarchy -check -top top")] == [
        *library_reads,
        "read_verilog -nowb /abs/design.v",
        "setattr -mod -unset whitebox =A:whitebox",
        "read_verilog -lib /m/rom.v",
    ]
