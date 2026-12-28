"""Macro supply pins and same-layer stubs (issue #11122), without OpenROAD.

Request validation, the emitted Tcl, the response block and its warnings, and
where the results land in a stubbed run. The stub geometry is in
``test_place_and_route_macro_pg_stub_tcl.py``, the DEF contact check in
``test_place_and_route_macro_pg_contact.py`` and the real engine in
``test_place_and_route_macro_pg_pins_live.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_macro_pg_pins import (
    attach,
    parse_stub_report,
    response_warnings,
    stub_fields,
    stub_lines,
)
from klayout_tools.place_and_route_power_supplies import supply_probe_lines
from test_place_and_route import _setup_success_env, _stub_openroad_success
from test_place_and_route_macro_pin_tracks import stdout as track_stdout


def _pin(name: str, use: str, layer: str, rect: tuple) -> str:
    box = " ".join(str(value) for value in rect)
    return f"""  PIN {name}
    DIRECTION INOUT ;
    USE {use} ;
    PORT
      LAYER {layer} ;
        RECT {box} ;
    END
  END {name}
"""


def macro_lef(
    pin_layer: str = "Metal2",
    obs_layers: tuple[str, ...] = ("Metal1", "Metal3"),
    *,
    supplies: bool = True,
) -> str:
    """A 20 x 10 block: a supply pin on the left and right edge, obstructed
    on the layers above and below."""
    pins = _pin("A", "SIGNAL", pin_layer, (10.0, 0.0, 10.3, 0.6))
    if supplies:
        pins = (
            _pin("VDD", "POWER", pin_layer, (0.0, 6.0, 0.6, 7.0))
            + _pin("VSS", "GROUND", pin_layer, (19.4, 2.0, 20.0, 3.0))
            + pins
        )
    obs = "".join(
        f"    LAYER {layer} ;\n      RECT 0 0 20 10 ;\n" for layer in obs_layers
    )
    return f"""VERSION 5.8 ;
MACRO pgblk
  CLASS BLOCK ;
  ORIGIN 0 0 ;
  SIZE 20 BY 10 ;
  SYMMETRY X Y R90 ;
{pins}  OBS
{obs}  END
END pgblk
END LIBRARY
"""


def one_line_vdd_lef() -> str:
    """:func:`macro_lef` with the whole VDD declaration on one line, among
    otherwise multi-line pins."""
    head, rest = macro_lef().split("  PIN VDD", 1)
    body, tail = rest.split("END VDD", 1)
    return f"{head}  PIN VDD {' '.join(body.split())} END VDD{tail}"


def _macros(tmp_path: Path, *entries: dict, lef: str | None = None) -> list[dict]:
    """Validated records for ``request.macros`` entries of one ``pgblk``."""
    (tmp_path / "blk.lef").write_text(lef or macro_lef(), encoding="utf-8")
    base = {"instance": "u_blk", "lef": "blk.lef", "x_um": 40, "y_um": 40}
    return place_and_route._validate_macros(
        [{**base, **entry} for entry in entries or ({},)], str(tmp_path)
    )


_POWER = {
    "power_net": "VDD",
    "ground_net": "VSS",
    "straps": [
        {"layer": "Metal1", "width_um": 0.44, "pitch_um": 7.56, "followpins": True},
        {"layer": "Metal2", "width_um": 0.5, "pitch_um": 30},
    ],
}


def _script(macros: list[dict]) -> list[str]:
    power = place_and_route._validate_power(_POWER, "sg13g2_stdcell")
    return place_and_route._power_delivery_lines(power, "sg13g2_stdcell", None, macros)


# -- request ---------------------------------------------------------------- #


def test_record_lists_the_supply_pins_and_defaults_to_no_stubs(tmp_path):
    (macro,) = _macros(tmp_path)

    assert macro["power_ground_pins"] == ["VDD", "VSS"]
    assert macro["power_ground_layers"] == ["Metal2"]
    assert macro["pg_pin_stubs"] is False


@pytest.mark.parametrize("value", [1, "yes", {}])
def test_pg_pin_stubs_must_be_a_boolean(tmp_path, value):
    with pytest.raises(PlaceAndRouteError, match="pg_pin_stubs must be a boolean"):
        _macros(tmp_path, {"pg_pin_stubs": value})


@pytest.mark.parametrize("stubs", [False, True])
def test_a_pin_declared_on_one_line_is_a_supply_pin(tmp_path, stubs):
    lef = one_line_vdd_lef()
    assert any("PIN VDD" in line and "END VDD" in line for line in lef.splitlines())

    (macro,) = _macros(tmp_path, {"pg_pin_stubs": stubs}, lef=lef)

    assert macro["power_ground_pins"] == ["VDD", "VSS"]
    assert macro["power_ground_layers"] == ["Metal2"]
    calls = [line for line in _script([macro]) if line.startswith("klt_pg_stubs [")]
    assert calls == (["klt_pg_stubs [list u_blk VDD u_blk VSS]"] if stubs else [])


def test_a_pin_property_does_not_hide_a_supply_pin(tmp_path):
    """A ``#`` inside a bare property value is not a comment: the ``;`` behind
    it still ends the statement, so the ``USE`` that follows is read."""
    lef = macro_lef().replace(
        "USE POWER ;", "PROPERTY revision rev#2 ;\n    USE POWER ;"
    )

    (macro,) = _macros(tmp_path, {"pg_pin_stubs": True}, lef=lef)

    assert macro["power_ground_pins"] == ["VDD", "VSS"]
    calls = [line for line in _script([macro]) if line.startswith("klt_pg_stubs [")]
    assert calls == ["klt_pg_stubs [list u_blk VDD u_blk VSS]"]


def test_stubs_on_a_macro_without_supply_pins_are_rejected(tmp_path):
    with pytest.raises(PlaceAndRouteError, match="needs a USE POWER/GROUND pin"):
        _macros(tmp_path, {"pg_pin_stubs": True}, lef=macro_lef(supplies=False))


def test_stubs_need_request_power(tmp_path, monkeypatch):
    (tmp_path / "blk.lef").write_text(macro_lef(), encoding="utf-8")
    request = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_blk",
                "lef": "blk.lef",
                "x_um": 40,
                "y_um": 40,
                "pg_pin_stubs": True,
            }
        ],
    )

    with pytest.raises(PlaceAndRouteError, match="pg_pin_stubs needs request.power"):
        run_place_and_route(request)


# -- emitted Tcl ------------------------------------------------------------ #


def _probe() -> list[str]:
    """The supply-pin probe (issue #10923), which closes every powered script."""
    return supply_probe_lines(place_and_route._validate_power(_POWER, "sg13g2_stdcell"))


def test_without_the_option_the_script_is_unchanged(tmp_path):
    (macro,) = _macros(tmp_path, {"pg_pin_stubs": False})
    before_the_field = {
        key: value
        for key, value in macro.items()
        if key not in ("pg_pin_stubs", "power_ground_pins")
    }

    lines = _script([macro])

    assert lines == _script([before_the_field])
    assert lines[lines.index("pdngen") + 1 :] == _probe()
    assert stub_lines([macro]) == []


def test_stubs_are_drawn_right_after_pdngen(tmp_path):
    macros = _macros(
        tmp_path,
        {"pg_pin_stubs": True},
        {"instance": "u_other", "x_um": 40, "y_um": 60},
    )

    lines = _script(macros)

    after = lines[lines.index("pdngen") + 1 :]
    stubs = stub_lines(macros)
    assert after == [*stubs, *_probe()]
    assert "proc klt_pg_stubs {requests} {" in stubs
    assert stubs[-1] == "klt_pg_stubs [list u_blk VDD u_blk VSS]"


def test_instance_names_reach_the_engine_literally(tmp_path):
    macros = _macros(tmp_path, {"instance": r"g\[0\].u", "pg_pin_stubs": True})

    assert stub_lines(macros)[-1] == (
        r"klt_pg_stubs [list g\\\[0\\\].u VDD g\\\[0\\\].u VSS]"
    )


def test_a_stubbed_macro_gets_no_macro_pdn_grid(tmp_path):
    halo = {"halo": 2}

    plain = _script(_macros(tmp_path, halo, lef=macro_lef("Metal1", ())))
    stubbed = _script(
        _macros(tmp_path, {**halo, "pg_pin_stubs": True}, lef=macro_lef("Metal1", ()))
    )

    assert any(line.startswith("define_pdn_grid -macro") for line in plain)
    assert not any(line.startswith("define_pdn_grid -macro") for line in stubbed)


# -- report and response ---------------------------------------------------- #

_DRAWN = "KLT_PG_STUB\tu_blk\tVDD\tdrawn\tVDD\tMetal2\t29.75\t46.0\t40.0\t47.0\t"
_FAILED = (
    "KLT_PG_STUB\tu_blk\tVSS\tfailed\tVSS\tMetal2\t\t\t\t\t"
    "the path on Metal2 is blocked by net VDD"
)


def test_the_stub_report_is_read_from_the_floorplan_stdout():
    stdout = f"[INFO PDN-0001] x\n{_DRAWN}\n{_FAILED}\nKLT_PG_STUB\tcut\n"

    drawn, failed = parse_stub_report(stdout)

    assert drawn == {
        "instance": "u_blk",
        "pin": "VDD",
        "outcome": "drawn",
        "net": "VDD",
        "layer": "Metal2",
        "bbox_um": [29.75, 46.0, 40.0, 47.0],
        "reason": None,
    }
    assert (failed["outcome"], failed["bbox_um"]) == ("failed", None)
    assert failed["reason"].endswith("blocked by net VDD")


def test_only_the_floorplan_stage_carries_the_report():
    completed = fake_completed(stdout=_DRAWN)

    assert stub_fields("route", completed) == {}
    assert stub_fields("floorplan", fake_completed(stdout="")) == {}
    assert stub_fields("floorplan", completed)["macro_pg_stubs"][0]["pin"] == "VDD"


@pytest.mark.parametrize("power,macros", [(None, ["m"]), ({}, [])])
def test_the_block_is_null_without_power_or_macros(power, macros):
    power_info: dict = {}

    attach(power_info, power, macros, [], None, "tech.lef")

    assert power_info == {"macro_pg_pins": None}
    assert response_warnings(power_info) == []


def test_a_requested_pin_the_engine_did_not_report_is_a_failure(tmp_path):
    macros = _macros(tmp_path, {"pg_pin_stubs": True})
    stages = [{"macro_pg_stubs": parse_stub_report(_DRAWN)}]
    power_info: dict = {}

    attach(power_info, _POWER, macros, stages, None, "tech.lef")

    block = power_info["macro_pg_pins"]
    assert [(e["pin"], e["outcome"]) for e in block["stubs"]] == [
        ("VDD", "drawn"),
        ("VSS", "failed"),
    ]
    failed, unmeasured = response_warnings(power_info)
    assert "u_blk.VSS (the floorplan stage reported no result" in failed
    assert "was not measured: no DEF is written at this stage" in unmeasured


def test_untouched_pins_are_named_in_one_warning():
    untouched = [{"instance": f"u{i}", "pin": "VDD", "net": None} for i in range(12)]
    power_info = {
        "macro_pg_pins": {"status": "measured", "untouched": untouched, "stubs": []}
    }

    (warning,) = response_warnings(power_info)

    assert "u0.VDD; u1.VDD" in warning
    assert "u9.VDD; and 2 more" in warning
    assert "u10.VDD" not in warning


# -- in a run (stubbed engine) ---------------------------------------------- #


def _run(tmp_path, monkeypatch, stage: str, stdout: str, **stub_kwargs) -> dict:
    (tmp_path / "blk.lef").write_text(
        macro_lef("met2", ("met1", "met3")), encoding="utf-8"
    )
    request = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage=stage,
        power={
            "straps": [
                {"layer": "met1", "width_um": 0.48, "pitch_um": 5.44},
                {"layer": "met2", "width_um": 0.48, "pitch_um": 30},
            ]
        },
        macros=[
            {
                "instance": "u_blk",
                "lef": "blk.lef",
                "x_um": 40,
                "y_um": 40,
                "pg_pin_stubs": True,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, **stub_kwargs)
    inner = place_and_route.subprocess.run

    def run(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        if cmd[-1].endswith("_floorplan.tcl"):
            return fake_completed(stdout=f"{stdout}\n{completed.stdout}")
        return completed

    patch_openroad_run(monkeypatch, run)
    return run_place_and_route(request)


def test_a_floorplan_run_reports_the_stubs_and_no_measurement(tmp_path, monkeypatch):
    tracks = track_stdout(
        [("u_blk", "blk", "BLOCK", {"A": True})],
        grid=[
            "KLT_PIN_TRACKS UNITS 1000 5",
            "KLT_PIN_TRACKS LAYER met2 VERTICAL 0",
            "KLT_PIN_TRACKS PATTERN met2 X 50000 2 680",
        ],
        location=(40000, 40000),
        figures={"A": "met2 10000 0 10300 600"},
    )
    report = _run(tmp_path, monkeypatch, "floorplan", f"{_DRAWN}\n{_FAILED}\n{tracks}")

    block = report["power"]["macro_pg_pins"]
    assert (block["status"], block["untouched"]) == ("unmeasured", None)
    assert [entry["outcome"] for entry in block["stubs"]] == ["drawn", "failed"]
    floorplan = report["stages"][0]
    assert floorplan["macro_pg_stubs"] == block["stubs"]
    assert floorplan["macro_pin_tracks"]["off_track_pin_count"] == 0
    assert "macro_pin_gaps" in floorplan
    assert any(
        "could not connect u_blk.VSS (the path on Metal2" in warning
        for warning in report["warnings"]
    )
