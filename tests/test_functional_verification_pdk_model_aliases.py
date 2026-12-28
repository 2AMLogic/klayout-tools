"""PDK model aliases and caller sources in compilation order."""

import hashlib
from pathlib import Path

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools.functional_verification_run_inputs import resolve_run_inputs
from test_functional_verification_pdk import (
    _make_install,
    _make_verilog_view,
)
from test_functional_verification_pdk import work as work


@pytest.mark.parametrize("caller_root", ["alias", "install"])
def test_model_alias_keeps_resolver_path_and_distinct_caller_copy(work, caller_root):
    tmp, _ = work
    alias = tmp / "alias"
    alias.symlink_to(tmp / "install", target_is_directory=True)
    view = Path("sky130A/libs.ref/sky130_fd_sc_hd/verilog")
    original = alias / view / "primitives.v"
    copy = tmp / "copy.v"
    copy.write_bytes(original.read_bytes())
    request = {
        "hdl_toplevel": "gcd",
        "testbench": {"module": "test_gcd"},
        "pdk": {
            "variant": "sky130A",
            "root": str(alias),
            "cell_library": "sky130_fd_sc_hd",
        },
        "sources": ["dut.v", str(Path(caller_root) / view / "primitives.v"), "copy.v"],
    }

    sources, inputs = resolve_run_inputs(request, str(tmp), "gcd", fv._path_envelope)
    expected = [original, alias / view / "sky130_fd_sc_hd.v", tmp / "dut.v", copy]
    assert sources == [str(path) for path in expected]
    assert inputs.sources == [
        {
            **fv._path_envelope(str(path)),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for path in expected
    ]


def test_udp_file_listed_via_pdk_root_compiles_once(work, monkeypatch):
    """Issue #11760: a request still carrying the old workaround (the UDP
    file listed through ``$PDK_ROOT``) compiles it once, ahead of the library
    model."""
    tmp, _ = work
    variant_dir = _make_install(tmp / "ihp", "ihp-sg13g2", assets=("libs_ref",))
    view = _make_verilog_view(variant_dir, "sg13g2_stdcell", primitives=False)
    (view / "sg13g2_udp.v").write_text("", encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(tmp / "ihp"))
    doc = {
        "hdl_toplevel": "gcd",
        "testbench": {"module": "test_gcd"},
        "sources": [
            "$PDK_ROOT/ihp-sg13g2/libs.ref/sg13g2_stdcell/verilog/sg13g2_udp.v",
            "dut.v",
        ],
        "pdk": {
            "variant": "ihp-sg13g2",
            "root": str(tmp / "ihp"),
            "cell_library": "sg13g2_stdcell",
        },
    }

    sources, _ = resolve_run_inputs(doc, str(tmp), "gcd", fv._path_envelope)

    assert sources == [
        str(view / "sg13g2_udp.v"),
        str(view / "sg13g2_stdcell.v"),
        str(tmp / "dut.v"),
    ]
