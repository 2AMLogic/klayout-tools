"""Offline tests for the pure half of `scripts/sky130_sram_spef_live_bench.py`
(issue #9372).

The driver itself runs only as a Spot `repo-script` job on a real sky130A
install (`docs/design/sky130-sram-spef-live-run.md`); what runs here is
everything that needs neither a `klt` nor a PDK: the regenerated netlist of
the #9312 shape and the request that routes it, the SRAM views' paths, the
SPEF body comparison and the wheel identity a shipped wheel records. The
verdict and the job's exit code are in
`tests/test_sky130_sram_spef_job_verdict.py`, the job's own environment in
`tests/test_sky130_sram_spef_job_env.py` and the in-venv leg runner in
`tests/test_sky130_sram_spef_leg.py`.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from klayout_tools.place_and_route_request import (
    _reject_unsupported_netlist_constructs,
)

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load(name: str):
    if name in sys.modules:  # another test module already imported it
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


live = _load("_sky130_sram_spef_checks")
venv = _load("_klt_wheel_venv")  # the pin reader, shared with the gf180 check

_BUILD_INFO = """\
GIT_COMMIT = "0123456789abcdef0123456789abcdef01234567"
GIT_TAG = None
GIT_DIRTY = False
KLAYOUT_VERSION_EXPECTED = "0.30.14"
DECK_HASHES = None
VERSION = "0.10.10.dev1+g0123456789a"
"""

_SPEF_A = """\
*SPEF "IEEE 1481-1999"
*DESIGN "top"
*DATE "2026-12-21"
*VERSION "0.10.10.dev1+gaaaa"
*VENDOR "2AM Logic"
*C_UNIT 1 FF

*PORTS
clk B
dout0[0] B

*D_NET clk 12.5
*CONN
*I u_sram:clk0 O
*CAP
1 clk 3.25
*RES
*END

*D_NET dout0_0_ 7.25
*CONN
*CAP
*RES
*END
"""

_SPEF_B = _SPEF_A.replace("gaaaa", "gbbbb").replace("12.5", "12.5")
_SPEF_C = _SPEF_A.replace("12.5", "13.5").replace("dout0_0_ 7.25", "dout0_0_ 7.125")


# -- the netlist ---------------------------------------------------------------


def test_the_netlist_has_the_shapes_120_cells_and_one_sram():
    masters = live.instance_masters(live.build_top_netlist())

    assert masters.pop(live.SRAM) == 1
    assert masters == live.CELL_COUNTS
    assert sum(masters.values()) == live.INSTANCE_TOTAL


def test_the_netlist_is_structural_and_constant_free(tmp_path):
    """The flow's own netlist pre-flight (#1973) accepts it: no `signed`, no
    `x` constant, no behavioural statement."""
    path = tmp_path / "top.v"
    path.write_text(live.build_top_netlist())

    _reject_unsupported_netlist_constructs(str(path))


def test_the_sram_instance_names_every_signal_port_of_its_model():
    """The SRAM's port list is the model's: clk0, csb0, web0, wmask0, addr0,
    din0, dout0 on the write port and clk1, csb1, addr1, dout1 on the read
    port -- the LEF's pins, by name."""
    instance = live.build_top_netlist().split(f"{live.SRAM} u_sram (", 1)[1]
    ports = sorted(
        part.strip().lstrip(".").split("(")[0]
        for part in instance.split(");", 1)[0].replace("\n", " ").split(",")
    )

    assert ports == [
        "addr0",
        "addr1",
        "clk0",
        "clk1",
        "csb0",
        "csb1",
        "din0",
        "dout0",
        "dout1",
        "web0",
        "wmask0",
    ]


def test_the_netlist_is_reproducible():
    assert live.build_top_netlist() == live.build_top_netlist()
    assert len(live.sha256_text(live.build_top_netlist())) == 64


# -- the request ---------------------------------------------------------------


def _views(tmp_path: Path) -> dict[str, Path]:
    return {name: tmp_path / f"sram.{name}" for name in ("lef", "gds", "lib")}


def test_the_request_is_the_issue_shape(tmp_path):
    request = live.build_request(
        tmp_path / "top.v", _views(tmp_path), outputs_dir=tmp_path / "flow"
    )

    assert request["hdl_toplevel"] == "top"
    assert request["pdk"] == {
        "cell_library": "sky130_fd_sc_hd",
        "corner": "tt_025C_1v80",
    }
    assert request["floorplan"] == {
        "method": "explicit",
        "die_area_um": [0.0, 0.0, 700.0, 560.0],
        "core_area_um": [11.04, 10.88, 690.0, 544.0],
        "site": "unithd",
    }
    assert request["constraints"] == {"clock_port": "clk", "clock_period_ns": 20.0}
    assert "power" not in request
    assert request["post_route_spef"] is True
    assert request["post_route_sdf"] is True
    assert request["seed"] == 1 and request["target_stage"] == "route"
    assert request["outputs"] == {"dir": str(tmp_path / "flow")}


def test_the_macro_is_declared_with_its_three_views_a_halo_and_a_default_lib(
    tmp_path,
):
    views = _views(tmp_path)
    views["lib"].write_text("library")

    (macro,) = live.build_request(tmp_path / "top.v", views, outputs_dir="f")["macros"]

    assert macro["instance"] == "u_sram"
    assert macro["lef"] == str(views["lef"])
    assert macro["gds"] == str(views["gds"])
    # The SRAM publishes one liberty; `default` is what lets every swept
    # corner read it since #9346.
    assert macro["lib"] == {"default": str(views["lib"])}
    assert (macro["x_um"], macro["y_um"], macro["halo"]) == (110.0, 92.48, 3)


def _sites(um: float, pitch: float) -> float:
    return Decimal(str(um)) / Decimal(str(pitch))


def test_the_core_sits_on_the_unithd_site_grid():
    left, bottom, right, top = live.CORE_UM

    assert all(
        coordinate == int(coordinate)
        for coordinate in (
            _sites(left, 0.46),
            _sites(right, 0.46),
            _sites(bottom, 2.72),
            _sites(top, 2.72),
        )
    )
    die = live.DIE_UM
    assert die[0] <= left < right <= die[2] and die[1] <= bottom < top <= die[3]
    # The SRAM, its halo included, stays inside the core.
    assert live.SRAM_X_UM - live.SRAM_HALO_UM >= left
    assert live.SRAM_X_UM + 479.78 + live.SRAM_HALO_UM <= right
    assert live.SRAM_Y_UM + 397.5 + live.SRAM_HALO_UM <= top


def test_a_route_only_request_leaves_the_pass_out(tmp_path):
    request = live.build_request(
        tmp_path / "top.v", _views(tmp_path), outputs_dir="f", spef=False
    )

    assert "post_route_spef" not in request
    assert "post_route_sdf" not in request


def test_the_sram_views_are_the_pdk_library_paths(tmp_path):
    views = live.sram_views(tmp_path)

    assert views["lef"] == tmp_path / "sky130_sram_macros/lef" / f"{live.SRAM}.lef"
    assert views["gds"] == tmp_path / "sky130_sram_macros/gds" / f"{live.SRAM}.gds"
    assert views["lib"].name == "sky130_sram_1kbyte_1rw1r_32x256_8_TT_1p8V_25C.lib"


# -- the SPEF comparison -------------------------------------------------------


def test_the_spef_body_skips_the_build_stamped_header():
    assert live.spef_body(_SPEF_A) == live.spef_body(_SPEF_B)
    assert live.spef_body(_SPEF_A).startswith("*PORTS\n")
    assert "VERSION" not in live.spef_body(_SPEF_A)
    assert live.spef_body("*D_NET a 1\n*END\n").startswith("*D_NET")
    assert live.spef_body("no spef here") == "no spef here"


def test_spef_nets_key_each_block_by_its_net():
    nets = live.spef_nets(_SPEF_A)

    assert sorted(nets) == ["clk", "dout0_0_"]
    assert nets["clk"].startswith("*D_NET clk 12.5\n")
    assert nets["clk"].endswith("*END")


def test_two_builds_of_one_extraction_compare_equal_net_by_net():
    a, b = live.spef_dnet_hashes(_SPEF_A), live.spef_dnet_hashes(_SPEF_B)

    assert a == b
    assert live.spef_differences(a, b) == []
    assert set(a) == {"clk", "dout0_0_", "*PORTS"}


def test_a_moved_capacitance_and_a_changed_port_list_are_both_named():
    a, c = live.spef_dnet_hashes(_SPEF_A), live.spef_dnet_hashes(_SPEF_C)

    assert live.spef_differences(a, c) == ["clk", "dout0_0_"]
    without_port = live.spef_dnet_hashes(_SPEF_A.replace("clk B\n", ""))
    assert live.spef_differences(a, without_port) == ["*PORTS"]


def test_a_net_only_one_spef_declares_is_a_difference():
    shorter = live.spef_dnet_hashes(_SPEF_A.split("*D_NET dout0_0_")[0])

    assert live.spef_differences(live.spef_dnet_hashes(_SPEF_A), shorter) == [
        "dout0_0_"
    ]


def test_spef_summary_counts_what_the_spef_declares():
    assert live.spef_summary(_SPEF_A) == {
        "dnet_count": 2,
        "conn_count": 1,
        "total_cap_fF": 19.75,
    }


# -- arithmetic and identity ---------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (1690.4, 338.08, 5.0),
        (10.0, 10.0, 1.0),
        (10.0, None, None),
        (None, 1.0, None),
        (10.0, 0.0, None),  # a stage that did not run is not infinitely fast
    ],
)
def test_speedup_is_before_over_after_or_nothing(before, after, expected):
    assert live.speedup(before, after) == expected


def test_canonical_hash_ignores_key_order_and_indentation():
    padded = json.loads(json.dumps({"a": [1, 2], "b": 1}, indent=4))

    assert live.canonical_sha256({"b": 1, "a": [1, 2]}) == live.canonical_sha256(padded)
    assert live.canonical_sha256({"a": 1}) != live.canonical_sha256({"a": 2})


def _fake_wheel(tmp_path: Path, build_info: str = _BUILD_INFO) -> Path:
    wheel = tmp_path / "klayout_tools-0.10.10-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("klayout_tools/_build_info.py", build_info)
    return wheel


def test_a_wheel_records_the_commit_it_was_built_from(tmp_path):
    wheel = _fake_wheel(tmp_path)

    assert venv.wheel_expected_klayout(wheel) == "0.30.14"
    assert live.wheel_identity(wheel) == {
        "git_commit": "0123456789abcdef0123456789abcdef01234567",
        "git_tag": None,
        "git_dirty": False,
        "version": "0.10.10.dev1+g0123456789a",
    }
    assert len(live.sha256_file(wheel)) == 64


def test_a_wheel_built_outside_git_records_no_commit(tmp_path):
    wheel = _fake_wheel(tmp_path, "GIT_COMMIT = None\nVERSION = '0.10.10.dev0'\n")

    identity = live.wheel_identity(wheel)

    assert identity["git_commit"] is None
    assert identity["git_dirty"] is None
    assert venv.wheel_expected_klayout(wheel) is None


def test_paths_and_errors_are_made_portable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    assert live.portable({"p": str(tmp_path / "x" / "y.gds"), "n": 1, "l": [None]}) == {
        "p": "x/y.gds",
        "n": 1,
        "l": [None],
    }
    assert live.portable("/elsewhere/z") == "/elsewhere/z"
    assert live.json_envelope("{not json") == {}
    assert live.json_envelope("[1]") == {}
    assert live.json_envelope('{"a": 1}') == {"a": 1}
