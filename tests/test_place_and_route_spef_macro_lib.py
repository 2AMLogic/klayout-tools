"""The `post_route_spef` OpenSTA session reads every `macros[].lib` (issue #9322).

`_spef_sta_script_lines` seeds a fresh OpenSTA session with `read_db` and the
standard-cell `read_liberty` only, while every stage script reloads each
`request.macros[].lib` after its own `read_db` (issue #2635). A `read_db`
carries no library state, so in the SPEF session a hard macro was an untimed
black box: no arc through it in `spef_sta`, and no `CELL` block for it in the
SDF the same session writes.

Two tiers:

- **Direct script-text tests** on `_spef_sta_script_lines`: one `read_liberty`
  per entry immediately after the standard-cell `read_liberty`, and a
  byte-identical script when there is nothing to add.
- **Stubbed-engine runs** through `run_place_and_route`: the
  `macro_liberty_paths` already resolved for the stage scripts reach that
  session (resolved once, never again), a macro without a `lib` adds no line,
  and the corner-mismatch error stays the one named error.

The OpenSTA session that turns the script into an SDF is stubbed, exactly as
in `tests/test_place_and_route.py`: these tests assert the script text the
real session is handed, not the SDF it would write. The real session is
`tests/test_place_and_route_spef_macro_lib_live.py`.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools import macros as macro_spec
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from test_place_and_route import (
    _script_lines,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write_macro_lef,
    _write_macro_lib,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SPEF_SCRIPT = "pnr_gcd_route_spef.tcl"


def _spef_lines(**overrides) -> list[str]:
    kwargs = {
        "checkpoint_in": "/tmp/x.odb",
        "liberty_path": "/tmp/x.lib",
        "clock_port": "clk",
        "clock_period_ns": 1.1,
        "spef_path": "/tmp/x.spef",
        "net_names": ["_019_"],
    }
    kwargs.update(overrides)
    return pnr_sta._spef_sta_script_lines(**kwargs)


def _liberty_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("read_liberty ")]


def _run_with_spef(root: Path, monkeypatch, **request_overrides) -> tuple[dict, Path]:
    """One stubbed `route` run with `post_route_spef` and `post_route_sdf`,
    returning its report and the `pnr_gcd_route_spef.tcl` it wrote."""
    request_path = _setup_success_env(
        root,
        monkeypatch,
        post_route_spef=True,
        post_route_sdf=True,
        **request_overrides,
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=True)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)
    report = run_place_and_route(request_path)
    assert report["spef_sta"] is not None
    assert report["spef_sta"]["sdf_path"] is not None
    return report, Path(
        os.path.join(
            os.path.dirname(request_path), ".klt", "place-and-route", _SPEF_SCRIPT
        )
    )


def test_no_macro_liberty_paths_leaves_the_spef_script_byte_identical():
    """No `request.macros` never passes the argument; a request whose macros
    all lack a `lib` resolves to `[]`. Both give the pre-#9322 script."""
    before = _spef_lines()

    assert _spef_lines(macro_liberty_paths=None) == before
    assert _spef_lines(macro_liberty_paths=[]) == before
    # The head this function wrote before #9322, pinned: the checkpoint, the
    # standard-cell liberty, then the clock -- nothing read in between.
    assert before[:3] == [
        "read_db /tmp/x.odb",
        "read_liberty /tmp/x.lib",
        ClockConstraints("clk", 1.1).declaration_lines()[0],
    ]
    assert _liberty_lines(before) == ["read_liberty /tmp/x.lib"]


def test_macro_liberties_follow_the_standard_cell_liberty_in_request_order():
    """One `read_liberty` per entry, in request order, immediately after the
    standard-cell `read_liberty` and before anything else the session does."""
    lines = _spef_lines(macro_liberty_paths=["/libs/a_tt.lib", "/libs/b_tt.lib"])

    assert lines[:4] == [
        "read_db /tmp/x.odb",
        "read_liberty /tmp/x.lib",
        "read_liberty /libs/a_tt.lib",
        "read_liberty /libs/b_tt.lib",
    ]
    assert _liberty_lines(lines) == lines[1:4]
    assert lines[4] == ClockConstraints("clk", 1.1).declaration_lines()[0]


def test_stubbed_spef_session_reads_the_same_liberties_as_the_stage_scripts(
    tmp_path, monkeypatch
):
    """The SPEF session's `read_liberty` list is the route stage's own, in the
    same order, and the session has read every macro's timing before it reads
    the SPEF and writes the SDF."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lib(tmp_path / "analog_tt.lib")
    _write_macro_lef(tmp_path / "sram_8x8.lef", "sram_8x8")
    _write_macro_lib(tmp_path / "sram_tt.lib", "sram_8x8")
    report, spef_script = _run_with_spef(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "lib": {"tt_025C_1v80": "analog_tt.lib"},
            },
            {
                "instance": "u_sram",
                "lef": "sram_8x8.lef",
                "x_um": 40.0,
                "y_um": 20.0,
                "lib": {"tt_025C_1v80": "sram_tt.lib"},
            },
        ],
    )
    assert [entry["lib"]["tt_025C_1v80"] for entry in report["macros"]] == [
        str(tmp_path / "analog_tt.lib"),
        str(tmp_path / "sram_tt.lib"),
    ]

    spef = _script_lines(str(spef_script))
    route = _script_lines(str(spef_script.with_name("pnr_gcd_route.tcl")))
    liberties = _liberty_lines(spef)
    assert liberties == _liberty_lines(route)
    assert len(liberties) == 3
    assert liberties[1].endswith("analog_tt.lib")
    assert liberties[2].endswith("sram_tt.lib")
    first = spef.index(liberties[0])
    assert spef[first - 1].startswith("read_db ")
    assert spef[first : first + 3] == liberties
    assert (
        first + 2
        < next(i for i, line in enumerate(spef) if line.startswith("read_spef "))
        < next(i for i, line in enumerate(spef) if line.startswith("write_sdf "))
    )


def test_stubbed_macro_without_lib_leaves_the_spef_script_byte_identical(
    tmp_path, monkeypatch
):
    """A LEF-only macro resolves to no liberty at all, so its SPEF session
    script is the no-macro run's, byte for byte."""
    without_root, lef_only_root = tmp_path / "run_a", tmp_path / "run_b"
    without_root.mkdir()
    lef_only_root.mkdir()
    _write_macro_lef(lef_only_root / "analog_block.lef")
    _, without = _run_with_spef(without_root, monkeypatch)
    _, lef_only = _run_with_spef(
        lef_only_root,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 10.0,
                "y_um": 20.0,
            }
        ],
    )

    # Only the two runs' own output directories differ.
    assert lef_only.read_text(encoding="utf-8").replace(
        str(lef_only_root), str(without_root)
    ) == without.read_text(encoding="utf-8")


def test_stubbed_macro_liberty_is_resolved_once_for_the_nominal_corner(
    tmp_path, monkeypatch
):
    """`place_and_route.py` hands the SPEF session the `macro_liberty_paths`
    it already resolved for the stage scripts; the SPEF session resolves
    nothing again. The post-route sweep resolves each swept corner on its own
    (issue #9340), so it is switched off here (`pdk.sweep_corners: []`): what
    is counted is the nominal resolution alone."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lib(tmp_path / "analog_tt.lib")
    resolutions: list[tuple[str, str | None]] = []
    resolve = macro_spec.macro_lib_for_corner

    def counting(macro, corner, **kwargs):
        resolutions.append((macro["cell"], corner))
        return resolve(macro, corner, **kwargs)

    monkeypatch.setattr(macro_spec, "macro_lib_for_corner", counting)
    _run_with_spef(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": [],
        },
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "lib": {"tt_025C_1v80": "analog_tt.lib"},
            }
        ],
    )

    assert resolutions == [("analog_block", "tt_025C_1v80")]


def test_macro_liberty_corner_mismatch_is_the_same_named_error_with_spef(
    tmp_path, monkeypatch
):
    """A `lib` keyed for another corner fails once, at the existing resolver,
    with the same message whether or not `post_route_spef` was requested --
    before any engine runs."""
    macros = [
        {
            "instance": "u_analog",
            "lef": "analog_block.lef",
            "x_um": 10.0,
            "y_um": 20.0,
            "lib": {"ss_100C_1v60": "analog_ss.lib"},
        }
    ]

    def failure(root: Path, **request_overrides) -> str:
        root.mkdir()
        _write_macro_lef(root / "analog_block.lef")
        _write_macro_lib(root / "analog_ss.lib")
        request_path = _setup_success_env(
            root, monkeypatch, macros=macros, **request_overrides
        )
        with pytest.raises(PlaceAndRouteError) as caught:
            run_place_and_route(request_path)
        return str(caught.value)

    with_spef = failure(tmp_path / "spef", post_route_spef=True, post_route_sdf=True)
    assert with_spef == failure(tmp_path / "plain")
    assert "analog_block" in with_spef
    assert "tt_025C_1v80" in with_spef
    assert "ss_100C_1v60" in with_spef
