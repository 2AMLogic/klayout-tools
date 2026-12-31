"""The post-route corner sweep reads every `macros[].lib` at each swept corner
(issue #9340).

`_corner_sweep_script_lines` seeds the post-route multi-corner sweep with
`read_db` and each swept corner's standard-cell deck. A `read_db` carries no
library state, so a hard macro that declares a `lib` was an untimed black box in
every swept corner's slack, TNS and library-limit verdicts, while every stage
script reloads that `lib` after its own `read_db` (issue #2635).

Two tiers:

- **Direct script-text tests** on `_corner_sweep_script_lines`: one read per
  macro declaring a `lib`, in request order, right after that corner's
  standard-cell deck; the corner-mismatch error; and a byte-identical script
  when there is nothing to add.
- **Stubbed-engine runs** through `run_place_and_route`: the combined
  all-corners session and each per-corner session read the macro liberties, a
  request whose sweep covers a corner the macro `lib` has no entry for fails
  at request validation before any stage script is handed to the engine
  (issue #9346), and `pdk.sweep_corners` naming only keyed corners passes.

The engine is stubbed exactly as in `tests/test_place_and_route.py`: these
tests assert the script text the real session is handed, not the timing it
reports. The real session is
`tests/test_place_and_route_corner_sweep_macro_lib_live.py`, and
`tests/test_place_and_route_corner_sweep_load.py` runs the load commands.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from helpers.sweep_load_fixtures import load_branches
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from test_place_and_route import (
    _make_pdk_install,
    _script_lines,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write_macro_lef,
    _write_macro_lib,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TT, _SS = "tt_025C_1v80", "ss_100C_1v60"

_SWEEP_CORNERS = [
    {"name": _TT, "path": "/pdk/std_tt.lib"},
    {"name": _SS, "path": "/pdk/std_ss.lib"},
]


def _sweep_lines(**overrides) -> list[str]:
    kwargs = {
        "checkpoint_in": "/tmp/x.odb",
        "corners": _SWEEP_CORNERS,
        "io_spec": {"layer_h": "met3", "layer_v": "met2"},
        "clock_port": "clk",
        "clock_period_ns": 1.1,
    }
    kwargs.update(overrides)
    return pnr_sta._corner_sweep_script_lines(**kwargs)


def _macro(cell: str, lib: dict[str, str] | None) -> dict:
    """One validated `request.macros` record, as `_validate_macros` returns it."""
    return {"instance": f"u_{cell}", "cell_name": cell, "lef": None, "lib": lib}


def _liberty_reads(lines: list[str]) -> list[tuple[str, str]]:
    """`(corner, basename)` for each `read_liberty -corner <corner> <path>`."""
    return [
        (line.split()[2], os.path.basename(line.rsplit(" ", 1)[1]))
        for line in load_branches(lines)[0]
        if line.startswith("read_liberty -corner ")
    ]


def _after_loads(lines: list[str]) -> list[str]:
    """The script from the line after its load block."""
    return lines[lines.index("}", lines.index("} else {")) + 1 :]


def _first_clock_line() -> str:
    return ClockConstraints("clk", 1.1).declaration_lines()[0]


# -- direct script text ----------------------------------------------------- #


def test_no_macros_leaves_the_sweep_script_byte_identical():
    """Omitting `macros`, passing `None`, and passing `[]` all give the
    pre-#9340 script: the checkpoint, the corners, one standard-cell deck per
    corner, then the clock -- nothing read in between."""
    before = _sweep_lines()

    assert _sweep_lines(macros=None) == before
    assert _sweep_lines(macros=[]) == before
    assert before[0] == "read_db /tmp/x.odb"
    assert load_branches(before) == (
        [
            f"define_corners {_TT} {_SS}",
            f"read_liberty -corner {_TT} /pdk/std_tt.lib",
            f"read_liberty -corner {_SS} /pdk/std_ss.lib",
        ],
        [
            "read_liberty /pdk/std_tt.lib",
            "read_liberty /pdk/std_ss.lib",
            f"define_scene {_TT} -liberty [list /pdk/std_tt.lib]",
            f"define_scene {_SS} -liberty [list /pdk/std_ss.lib]",
        ],
    )
    assert _after_loads(before)[0] == _first_clock_line()


def test_macro_liberties_follow_each_corners_standard_cell_deck_in_request_order():
    """Two macros at two corners: each corner's standard-cell deck is followed
    by that corner's macro liberties, in request order, and nothing but the
    clock follows the last one. Every read carries `-corner`, since
    `define_corners` already ran (OpenSTA's `STA-482` ordering rule)."""
    macros = [
        _macro(
            "analog_block", {_TT: "/libs/analog_tt.lib", _SS: "/libs/analog_ss.lib"}
        ),
        _macro("sram_8x8", {_TT: "/libs/sram_tt.lib", _SS: "/libs/sram_ss.lib"}),
    ]

    lines = _sweep_lines(macros=macros)

    assert lines[0] == "read_db /tmp/x.odb"
    assert load_branches(lines)[0] == [
        f"define_corners {_TT} {_SS}",
        f"read_liberty -corner {_TT} /pdk/std_tt.lib",
        f"read_liberty -corner {_TT} /libs/analog_tt.lib",
        f"read_liberty -corner {_TT} /libs/sram_tt.lib",
        f"read_liberty -corner {_SS} /pdk/std_ss.lib",
        f"read_liberty -corner {_SS} /libs/analog_ss.lib",
        f"read_liberty -corner {_SS} /libs/sram_ss.lib",
    ]
    assert _after_loads(lines)[0] == _first_clock_line()
    assert not any(line.startswith("read_liberty") for line in _after_loads(lines))


def test_macro_without_lib_adds_no_line():
    """A LEF-only macro contributes nothing, wherever it sits in the request."""
    lef_only = _macro("pad_corner", None)

    assert _sweep_lines(macros=[lef_only]) == _sweep_lines()

    keyed = _macro("analog_block", {"default": "/libs/a.lib"})
    mixed = _sweep_lines(macros=[lef_only, keyed])

    assert mixed == _sweep_lines(macros=[keyed])
    assert load_branches(mixed)[0] == [
        f"define_corners {_TT} {_SS}",
        f"read_liberty -corner {_TT} /pdk/std_tt.lib",
        f"read_liberty -corner {_TT} /libs/a.lib",
        f"read_liberty -corner {_SS} /pdk/std_ss.lib",
        f"read_liberty -corner {_SS} /libs/a.lib",
    ]
    assert _after_loads(mixed)[0] == _first_clock_line()


def test_macro_lib_keyed_only_by_default_is_read_at_every_corner():
    """The reserved `default` key covers every swept corner, as it does for the
    stage scripts."""
    lines = _sweep_lines(macros=[_macro("analog_block", {"default": "/libs/a.lib"})])

    assert _liberty_reads(lines) == [
        (_TT, "std_tt.lib"),
        (_TT, "a.lib"),
        (_SS, "std_ss.lib"),
        (_SS, "a.lib"),
    ]


def test_macro_lib_with_no_entry_for_a_swept_corner_names_macro_and_corner():
    """A `lib` keyed for a corner the sweep does not cover is
    `macro_lib_for_corner`'s own hard error: it names the macro, the first
    swept corner it has nothing for, and the keys that are available."""
    keyed = _macro("analog_block", {"ff_n40C_1v95": "/libs/analog_ff.lib"})

    with pytest.raises(PlaceAndRouteError) as caught:
        _sweep_lines(macros=[keyed])

    message = str(caught.value)
    assert message.startswith("request.macros entry for macro 'analog_block'")
    assert "declares a liberty for ff_n40C_1v95" in message
    assert f"nothing for corner '{_TT}' (and no 'default' entry)" in message


def test_macro_lib_mismatch_names_the_single_swept_corner():
    """The single-corner session shape (`len(corners) == 1`, and every
    per-corner breakdown invocation) resolves against its one corner."""
    keyed = _macro("analog_block", {_TT: "/libs/analog_tt.lib"})

    with pytest.raises(PlaceAndRouteError, match=f"nothing for corner '{_SS}'"):
        _sweep_lines(macros=[keyed], corners=[_SWEEP_CORNERS[1]])
    assert _liberty_reads(
        _sweep_lines(macros=[keyed], corners=[_SWEEP_CORNERS[0]])
    ) == [
        (_TT, "std_tt.lib"),
        (_TT, "analog_tt.lib"),
    ]


# -- stubbed-engine runs ---------------------------------------------------- #


def _output_dir(request_path: str) -> Path:
    return Path(os.path.dirname(request_path)) / ".klt" / "place-and-route"


def _sweep_scripts(request_path: str) -> tuple[list[str], dict[str, list[str]]]:
    """The combined sweep script and each per-corner one, keyed by corner."""
    out = _output_dir(request_path)
    combined = _script_lines(str(out / "pnr_gcd_route_corners.tcl"))
    per_corner = {
        path.name[len("pnr_gcd_route_corner_") : -len(".tcl")]: _script_lines(str(path))
        for path in sorted(out.glob("pnr_gcd_route_corner_*.tcl"))
    }
    return combined, per_corner


def _normalize(text: str, root: Path) -> str:
    """Blank out a run's own directory (and its symlink-resolved spelling)."""
    for prefix in {str(root), str(root.resolve())}:
        text = text.replace(prefix, "<root>")
    return text


def _run_sweep(root: Path, monkeypatch, **request_overrides) -> str:
    """One stubbed `route` run under ``root``, returning its combined sweep
    script with the run's own directory blanked out."""
    request_path = _setup_success_env(root, monkeypatch, **request_overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    run_place_and_route(request_path)
    return _normalize(
        (_output_dir(request_path) / "pnr_gcd_route_corners.tcl").read_text(
            encoding="utf-8"
        ),
        root,
    )


def _record_launched_scripts(monkeypatch) -> list[str]:
    """Wrap the stubbed engine so every script it is asked to run is kept."""
    inner = subprocess.run
    launched: list[str] = []

    def recording(cmd, **kwargs):
        launched.append(os.path.basename(cmd[-1]))
        return inner(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)
    return launched


def _request_macro(cell: str, lef: str, lib: dict | None, *, y: float) -> dict:
    return {
        "instance": f"u_{cell}",
        "lef": lef,
        "x_um": 10.0,
        "y_um": y,
        "lib": lib,
    }


def test_stubbed_sweep_reads_each_corners_macro_lib_in_both_session_kinds(
    tmp_path, monkeypatch
):
    """Through the flow: a two-corner library, a macro keyed per corner, a
    macro keyed only by `default`, and a LEF-only macro. The combined
    all-corners session reads every macro liberty behind its corner's
    standard-cell deck, in request order; so does each corner's own
    single-corner session, reading its corner's decks only."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lef(tmp_path / "sram_8x8.lef", "sram_8x8")
    _write_macro_lef(tmp_path / "pad_corner.lef", "pad_corner")
    _write_macro_lib(tmp_path / f"analog_{_TT}.lib")
    _write_macro_lib(tmp_path / f"analog_{_SS}.lib")
    _write_macro_lib(tmp_path / "sram_any.lib", "sram_8x8")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            _request_macro(
                "analog_block",
                "analog_block.lef",
                {_TT: f"analog_{_TT}.lib", _SS: f"analog_{_SS}.lib"},
                y=20.0,
            ),
            _request_macro(
                "sram_8x8", "sram_8x8.lef", {"default": "sram_any.lib"}, y=40.0
            ),
            _request_macro("pad_corner", "pad_corner.lef", None, y=60.0),
        ],
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SS)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    combined, per_corner = _sweep_scripts(request_path)
    assert set(per_corner) == {_TT, _SS}

    def expected(corner: str) -> list[tuple[str, str]]:
        return [
            (corner, f"sky130_fd_sc_hd__{corner}.lib"),
            (corner, f"analog_{corner}.lib"),
            (corner, "sram_any.lib"),
        ]

    assert _liberty_reads(combined) == [
        *expected(_SS),
        *expected(_TT),
    ]
    for corner, lines in per_corner.items():
        assert _liberty_reads(lines) == expected(corner)
    for corner, lines in ((None, combined), *per_corner.items()):
        corner_names = [_SS, _TT] if corner is None else [corner]
        define_corners, define_scene = load_branches(lines)
        assert define_corners[0] == "define_corners " + " ".join(corner_names)
        # The same decks under the same corners on the `define_scene` side.
        scenes = [line for line in define_scene if line.startswith("define_scene ")]
        assert [line.split()[1] for line in scenes] == corner_names
        for name, line in zip(corner_names, scenes, strict=True):
            paths = line.split("[list ", 1)[1].rstrip("]").split()
            assert [(name, os.path.basename(path)) for path in paths] == expected(name)
    assert [entry["name"] for entry in report["corners"]] == [_SS, _TT]


def test_stubbed_lef_only_macro_leaves_the_sweep_script_byte_identical(
    tmp_path, monkeypatch
):
    """A run whose only macro declares no `lib` writes the same combined sweep
    script as a run with no macros at all, byte for byte."""
    without_root, lef_only_root = tmp_path / "run_a", tmp_path / "run_b"
    without_root.mkdir()
    lef_only_root.mkdir()
    _write_macro_lef(lef_only_root / "analog_block.lef")

    without = _run_sweep(without_root, monkeypatch)
    lef_only = _run_sweep(
        lef_only_root,
        monkeypatch,
        macros=[_request_macro("analog_block", "analog_block.lef", None, y=20.0)],
    )

    assert lef_only == without
    assert _liberty_reads(without.splitlines()) == [
        (_TT, "sky130_fd_sc_hd__tt_025C_1v80.lib")
    ]


@pytest.mark.parametrize("target_stage", ["floorplan", "route"])
def test_stubbed_macro_lib_missing_a_swept_corner_fails_before_any_stage_launches(
    tmp_path, monkeypatch, target_stage
):
    """A `lib` keyed for the nominal corner only, on a library that ships a
    second corner: the run fails at the `macro_lib_for_corner` error naming
    the macro and the uncovered corner during request validation, before any
    stage script is written or handed to the engine -- whatever
    `target_stage` is, since a `--resume` commit made before the fix would be
    invalidated by it (issue #9346)."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lib(tmp_path / "analog_tt.lib")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage=target_stage,
        macros=[
            _request_macro(
                "analog_block", "analog_block.lef", {_TT: "analog_tt.lib"}, y=20.0
            )
        ],
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SS)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    launched = _record_launched_scripts(monkeypatch)

    with pytest.raises(PlaceAndRouteError) as caught:
        run_place_and_route(request_path)

    message = str(caught.value)
    assert "macro 'analog_block'" in message
    assert f"nothing for corner '{_SS}'" in message
    assert "declares a liberty for tt_025C_1v80" in message
    assert [name for name in launched if name.endswith(".tcl")] == []
    assert not list(_output_dir(request_path).glob("*.tcl"))


def test_stubbed_sweep_corners_restricted_to_the_keyed_corner_pass(
    tmp_path, monkeypatch
):
    """The same one-corner `lib` with `pdk.sweep_corners` naming that corner
    only: nothing is swept that the macro has no entry for, so the run
    succeeds and the one-corner sweep reads the macro liberty."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lib(tmp_path / "analog_tt.lib")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": _TT,
            "sweep_corners": [_TT],
        },
        macros=[
            _request_macro(
                "analog_block", "analog_block.lef", {_TT: "analog_tt.lib"}, y=20.0
            )
        ],
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SS)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    combined, per_corner = _sweep_scripts(request_path)
    assert _liberty_reads(combined) == [
        (_TT, "sky130_fd_sc_hd__tt_025C_1v80.lib"),
        (_TT, "analog_tt.lib"),
    ]
    assert per_corner == {}
    assert [entry["name"] for entry in report["corners"]] == [_TT]


def test_stubbed_sweep_corners_empty_sweeps_nothing_and_resolves_no_macro_lib(
    tmp_path, monkeypatch
):
    """`pdk.sweep_corners: []` sweeps no corner, so there is no corner a
    one-corner `lib` could lack an entry for: no error, no sweep script."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lib(tmp_path / "analog_tt.lib")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": _TT,
            "sweep_corners": [],
        },
        macros=[
            _request_macro(
                "analog_block", "analog_block.lef", {_TT: "analog_tt.lib"}, y=20.0
            )
        ],
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SS)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["corners"] == []
    assert not (_output_dir(request_path) / "pnr_gcd_route_corners.tcl").exists()
