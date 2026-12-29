"""gf180mcu delay cells are excluded from mapping by default (issue #12036).

The exclusion is synthesis-only: ``klt place-and-route`` turns the shared
table into ``set_dont_use``, which would also take the delay cells away from
``repair_timing -hold``. Stubbed tests cover the request contract; the live
one maps the issue's reproduction and skips without ``yosys`` and a gf180mcu
install.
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


def _installed_gf180(library: str) -> tuple[str, str] | None:
    """(pdk root, variant) of an install shipping ``library``, preferring D."""
    found = []
    for install in pdk.list_pdks()["installs"]:
        for variant in install["variants"]:
            try:
                libraries = pdk_cells.list_cell_libraries(
                    variant=variant["name"], root=install["root"]
                )["libraries"]
            except pdk.PdkNotFoundError:
                continue
            if any(entry["name"] == library for entry in libraries):
                found.append((install["root"], variant["name"]))
    return min(found, key=lambda rv: rv[1] != "gf180mcuD", default=None)


# The issue's reproduction. On mcu9t5v0 at the slow corner, Yosys 0.67 maps
# five `dlya` cells from it when nothing excludes them.
_D64_RTL = """\
module d64(input clk, input [2:0] op, input [63:0] a, input [63:0] b,
           output reg [63:0] q, output reg z);
  reg [2:0] o; reg [63:0] x,y;
  always @(posedge clk) begin o<=op; x<=a; y<=b;
    case(o) 0:q<=x+y; 1:q<=x-y; 2:q<=x&y; 3:q<=x|y; 4:q<=x^y; 5:q<=x<<y[3:0];
            default:q<=y; endcase
    z <= ^q; end
endmodule
"""


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed")
@pytest.mark.parametrize("library", _LIBRARIES)
def test_reproduction_maps_no_delay_cell_real_yosys(
    tmp_path: Path, monkeypatch, library
):
    located = _installed_gf180(library)
    if located is None:
        pytest.skip(f"no PDK install ships {library}")
    monkeypatch.setenv("PDK_ROOT", located[0])
    monkeypatch.setenv("PDK", located[1])
    (tmp_path / ".git").mkdir()
    _write(tmp_path / "d64.v", _D64_RTL)
    request = _write_request(
        tmp_path / "request.json",
        _base_request(
            sources=["d64.v"],
            hdl_toplevel="d64",
            pdk={"cell_library": library, "corner": "ss_125C_4v50"},
            constraints={
                "clock_period_ns": 5,
                "abc_constr": {"driving_cell": f"{library}__buf_2", "load_ff": 13.43},
            },
        ),
    )

    report = synthesize.run_synthesize(request)

    if report["cell_exclusions"]["engine_supports_dont_use"] is False:
        pytest.skip("this Yosys build's abc has no -dont_use")
    mapped = report["instance_counts_by_type"]
    assert mapped
    assert not [cell for cell in mapped if "__dly" in cell]
