"""Synthesis-only delay cell defaults for gf180mcu and sky130_fd_sc_hd.

The exclusion is synthesis-only: ``klt place-and-route`` turns the shared
table into ``set_dont_use``, which would also take the delay cells away from
``repair_timing -hold``. Stubbed tests cover the request contract; the live
tests map the reproductions from #12036 and #12063 with the installed PDK.
"""

import shutil
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space
from klayout_tools import _dont_use, pdk, pdk_cells, synthesize
from klayout_tools.place_and_route_script import _dont_use_lines
from test_synthesize import (
    _abs_path,
    _base_request,
    _make_pdk_install,
    _script_abc_line,
    _stub_yosys_success,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LIBRARIES = ("gf180mcu_fd_sc_mcu7t5v0", "gf180mcu_fd_sc_mcu9t5v0")


@pytest.mark.parametrize("library", _LIBRARIES)
@pytest.mark.parametrize(
    "mode, requested",
    [("additive", []), ("additive", ["*__buf_1"]), ("replace", ["*__buf_1"])]
    + [("none", [])],
)
def test_delay_cell_default_follows_dont_use_mode(
    tmp_path, monkeypatch, library, mode, requested
):
    isolate_pdk_search_space(monkeypatch, tmp_path)
    root = tmp_path / "install"
    _make_pdk_install(
        root,
        "gf180mcuD",
        cell_library=library,
        corners=(("tt_025C_5v00", 1.0, 25.0, 5.0),),
    )
    monkeypatch.setenv("PDK_ROOT", str(root))
    _stub_yosys_success(monkeypatch)
    (tmp_path / ".git").mkdir()
    _write(tmp_path / "gcd.v", "module gcd; endmodule\n")
    constraints = {"dont_use_mode": mode}
    if requested:
        constraints["dont_use"] = requested
        liberty = next(root.rglob("*.lib"))
        head, _, tail = liberty.read_text().rpartition("}")
        liberty.write_text(f"{head} cell ({library}__buf_1) {{ }}\n}}{tail}")
    request = _write_request(
        tmp_path / "request.json",
        _base_request(
            pdk={"cell_library": library, "corner": "tt_025C_5v00"},
            constraints=constraints,
        ),
    )

    report = synthesize.run_synthesize(request)

    delay_glob = f"{library}__dly*"
    effective = {
        "additive": [delay_glob, *requested],
        "replace": requested,
        "none": [],
    }[mode]
    exclusions = report["cell_exclusions"]
    assert exclusions["library_defaults"] == [delay_glob]
    assert exclusions["effective"] == effective
    abc_line = _script_abc_line(_abs_path(report["script_path"], tmp_path))
    assert abc_line.count("-dont_use ") == len(effective)
    assert all(f"-dont_use {glob}" in abc_line for glob in effective)


@pytest.mark.parametrize("library", _LIBRARIES)
def test_place_and_route_keeps_delay_cells_for_hold_repair(library):
    assert _dont_use.effective_patterns(library, None) == ()
    assert _dont_use_lines(library, None) == []


@pytest.mark.parametrize("library", _LIBRARIES)
@pytest.mark.parametrize(
    "mode, supports_dont_use, reason",
    [
        ("additive", False, "does not support -dont_use"),
        ("additive", True, "instantiates them by name"),
        ("replace", False, None),
        ("none", False, None),
    ],
)
def test_delay_cell_in_netlist_is_named_in_a_warning(
    tmp_path, monkeypatch, library, mode, supports_dont_use, reason
):
    isolate_pdk_search_space(monkeypatch, tmp_path)
    root = tmp_path / "install"
    _make_pdk_install(
        root,
        "gf180mcuD",
        cell_library=library,
        corners=(("tt_025C_5v00", 1.0, 25.0, 5.0),),
    )
    monkeypatch.setenv("PDK_ROOT", str(root))
    _stub_yosys_success(
        monkeypatch,
        supports_dont_use=supports_dont_use,
        module_stats={
            "num_cells": 8,
            "num_cells_by_type": {
                f"{library}__dlyc_2": 1,
                f"{library}__buf_1": 4,
                f"{library}__dlya_1": 3,
            },
        },
    )
    (tmp_path / ".git").mkdir()
    _write(tmp_path / "gcd.v", "module gcd; endmodule\n")
    constraints = {"dont_use_mode": mode}
    if mode == "replace":
        constraints["dont_use"] = ["*__buf_8"]
        liberty = next(root.rglob("*.lib"))
        head, _, tail = liberty.read_text().rpartition("}")
        liberty.write_text(f"{head} cell ({library}__buf_8) {{ }}\n}}{tail}")
    request = _write_request(
        tmp_path / "request.json",
        _base_request(
            pdk={"cell_library": library, "corner": "tt_025C_5v00"},
            constraints=constraints,
        ),
    )

    warnings = synthesize.run_synthesize(request)["warnings"]

    if reason is None:
        assert "delay_cell_mapped" not in warnings["by_category"]
        return
    assert warnings["by_category"]["delay_cell_mapped"] == 1
    (text,) = [
        entry["text"]
        for entry in warnings["representatives"]
        if entry["category"] == "delay_cell_mapped"
    ]
    assert f"{library}__dlya_1 (3), {library}__dlyc_2 (1)" in text
    assert f"{library}__buf_1" not in text
    assert reason in text


def _installed_library(
    library: str, corner: str, preferred_variant: str
) -> tuple[str, str] | None:
    """(pdk root, variant) of an install shipping ``library`` at ``corner``."""
    found = []
    for install in pdk.list_pdks()["installs"]:
        for variant in install["variants"]:
            try:
                libraries = pdk_cells.list_cell_libraries(
                    variant=variant["name"], root=install["root"]
                )["libraries"]
            except pdk.PdkNotFoundError:
                continue
            if any(
                entry["name"] == library and corner in entry["corners"]
                for entry in libraries
            ):
                found.append((install["root"], variant["name"]))
    return min(found, key=lambda rv: rv[1] != preferred_variant, default=None)


# The reported datapath is 64 bits wide on gf180mcu and 128 on sky130.
_DATAPATH_RTL = """\
module d64(input clk, input [2:0] op, input [{msb}:0] a, input [{msb}:0] b,
           output reg [{msb}:0] q, output reg z);
  reg [2:0] o; reg [{msb}:0] x,y;
  always @(posedge clk) begin o<=op; x<=a; y<=b;
    case(o) 0:q<=x+y; 1:q<=x-y; 2:q<=x&y; 3:q<=x|y; 4:q<=x^y; 5:q<=x<<y[3:0];
            default:q<=y; endcase
    z <= ^q; end
endmodule
"""


def test_installed_gf180_requires_the_requested_corner(tmp_path, monkeypatch):
    library = "gf180mcu_fd_sc_mcu9t5v0"
    isolate_pdk_search_space(monkeypatch, tmp_path)
    root = tmp_path / "install"
    _make_pdk_install(
        root,
        "gf180mcuD",
        cell_library=library,
        corners=(("tt_025C_5v00", 1.0, 25.0, 5.0),),
    )
    monkeypatch.setenv("PDK_ROOT", str(root))

    assert _installed_library(library, "tt_025C_5v00", "gf180mcuD") == (
        str(root),
        "gf180mcuD",
    )
    assert _installed_library(library, "ss_125C_4v50", "gf180mcuD") is None


def _run_reproduction(
    tmp_path, monkeypatch, library, corner, *, variant, width, **request_fields
):
    """Map the issue's reproduction with real Yosys, or skip."""
    located = _installed_library(library, corner, variant)
    if located is None:
        pytest.skip(f"no PDK install ships {library} at {corner}")
    monkeypatch.setenv("PDK_ROOT", located[0])
    monkeypatch.setenv("PDK", located[1])
    (tmp_path / ".git").mkdir()
    _write(tmp_path / "d64.v", _DATAPATH_RTL.format(msb=width - 1))
    request = _write_request(
        tmp_path / "request.json",
        _base_request(
            sources=["d64.v"],
            hdl_toplevel="d64",
            pdk={"cell_library": library, "corner": corner},
            **request_fields,
        ),
    )
    return synthesize.run_synthesize(request)


def _run_gf180_reproduction(tmp_path, monkeypatch, library):
    return _run_reproduction(
        tmp_path,
        monkeypatch,
        library,
        "ss_125C_4v50",
        variant="gf180mcuD",
        width=64,
        constraints={
            "clock_period_ns": 5,
            "abc_constr": {"driving_cell": f"{library}__buf_2", "load_ff": 13.43},
        },
    )


_needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)


@_needs_yosys
@pytest.mark.parametrize("library", _LIBRARIES)
def test_reproduction_maps_no_delay_cell_real_yosys(
    tmp_path: Path, monkeypatch, library
):
    report = _run_gf180_reproduction(tmp_path, monkeypatch, library)

    if report["cell_exclusions"]["engine_supports_dont_use"] is False:
        pytest.skip("this Yosys build's abc has no -dont_use")
    mapped = report["instance_counts_by_type"]
    assert mapped
    assert not [cell for cell in mapped if "__dly" in cell]
    assert "delay_cell_mapped" not in report["warnings"]["by_category"]


@_needs_yosys
def test_reproduction_without_dont_use_support_warns_real_yosys(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(synthesize, "_abc_supports_dont_use", lambda: False)

    report = _run_gf180_reproduction(tmp_path, monkeypatch, "gf180mcu_fd_sc_mcu9t5v0")

    delay_cells = [c for c in report["instance_counts_by_type"] if "__dly" in c]
    if not delay_cells:
        pytest.skip("this Yosys build maps no delay cell from the reproduction")
    assert report["cell_exclusions"]["effective"] == []
    (text,) = [
        entry["text"]
        for entry in report["warnings"]["representatives"]
        if entry["category"] == "delay_cell_mapped"
    ]
    assert all(cell in text for cell in delay_cells)


@_needs_yosys
def test_sky130_slow_corner_maps_no_delay_cells(tmp_path, monkeypatch):
    library = "sky130_fd_sc_hd"
    report = _run_reproduction(
        tmp_path,
        monkeypatch,
        library,
        "ss_100C_1v60",
        variant="sky130A",
        width=128,
        synthesis={"flatten": True},
        constraints={
            "abc_constr": {"driving_cell": f"{library}__buf_1", "load_ff": 33.442}
        },
    )
    if report["cell_exclusions"]["engine_supports_dont_use"] is False:
        pytest.skip("this Yosys build's abc has no -dont_use")
    mapped = report["instance_counts_by_type"]
    assert mapped
    delay_prefixes = tuple(
        f"{library}__{family}" for family in ("dlygate", "dlymetal", "clkdlybuf")
    )
    assert [cell for cell in mapped if cell.startswith(delay_prefixes)] == []
