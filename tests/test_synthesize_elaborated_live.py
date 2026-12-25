"""`klt synthesize`'s opt-in elaborated design against a real Yosys (issue #11250).

Optional real-Yosys tests over small self-contained fixtures (inline RTL
below): a parameterised two-module design with an adder, the same design
with a LEF-only hard macro, and an `sv2v` conversion. Each runs from two
checkouts and checks that `$add` and the modules survive and that the
reported hash matches -- skipped explicitly when `yosys`, `sv2v` or a real
`sky130_fd_sc_hd` liberty is unavailable.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools.synthesize import run_synthesize
from test_synthesize import (
    _MACRO_LEF,
    _REAL_SKY130_VARIANT,
    _base_request,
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


def _run_real(request: str, monkeypatch) -> dict:
    pdk_root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", pdk_root)
    monkeypatch.setenv("PDK", variant)
    return run_synthesize(request)


def _elaborated(report: dict, root: Path) -> tuple[str, dict]:
    """The design file's text and its non-blackbox modules, after checking
    the text names neither the checkout nor the run."""
    text = (root / report["elaborated_design_path"]["path"]).read_text()
    assert str(root) not in text and report["run_id"] not in text
    modules = json.loads(text)["modules"]
    return text, {
        name: module
        for name, module in modules.items()
        if "blackbox" not in module.get("attributes", {})
    }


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
        _, design = _elaborated(report, root)
        adder = next(name for name in design if "adder" in name)
        assert set(design) == {adder, "top"}
        assert _cell_types(design, adder) == ["$add"]
        assert _cell_types(design, "top") == [adder]
        assert design["top"]["attributes"]["src"].startswith("rtl/top.v:")
        script = (root / report["elaborated_design_script_path"]["path"]).read_text()
        assert script.count("hierarchy -check -top top\nproc\nwrite_json ") == 1
        assert not re.search(r"^(techmap|synth|abc|dfflibmap|opt) ", script, re.M)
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
        text, design = _elaborated(report, root)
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
        _, design = _elaborated(report, root)
        assert _cell_types(design, "top") == ["$add"]
        assert design["top"]["attributes"]["src"].startswith("top_sv2v.v:")
    digests = {report["elaborated_design_sha256"] for report in reports}
    assert len(digests) == 1
