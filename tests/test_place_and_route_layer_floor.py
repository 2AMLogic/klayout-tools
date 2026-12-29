"""Pre-flight warning for a signal range below the platform minimum (#10008).

``request.library.route_layers`` may name a layer below the platform's minimum
signal layer (sky130hd ``li1`` below ``met1``). OpenROAD honors that range, so
the warning states the range as requested; it must not claim that the engine
ignores the lower layer.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import place_and_route
from klayout_tools.place_and_route_layer_floor import (
    layer_floor_warnings,
    preflight_layer_floor,
)
from klayout_tools.place_and_route_request import _validate_library
from test_place_and_route import (
    _script_lines,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SKY130 = "sky130_fd_sc_hd"
_HEADLINE = "signal routing below the platform minimum (issue #10008)"


def _library(low, high, cell_library=_SKY130):
    return _validate_library({"route_layers": {"low": low, "high": high}}, cell_library)


@pytest.mark.parametrize(
    ("cell_library", "low", "high", "minimum", "corrected_high"),
    [
        (_SKY130, "li1", "met5", "met1", "met5"),
        # The caller's own upper cap survives the correction.
        (_SKY130, "li1", "met3", "met1", "met3"),
        # Nothing at or above the minimum is left: use the platform's top.
        (_SKY130, "li1", "li1", "met1", "met5"),
        ("gf180mcu_fd_sc_mcu9t5v0", "Metal1", "Metal4", "Metal2", "Metal4"),
        ("gf180mcu_fd_sc_mcu7t5v0", "Metal1", "Metal5", "Metal2", "Metal5"),
        ("sg13g2_stdcell", "Metal1", "TopMetal2", "Metal2", "TopMetal2"),
        ("sg13cmos5l_stdcell", "Metal1", "TopMetal1", "Metal2", "TopMetal1"),
        ("asap7sc7p5t_rvt", "M1", "M7", "M2", "M7"),
        ("asap7sc7p5t_28_R", "M1", "M1", "M2", "M7"),
    ],
)
def test_range_below_the_minimum_names_layer_range_and_correction(
    cell_library, low, high, minimum, corrected_high
):
    library = _library(low, high, cell_library)

    (warning,) = layer_floor_warnings(cell_library, library)

    assert warning.startswith(_HEADLINE)
    assert f"effective range {low}-{high} for cell_library '{cell_library}'" in warning
    assert f"includes {low}, below the platform minimum {minimum}" in warning
    correction = json.loads(warning.split("request.library.route_layers ")[1])
    assert correction == {"low": minimum, "high": corrected_high}
    # Applying the correction silences the warning.
    corrected = _library(correction["low"], correction["high"], cell_library)
    assert layer_floor_warnings(cell_library, corrected) == []


@pytest.mark.parametrize(
    ("cell_library", "library"),
    [
        (_SKY130, None),
        (_SKY130, _library("met1", "met5")),
        (_SKY130, _library("met2", "met5")),
        ("gf180mcu_fd_sc_mcu9t5v0", None),
        ("gf180mcu_fd_sc_mcu7t5v0", None),
        ("sg13g2_stdcell", None),
        ("sg13cmos5l_stdcell", None),
        ("asap7sc7p5t_rvt", _validate_library(None, "asap7sc7p5t_rvt")),
        # No opinion: unknown library, foreign layer names, reversed range.
        ("acme_fd_sc_hd", None),
        ("acme_fd_sc_hd", _library("li1", "met5")),
        (_SKY130, _library("li1", "m5")),
        (_SKY130, _library("met5", "li1")),
    ],
)
def test_valid_ranges_and_unknown_libraries_are_silent(cell_library, library, capsys):
    assert preflight_layer_floor(cell_library, library) == []
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("target_stage", ["floorplan", "route"])
def test_run_warns_on_stderr_and_in_the_report_without_changing_the_range(
    tmp_path, monkeypatch, capsys, target_stage
):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        library={"route_layers": {"low": "li1", "high": "met5"}},
        target_stage=target_stage,
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert report["status"] == "ok"
    (warning,) = [w for w in report["warnings"] if w.startswith(_HEADLINE)]
    assert f"klt place-and-route: warning: {warning}" in capsys.readouterr().err
    if target_stage == "route":
        assert "set_routing_layers -signal li1-met5" in _script_lines(
            _stage_script(request_path, "route")
        )


def test_warning_is_announced_before_the_first_stage(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        library={"route_layers": {"low": "li1", "high": "met5"}},
    )

    def fail_first_stage(*args, **kwargs):
        raise RuntimeError("stage started")

    monkeypatch.setattr(place_and_route, "_stage_script_lines", fail_first_stage)
    with pytest.raises(RuntimeError, match="stage started"):
        place_and_route.run_place_and_route(request_path)
    assert _HEADLINE in capsys.readouterr().err


def test_run_with_a_valid_range_is_silent(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        library={"route_layers": {"low": "met1", "high": "met5"}},
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert not any(_HEADLINE in w for w in report["warnings"])
    assert _HEADLINE not in capsys.readouterr().err
