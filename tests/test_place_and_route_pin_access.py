"""Standard-cell pin-access pre-flight (issue #10010, parent #10008 gap 2).

A ``request.library.route_layers`` cap that starts the signal range two or
more layers above the pin layer changes how OpenROAD reaches every such
pin: the detailed router has to stack vias through the closed layer, and
its global-route guides may miss some pins. Whether that contributed to
the ``DRT-0218`` abort on #10008's ~124k-instance block is unknown. The
pre-flight reads the resolved cell LEF and warns; it never refuses, and it
must stay silent on every working configuration -- above all each
platform's default range, which reserves exactly one layer below the range
for pin access (sky130hd ``met1``-``met5`` over ``li1`` pins). The synthetic
LEFs below mirror those real shapes; the measured sky130hd figures (1,707
``li1`` signal pins, 56 ``met1``; both live probes routed clean under
``met2``-``met5``) are recorded in ``place_and_route_pin_access.py``.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.lef_header import read_lef_macro_pin_ports
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.place_and_route_hints import pin_access_hint
from klayout_tools.place_and_route_pin_access import (
    pin_access_risk,
    pin_access_warning,
    pin_access_warnings,
)
from klayout_tools.place_and_route_request import _validate_io, _validate_library
from test_place_and_route import (
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SKY130 = "sky130_fd_sc_hd"
_HEADLINE = "standard-cell pin access at risk (issue #10010)"
_MET2_MET5 = {"route_layers": {"low": "met2", "high": "met5"}}
_DRT_0218 = "[ERROR DRT-0218] Guide is not connected to design for net _055_\n"


def _pin(name, layers, *, use="SIGNAL", geometry="RECT 0.14 0.07 0.34 0.27"):
    return (
        f"  PIN {name}\n"
        "    DIRECTION INOUT ;\n"
        f"    USE {use} ;\n"
        "    PORT\n"
        + "".join(f"      LAYER {layer} ;\n        {geometry} ;\n" for layer in layers)
        + "    END\n"
        f"  END {name}\n"
    )


def _lef(tmp_path, *macros, name="merged.lef") -> str:
    return _write(
        tmp_path / name,
        "VERSION 5.7 ;\n"
        + "".join(
            f"MACRO {cell}\n  CLASS CORE ;\n  SIZE 1.38 BY 2.72 ;\n{pins}END {cell}\n"
            for cell, pins in macros
        )
        + "END LIBRARY\n",
    )


def _buf(pins):
    return (f"{_SKY130}__buf_1", pins)


_LI1_PINS = _pin("A", ["li1"]) + _pin("X", ["li1"])
_RAILS = _pin("VPWR", ["met1"], use="POWER") + _pin("VGND", ["met1"], use="GROUND")


def test_excluded_access_warns_naming_range_layer_and_correction(tmp_path):
    lef = _lef(tmp_path, _buf(_LI1_PINS))
    lib = _validate_library(_MET2_MET5)

    risk = pin_access_risk(_SKY130, lib, lef)

    assert risk is not None
    assert risk.layer_range == "met2-met5"
    assert risk.pin_layers == ("li1",)
    assert risk.cell_count == 1
    assert risk.example == (f"{_SKY130}__buf_1", "A")
    assert risk.closed_layers == ("met1",)
    assert risk.suggested_range == "met1-met5"
    (warning,) = pin_access_warnings(_SKY130, lib, lef)
    assert warning == pin_access_warning(risk)
    for fragment in (
        _HEADLINE,
        "signal routing range met2-met5 for cell_library 'sky130_fd_sc_hd'",
        "excludes met1. Affected cells (1) have signal pins confined to li1 "
        "(e.g. sky130_fd_sc_hd__buf_1 A)",
        "stacking vias through excluded routing layers",
        "the narrowed range may contribute to DRT-0218",
        'request.library.route_layers {"low": "met1", "high": "met5"}',
    ):
        assert fragment in warning, fragment


@pytest.mark.parametrize(
    ("cell_library", "pin_layer", "supply_library"),
    [
        (_SKY130, "li1", False),
        ("gf180mcu_fd_sc_mcu9t5v0", "Metal1", False),
        ("gf180mcu_fd_sc_mcu7t5v0", "Metal1", False),
        ("sg13g2_stdcell", "Metal1", False),
        ("asap7sc7p5t_28_R", "M1", True),
    ],
)
def test_platform_default_range_stays_silent(
    tmp_path, cell_library, pin_layer, supply_library
):
    # Each default reserves the layer the cells pin out on for access.
    lef = _lef(tmp_path, _buf(_LI1_PINS.replace("li1", pin_layer)))
    library = _validate_library(None, cell_library) if supply_library else None

    assert pin_access_risk(cell_library, library, lef) is None
    assert pin_access_warnings(cell_library, library, lef) == []


def test_pin_one_layer_below_a_narrowed_range_is_reachable(tmp_path):
    lib = _validate_library(_MET2_MET5)

    assert (
        pin_access_risk(_SKY130, lib, _lef(tmp_path, _buf(_pin("A", ["met1"])))) is None
    )
    assert (
        pin_access_risk(_SKY130, lib, _lef(tmp_path, _buf(_pin("A", ["met2"])))) is None
    )
    # met1 is fine as the pin layer but its rail neighbours are still P/G.
    assert pin_access_risk(_SKY130, lib, _lef(tmp_path, _buf(_RAILS))) is None


def test_multilayer_pin_with_a_shape_in_range_is_not_flagged(tmp_path):
    lib = _validate_library(_MET2_MET5)
    probed = _buf(_pin("A", ["li1", "met2"]) + _pin("X", ["li1", "met3", "met4"]))
    assert pin_access_risk(_SKY130, lib, _lef(tmp_path, probed)) is None
    # Flagged per pin: the in-range sibling does not clear a li1-only pin.
    mixed = _buf(_pin("A", ["li1", "met2"]) + _pin("Y", ["li1"]))
    risk = pin_access_risk(_SKY130, lib, _lef(tmp_path, mixed))
    assert risk is not None
    assert risk.example == (f"{_SKY130}__buf_1", "Y")


@pytest.mark.parametrize("use", ["POWER", "GROUND", "NC", "power"])
def test_non_signal_pins_are_not_flagged(tmp_path, use):
    lib = _validate_library(_MET2_MET5)
    lef = _lef(tmp_path, _buf(_pin("VPWR", ["li1"], use=use)))

    assert pin_access_risk(_SKY130, lib, lef) is None


@pytest.mark.parametrize("use", ["SIGNAL", "CLOCK", "ANALOG", "RESET", "SCAN"])
def test_every_signal_use_is_flagged(tmp_path, use):
    lib = _validate_library(_MET2_MET5)
    lef = _lef(tmp_path, _buf(_pin("A", ["li1"], use=use)))

    assert pin_access_risk(_SKY130, lib, lef) is not None


def test_unknown_layer_and_unparsed_geometry_are_not_flagged(tmp_path):
    lib = _validate_library(_MET2_MET5)
    for pins in (
        _pin("A", ["nwell"]),
        _pin("A", ["li1", "nwell"]),
        _pin("A", ["li1"], geometry="PATH 0.14 0.07 0.34 0.27"),
        "  PIN A\n    USE SIGNAL ;\n  END A\n",
    ):
        assert pin_access_risk(_SKY130, lib, _lef(tmp_path, _buf(pins))) is None
    assert (
        pin_access_risk(_SKY130, lib, _write(tmp_path / "empty.lef", "# merged\n"))
        is None
    )


@pytest.mark.parametrize(
    "geometry",
    [
        "PATH 0.1 0.1 1.0 0.1",
        "POLYGON MASK 1 0 0 1 0 1 1 0 1",
        "VIA 0.1 0.1 via1",
    ],
)
@pytest.mark.parametrize(
    "port_break",
    ["", "    END\n    PORT\n", "    END\n    PORT CLASS CORE ;\n"],
    ids=["same-port", "second-port", "second-port-inline-class"],
)
def test_other_geometry_prevents_a_partial_pin_warning(tmp_path, geometry, port_break):
    pin = (
        "  PIN A\n    USE SIGNAL ;\n    PORT\n"
        "      LAYER li1 ; RECT 0 0 1 1 ;\n"
        f"{port_break}      LAYER met2 ; {geometry} ;\n"
        "    END\n  END A\n"
    )
    lib = _validate_library(_MET2_MET5)
    assert pin_access_risk(_SKY130, lib, _lef(tmp_path, _buf(pin))) is None
    risk = pin_access_risk(_SKY130, lib, _lef(tmp_path, _buf(pin + _pin("Y", ["li1"]))))
    assert risk is not None
    assert risk.example == (f"{_SKY130}__buf_1", "Y")


@pytest.mark.parametrize(
    "opening",
    ["\n    PORT\n      ", " PORT\n      ", " PORT "],
    ids=["next-line", "inline", "inline-layer"],
)
def test_in_range_first_port_prevents_warning_regardless_of_whitespace(
    tmp_path, opening
):
    pin = (
        f"  PIN A\n    USE SIGNAL ;{opening}LAYER met2 ; RECT 0 0 1 1 ;\n"
        "    END\n    PORT\n"
        "      LAYER li1 ; RECT 0 0 1 1 ;\n"
        "    END\n  END A\n"
    )
    lef = _lef(tmp_path, _buf(pin), ("LOW_ONLY", _pin("Y", ["li1"])))
    boxes = read_lef_macro_pin_ports(lef)[f"{_SKY130}__buf_1"]["A"]
    assert [box["layer"] for box in boxes] == ["met2", "li1"]
    risk = pin_access_risk(_SKY130, _validate_library(_MET2_MET5), lef)
    assert risk is not None
    assert risk.cell_count == 1
    assert risk.example == ("LOW_ONLY", "Y")


def test_unverified_library_and_unreadable_lef_skip(tmp_path):
    lef = _lef(tmp_path, _buf(_LI1_PINS))
    lib = _validate_library(_MET2_MET5)

    assert pin_access_risk("acme_fd_sc_hd", lib, lef) is None
    assert (
        pin_access_risk(
            _SKY130,
            _validate_library({"route_layers": {"low": "m2", "high": "m5"}}),
            lef,
        )
        is None
    )
    assert pin_access_risk(_SKY130, lib, None) is None
    assert pin_access_risk(_SKY130, lib, str(tmp_path / "absent.lef")) is None


@pytest.mark.parametrize("target_stage", ["floorplan", "place", "cts"])
def test_pre_route_target_stage_does_not_warn(tmp_path, target_stage):
    assert (
        pin_access_warnings(
            _SKY130,
            _validate_library(_MET2_MET5),
            _lef(tmp_path, _buf(_LI1_PINS)),
            target_stage,
        )
        == []
    )


@pytest.mark.parametrize(
    ("pin_a_layers", "suggested_low"),
    [(["li1"], "met1"), (["li1", "met1"], "met2")],
)
def test_suggested_range_restores_access_to_every_pin(
    tmp_path, pin_a_layers, suggested_low
):
    lib = _validate_library({"route_layers": {"low": "met3", "high": "met4"}})
    lef = _lef(
        tmp_path,
        _buf(_pin("A", pin_a_layers)),
        (f"{_SKY130}__buf_2", _pin("A", ["met1"])),
    )

    risk = pin_access_risk(_SKY130, lib, lef)

    assert risk is not None
    assert risk.pin_layers == ("li1", "met1")
    assert risk.cell_count == 2
    assert risk.closed_layers == ("met1", "met2")
    assert risk.suggested_range == f"{suggested_low}-met4"
    correction = json.loads(
        pin_access_warning(risk).split("request.library.route_layers ")[1]
    )
    assert correction == {"low": suggested_low, "high": "met4"}
    assert (
        pin_access_warnings(
            _SKY130, _validate_library({"route_layers": correction}), lef
        )
        == []
    )


def test_io_layer_range_check_is_unchanged_alongside_the_warning(tmp_path):
    # The top-level I/O check (#2473/#4802) still rejects on its own terms.
    lib = _validate_library(_MET2_MET5)
    io = {"layer_h": "met3", "layer_v": "met2"}
    assert _validate_io(io, _SKY130, lib) == io
    with pytest.raises(PlaceAndRouteError, match=r"layer_v 'met1'.*met2-met5"):
        _validate_io({"layer_h": "met3", "layer_v": "met1"}, _SKY130, lib)
    assert pin_access_risk(_SKY130, lib, _lef(tmp_path, _buf(_LI1_PINS))) is not None


def test_pin_access_hint_needs_route_drt_0218_and_a_flagged_risk():
    assert pin_access_hint("route", _DRT_0218, ["W"]) == (
        "possible DRT-0218 cause, flagged at pre-flight: W"
    )
    assert pin_access_hint("place", _DRT_0218, ["W"]) is None
    assert pin_access_hint("route", "[ERROR GRT-0116] congestion\n", ["W"]) is None
    assert pin_access_hint("route", _DRT_0218, []) is None


def test_engine_error_message_carries_the_hint_only_with_drt_0218():
    failed = fake_completed(returncode=1, stdout=_DRT_0218)
    bare = (
        "openroad 'route' stage failed: "
        "[ERROR DRT-0218] Guide is not connected to design for net _055_"
    )

    assert place_and_route._engine_error_message("route", failed, pin_access=["W"]) == (
        bare + " -- possible DRT-0218 cause, flagged at pre-flight: W"
    )
    assert place_and_route._engine_error_message("route", failed) == bare
    other = fake_completed(returncode=1, stdout="[ERROR GRT-0116] congestion\n")
    assert "DRT-0218" not in place_and_route._engine_error_message(
        "route", other, pin_access=["W"]
    )


# --------------------------------------------------------------------------- #
# Through the orchestrator, with a stubbed engine
# --------------------------------------------------------------------------- #


_CELL_LEF = (
    "VERSION 5.7 ;\nMACRO sky130_fd_sc_hd__buf_1\n  CLASS CORE ;\n"
    "  SIZE 1.38 BY 2.72 ;\n{pins}END sky130_fd_sc_hd__buf_1\nEND LIBRARY\n"
)


def _setup(tmp_path, monkeypatch, *, lef_pins, **request_overrides) -> str:
    request_path = _setup_success_env(tmp_path, monkeypatch, **request_overrides)
    cell_lef = (
        tmp_path
        / "install"
        / "sky130A"
        / "libs.ref"
        / _SKY130
        / "lef"
        / f"{_SKY130}.lef"
    )
    _write(cell_lef, _CELL_LEF.format(pins=lef_pins))
    return request_path


def _stub_success(monkeypatch) -> None:
    """The shared engine stub plus the DEF->GDS merge stub every full-route
    test in ``test_place_and_route.py`` pairs it with (the merge needs a real
    DEF, which the stubbed engine never writes)."""
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)


def _stub_route_abort(monkeypatch, route_stdout):
    _stub_success(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[:2] != ["openroad", "-version"] and cmd[-1].endswith("_route.tcl"):
            return fake_completed(returncode=1, stdout=route_stdout)
        return succeeding(cmd, **kwargs)

    monkeypatch.setattr(place_and_route.subprocess, "run", fake_run)


def test_run_warns_on_stderr_before_the_stages_and_echoes_in_the_report(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup(
        tmp_path, monkeypatch, lef_pins=_LI1_PINS + _RAILS, library=_MET2_MET5
    )
    _stub_success(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert report["status"] == "ok"
    (warning,) = [w for w in report["warnings"] if w.startswith(_HEADLINE)]
    assert "signal pins confined to li1 (e.g. sky130_fd_sc_hd__buf_1 A)" in warning
    err = capsys.readouterr().err
    assert f"klt place-and-route: warning: {warning}" in err


def test_run_with_the_default_range_is_silent(tmp_path, monkeypatch, capsys):
    request_path = _setup(tmp_path, monkeypatch, lef_pins=_LI1_PINS + _RAILS)
    _stub_success(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert not any(w.startswith(_HEADLINE) for w in report["warnings"])
    assert _HEADLINE not in capsys.readouterr().err


def test_route_abort_on_drt_0218_carries_the_diagnosis(tmp_path, monkeypatch, capsys):
    request_path = _setup(
        tmp_path, monkeypatch, lef_pins=_LI1_PINS + _RAILS, library=_MET2_MET5
    )
    _stub_route_abort(monkeypatch, _DRT_0218)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        place_and_route.run_place_and_route(request_path)

    message = str(excinfo.value)
    assert message.startswith("openroad 'route' stage failed: [ERROR DRT-0218]")
    assert f"-- possible DRT-0218 cause, flagged at pre-flight: {_HEADLINE}" in message
    assert '{"low": "met1", "high": "met5"}' in message
    # The pre-flight line was already on stderr before the route stage ran.
    assert f"klt place-and-route: warning: {_HEADLINE}" in capsys.readouterr().err


def test_route_abort_without_drt_0218_keeps_the_error_message_unchanged(
    tmp_path, monkeypatch
):
    request_path = _setup(
        tmp_path, monkeypatch, lef_pins=_LI1_PINS + _RAILS, library=_MET2_MET5
    )
    _stub_route_abort(
        monkeypatch, "[ERROR GRT-0116] Global routing finished with congestion.\n"
    )

    with pytest.raises(PlaceAndRouteError) as excinfo:
        place_and_route.run_place_and_route(request_path)

    assert "possible DRT-0218 cause" not in str(excinfo.value)


def test_cli_json_route_abort_keeps_stderr_a_single_envelope(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup(
        tmp_path, monkeypatch, lef_pins=_LI1_PINS + _RAILS, library=_MET2_MET5
    )
    _stub_route_abort(monkeypatch, _DRT_0218)

    exit_code = main(["place-and-route", request_path, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    # A deferred warning line ahead of the envelope would break this parse
    # (issue #6935); the diagnosis travels inside the envelope instead.
    error = json.loads(captured.err)["error"]
    assert "possible DRT-0218 cause" in error["message"]
    assert _HEADLINE in error["message"]


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_success_prints_the_pin_warning_once(tmp_path, monkeypatch, capsys, fmt):
    request_path = _setup(
        tmp_path, monkeypatch, lef_pins=_LI1_PINS + _RAILS, library=_MET2_MET5
    )
    _stub_success(monkeypatch)

    exit_code = main(["place-and-route", request_path, "--format", fmt])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err.count(f"klt place-and-route: warning: {_HEADLINE}") == 1
    if fmt == "json":
        report = json.loads(captured.out)
        assert sum(w.startswith(_HEADLINE) for w in report["warnings"]) == 1


def test_cli_prints_each_corners_pin_warning_once(tmp_path, monkeypatch, capsys):
    corners = ["tt_025C_1v80", "ss_100C_1v60"]
    _make_pdk_install(tmp_path / "install", "sky130A", corner=corners[1])
    path = _setup(
        tmp_path,
        monkeypatch,
        lef_pins=_LI1_PINS,
        library=_MET2_MET5,
        pdk={"cell_library": _SKY130, "rebuild_corners": corners},
    )
    _stub_success(monkeypatch)

    assert (
        main(["place-and-route", path, "--backend", "local", "--format", "json"]) == 0
    )
    captured = capsys.readouterr()
    assert captured.err.count(_HEADLINE) == len(corners)
    for run in json.loads(captured.out)["corner_runs"]:
        (warning,) = [w for w in run["warnings"] if w.startswith(_HEADLINE)]
        assert (
            f"klt place-and-route: warning: [{run['corner']}] {warning}" in captured.err
        )
