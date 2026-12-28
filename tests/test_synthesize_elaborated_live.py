"""`klt synthesize`'s opt-in elaborated design against a real Yosys (issue #11250).

Optional real-Yosys tests over small self-contained fixtures (inline RTL
below): a parameterised two-module design with an adder, the same design
with a LEF-only hard macro, an `sv2v` conversion, a design instantiating a
library cell, and copies of the real liberty gaining unused cells. Each
checks the design's exact module set including blackboxes -- the design
and only the blackboxes it instantiates (issue #11304) -- and, where it
runs from two checkouts, that `$add` and the modules survive and the
reported hash matches. Skipped explicitly when `yosys`, `sv2v` or a real
`sky130_fd_sc_hd` liberty is unavailable.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools.synthesize import run_synthesize
from test_synthesize import (
    _MACRO_LEF,
    _MACRO_LIB,
    _REAL_SKY130_VARIANT,
    _append_to_library,
    _base_request,
    _make_pdk_install,
    _write_request,
)
from test_synthesize_elaborated import _checkout

_needs_real_toolchain = [
    pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed"),
    pytest.mark.skipif(
        _REAL_SKY130_VARIANT is None,
        reason="no real sky130_fd_sc_hd liberty resolves via list_pdks() here",
    ),
]

_LIBERTY = Path("libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib")

_LIBRARY_CELL = "sky130_fd_sc_hd__inv_1"

_UNUSED_CELL = "sky130_fd_sc_hd__probe_unused"


def _run_real(request: str, monkeypatch) -> dict:
    pdk_root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", pdk_root)
    monkeypatch.setenv("PDK", variant)
    return run_synthesize(request)


def _elaborated(report: dict, root: Path) -> tuple[str, dict, set[str]]:
    """The design file's text, its non-blackbox modules and its blackbox
    module names, after checking the text names neither the checkout nor
    the run. The two module groups partition ``modules``, so together they
    are the exact module set, blackboxes included."""
    text = (root / report["elaborated_design_path"]["path"]).read_text()
    assert str(root) not in text and report["run_id"] not in text
    modules = json.loads(text)["modules"]
    blackboxes = {
        name
        for name, module in modules.items()
        if "blackbox" in module.get("attributes", {})
    }
    return (
        text,
        {name: module for name, module in modules.items() if name not in blackboxes},
        blackboxes,
    )


def _cell_types(design: dict, module: str) -> list[str]:
    return [cell["type"] for cell in design[module]["cells"].values()]


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
def test_adder_and_modules_survive_with_one_hash_across_checkouts(
    tmp_path_factory, monkeypatch
):
    first, second = tmp_path_factory.mktemp("a"), tmp_path_factory.mktemp("b")

    reports = [
        _run_real(_checkout(root, outputs={"elaborated_design": True}), monkeypatch)
        for root in (first, second)
    ]

    for report, root in zip(reports, (first, second), strict=True):
        assert report["status"] == "ok"
        text, design, blackboxes = _elaborated(report, root)
        adder = next(name for name in design if "adder" in name)
        assert set(design) == {adder, "top"}
        assert blackboxes == set()
        assert len(text) < 64 * 1024
        assert _cell_types(design, adder) == ["$add"]
        assert _cell_types(design, "top") == [adder]
        assert design["top"]["attributes"]["src"].startswith("rtl/top.v:")
        script_path = root / report["elaborated_design_script_path"]["path"]
        script = script_path.read_text()
        assert (
            script.count("hierarchy -check -top top -purge_lib\n") == 1
            and script.count("\nproc\nwrite_json ") == 1
        )
        cells_script = script_path.with_name("top_elaborated_cells.ys").read_text()
        for side in (script, cells_script):
            assert not re.search(r"^(techmap|synth|abc|dfflibmap|opt) ", side, re.M)
        assert not re.search(r"^read_liberty ", script, re.M)
    digests = {report["elaborated_design_sha256"] for report in reports}
    assert len(digests) == 1


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
def test_lef_stub_is_named_without_its_run_id(tmp_path_factory, monkeypatch):
    first, second = tmp_path_factory.mktemp("a"), tmp_path_factory.mktemp("b")
    requests = []
    for root in (first, second):
        request = _checkout(
            root, outputs={"elaborated_design": True}, macros=[{"lef": "sram_8x8.lef"}]
        )
        (root / "sram_8x8.lef").write_text(_MACRO_LEF)
        (root / "rtl" / "top.v").write_text(
            "module top(input a, output q);\n"
            "  sram_8x8 u_sram (.D(a), .Q(q));\nendmodule\n"
        )
        requests.append(request)

    reports = [_run_real(request, monkeypatch) for request in requests]

    for report, root in zip(reports, (first, second), strict=True):
        assert report["status"] == "ok"
        text, design, blackboxes = _elaborated(report, root)
        assert set(design) == {"top"}
        assert blackboxes == {"sram_8x8"}
        stub = json.loads(text)["modules"]["sram_8x8"]["attributes"]["src"]
        assert stub.startswith("sram_8x8_blackbox.v:")
        assert design["top"]["attributes"]["src"].startswith("../../../rtl/top.v:")
    digests = {report["elaborated_design_sha256"] for report in reports}
    assert len(digests) == 1


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
@pytest.mark.skipif(shutil.which("sv2v") is None, reason="sv2v is not installed")
def test_sv2v_conversion_is_named_bare(tmp_path_factory, monkeypatch):
    first, second = tmp_path_factory.mktemp("a"), tmp_path_factory.mktemp("b")
    requests = []
    for root in (first, second):
        (root / ".git").mkdir()
        (root / "top.sv").write_text(
            "module top #(parameter W = 4) "
            "(input logic [W-1:0] a, b, output logic [W-1:0] s);\n"
            "  always_comb s = a + b;\nendmodule\n"
        )
        requests.append(
            _write_request(
                root / "request.json",
                _base_request(
                    sources=["top.sv"],
                    hdl_toplevel="top",
                    sv_frontend="sv2v",
                    outputs={"elaborated_design": True},
                ),
            )
        )

    reports = [_run_real(request, monkeypatch) for request in requests]

    for report, root in zip(reports, (first, second), strict=True):
        assert report["status"] == "ok"
        _, design, blackboxes = _elaborated(report, root)
        assert set(design) == {"top"}
        assert blackboxes == set()
        assert _cell_types(design, "top") == ["$add"]
        assert design["top"]["attributes"]["src"].startswith("top_sv2v.v:")
    digests = {report["elaborated_design_sha256"] for report in reports}
    assert len(digests) == 1


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
def test_instantiated_library_cell_stays_as_its_blackbox(tmp_path, monkeypatch):
    request = _checkout(tmp_path, outputs={"elaborated_design": True})
    (tmp_path / "rtl" / "top.v").write_text(
        "module top #(parameter WIDTH = 8) (\n"
        "    input  wire [WIDTH-1:0] a,\n"
        "    input  wire [WIDTH-1:0] b,\n"
        "    output wire [WIDTH-1:0] sum,\n"
        "    output wire inv_a0\n"
        ");\n"
        "    adder #(.WIDTH(WIDTH)) u_adder (.a(a), .b(b), .sum(sum));\n"
        f"    {_LIBRARY_CELL} u_inv (.A(a[0]), .Y(inv_a0));\n"
        "endmodule\n"
    )

    report = _run_real(request, monkeypatch)

    assert report["status"] == "ok"
    text, design, blackboxes = _elaborated(report, tmp_path)
    adder = next(name for name in design if "adder" in name)
    assert set(design) == {adder, "top"}
    assert blackboxes == {_LIBRARY_CELL}
    assert set(_cell_types(design, "top")) == {adder, _LIBRARY_CELL}
    assert json.loads(text)["modules"][_LIBRARY_CELL]["cells"] == {}
    assert _REAL_SKY130_VARIANT[0] not in text


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
def test_unused_liberty_cells_leave_the_digest_unchanged(tmp_path, monkeypatch):
    pdk_root, variant = _REAL_SKY130_VARIANT
    install = tmp_path / "install"
    _make_pdk_install(install, variant)
    liberty = install / variant / _LIBERTY
    shipped = (Path(pdk_root) / variant / _LIBERTY).read_text()
    monkeypatch.setenv("PDK_ROOT", str(install))
    monkeypatch.setenv("PDK", variant)
    request = _checkout(tmp_path, outputs={"elaborated_design": True})

    digests = set()
    for probe in (
        "",
        f"    cell ({_UNUSED_CELL}) {{\n"
        "        pin (A) { direction : input; }\n"
        "        pin (Y) { direction : output; }\n"
        "    }\n",
        f"    cell ({_UNUSED_CELL}) {{\n"
        "        area : 1.0;\n"
        "        pin (A) { direction : input; }\n"
        "        pin (B) { direction : input; }\n"
        "        pin (Y) { direction : output; }\n"
        "    }\n",
    ):
        liberty.write_text(shipped)
        _append_to_library(liberty, probe)
        assert (
            _UNUSED_CELL in (synthesize._liberty_cell_names(str(liberty)) or ())
        ) == bool(probe)

        report = run_synthesize(request)

        assert report["status"] == "ok"
        _, design, blackboxes = _elaborated(report, tmp_path)
        adder = next(name for name in design if "adder" in name)
        assert set(design) == {adder, "top"}
        assert blackboxes == set()
        digests.add(report["elaborated_design_sha256"])
    assert len(digests) == 1


# Pin names that collide with the design's registers, in the opposite order,
# on cells the design never instantiates: a combinational, a flip-flop and a
# latch. Yosys orders signals by when it first saw their names, so reading
# any of these before the design swaps which register ``proc`` numbers first.
_SHADOWING_CELLS = f"""\
    cell ({_UNUSED_CELL}) {{
        area : 10.0;
        pin (saved_b) {{ direction : input; }}
        pin (saved_a) {{ direction : input; }}
        pin (Y) {{ direction : output; function : "saved_a & saved_b"; }}
    }}
    cell ({_UNUSED_CELL}_ff) {{
        ff (IQ, IQN) {{ clocked_on : "clk"; next_state : "saved_b"; }}
        pin (saved_b) {{ direction : input; }}
        pin (clk) {{ direction : input; }}
        pin (saved_a) {{ direction : output; function : "IQ"; }}
    }}
    cell ({_UNUSED_CELL}_latch) {{
        latch (IQ, IQN) {{ enable : "clk"; data_in : "saved_b"; }}
        pin (saved_b) {{ direction : input; }}
        pin (clk) {{ direction : input; }}
        pin (saved_a) {{ direction : output; function : "IQ"; }}
    }}
"""


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
@pytest.mark.parametrize(
    "parameters", [None, {"WIDTH": 1}], ids=["read-eagerly", "deferred"]
)
def test_unused_liberty_pin_names_leave_a_sequential_digest_unchanged(
    tmp_path, monkeypatch, parameters
):
    pdk_root, variant = _REAL_SKY130_VARIANT
    install = tmp_path / "install"
    _make_pdk_install(install, variant)
    liberty = install / variant / _LIBERTY
    shipped = (Path(pdk_root) / variant / _LIBERTY).read_text()
    monkeypatch.setenv("PDK_ROOT", str(install))
    monkeypatch.setenv("PDK", variant)
    extra = {"parameters": parameters} if parameters else {}
    request = _checkout(tmp_path, outputs={"elaborated_design": True}, **extra)
    (tmp_path / "rtl" / "top.v").write_text(
        "module top #(parameter WIDTH = 1) "
        "(input clk, a, b, output reg saved_a, saved_b, output y);\n"
        "  always @(posedge clk) begin saved_a <= a; saved_b <= b; end\n"
        f"  {_LIBRARY_CELL} u_inv (.A(a), .Y(y));\n"
        "endmodule\n"
    )

    digests = []
    for probe in ("", _SHADOWING_CELLS, ""):
        liberty.write_text(shipped)
        _append_to_library(liberty, probe)

        report = run_synthesize(request)

        assert report["status"] == "ok"
        _, design, blackboxes = _elaborated(report, tmp_path)
        assert set(design) == {"top"}
        assert blackboxes == {_LIBRARY_CELL}
        digests.append(report["elaborated_design_sha256"])
    assert len(set(digests)) == 1, digests


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
def test_liberty_macro_stays_and_its_unused_cells_leave_the_digest_unchanged(
    tmp_path, monkeypatch
):
    request = _checkout(
        tmp_path,
        outputs={"elaborated_design": True},
        macros=[
            {
                "cell": "sram_8x8",
                "lef": "sram_8x8.lef",
                "lib": {"tt_025C_1v80": "sram_8x8_tt.lib"},
            }
        ],
    )
    (tmp_path / "sram_8x8.lef").write_text(_MACRO_LEF)
    macro_liberty = tmp_path / "sram_8x8_tt.lib"
    (tmp_path / "rtl" / "top.v").write_text(
        "(* blackbox *) module sram_8x8; endmodule\n"
        "module top(input clk, a, b, output reg saved_a, saved_b, output q);\n"
        "  always @(posedge clk) begin saved_a <= a; saved_b <= b; end\n"
        "  sram_8x8 u_sram (.D(a), .Q(q));\n"
        "endmodule\n"
    )

    digests = []
    for probe in ("", _SHADOWING_CELLS):
        macro_liberty.write_text(_MACRO_LIB)
        _append_to_library(macro_liberty, probe)

        report = _run_real(request, monkeypatch)

        assert report["status"] == "ok"
        text, design, blackboxes = _elaborated(report, tmp_path)
        assert set(design) == {"top"}
        assert blackboxes == {"sram_8x8"}
        macro = json.loads(text)["modules"]["sram_8x8"]
        assert set(macro["ports"]) == {"D", "Q"}
        assert "area" in macro["attributes"]
        digests.append(report["elaborated_design_sha256"])
    assert len(set(digests)) == 1, digests


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
@pytest.mark.parametrize("positional", [False, True], ids=["named", "positional"])
def test_unused_cell_preserves_interface_and_production_connections(
    tmp_path, monkeypatch, positional
):
    pdk_root, variant = _REAL_SKY130_VARIANT
    install = tmp_path / "install"
    _make_pdk_install(install, variant)
    liberty = install / variant / _LIBERTY
    shipped = (Path(pdk_root) / variant / _LIBERTY).read_text()
    first_cell = re.search(r"(?m)^\s*cell\s*\(", shipped).start()
    monkeypatch.setenv("PDK_ROOT", str(install))
    monkeypatch.setenv("PDK", variant)
    request = _checkout(tmp_path, outputs={"elaborated_design": True})
    cell = "sky130_fd_sc_hd__conb_1"
    pins = "hi, lo" if positional else ".HI(hi), .LO(lo)"
    (tmp_path / "rtl" / "top.v").write_text(
        f"module top(output hi, lo); {cell} u({pins}); endmodule\n"
    )
    spare = """cell (spare) {
        area : 10;
        pin (LO) { direction : input; }
        pin (Z) { direction : output; function : "LO"; }
    }
    """

    artifacts = []
    interfaces = []
    bindings = []
    for extra in ("", spare):
        liberty.write_text(shipped[:first_cell] + extra + shipped[first_cell:])
        report = run_synthesize(request)
        text, design, blackboxes = _elaborated(report, tmp_path)
        assert set(design) == {"top"} and blackboxes == {cell}
        data = (tmp_path / report["elaborated_design_path"]["path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == report["elaborated_design_sha256"]
        ports = json.loads(text)["modules"][cell]["ports"]
        assert set(ports) == {"HI", "LO"}
        interfaces.append(list(ports.items()))
        netlist = (tmp_path / report["netlist_path"]["path"]).read_text()
        connections = dict(re.findall(r"\.(HI|LO)\((hi|lo)\)", netlist))
        assert connections.keys() == {"HI", "LO"}
        bindings.append(connections)
        assert design["top"]["cells"]["u"]["connections"] == {
            pin: design["top"]["ports"][wire]["bits"]
            for pin, wire in connections.items()
        }
        artifacts.append(data)
    assert interfaces[0] == interfaces[1]
    if not positional:
        assert bindings[0] == bindings[1]
    assert (artifacts[0] == artifacts[1]) == (bindings[0] == bindings[1])


@_needs_real_toolchain[0]
@_needs_real_toolchain[1]
def test_user_attribute_on_rtl_is_preserved(tmp_path, monkeypatch):
    request = _checkout(tmp_path, outputs={"elaborated_design": True})
    (tmp_path / "rtl" / "top.v").write_text(
        "(* klt_liberty_cell, $klt_liberty_0 *) module top(input a, output y);\n"
        "  marked u(.a(a), .y(y)); endmodule\n"
        "(* blackbox, $klt_liberty_0 *) module marked(input a, output y); endmodule\n"
    )
    report = _run_real(request, monkeypatch)
    text, design, blackboxes = _elaborated(report, tmp_path)
    assert set(design) == {"top"} and blackboxes == {"marked"}
    assert int(design["top"]["attributes"]["klt_liberty_cell"], 2) == 1
    assert int(design["top"]["attributes"][r"\$klt_liberty_0"], 2) == 1
    assert (
        int(json.loads(text)["modules"]["marked"]["attributes"][r"\$klt_liberty_0"], 2)
        == 1
    )
    cells = (tmp_path / report["elaborated_design_path"]["path"]).with_name(
        "top_elaborated_cells_0.il"
    )
    assert not re.search(r"^module ", cells.read_text(), re.M)
