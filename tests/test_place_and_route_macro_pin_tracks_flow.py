"""Macro pin figures against routing tracks (issue #10922) through the stage.

Where the report lands in a run: the floorplan stage entry's
``macro_pin_tracks`` field, the ``warnings`` entries, the
``macros[].require_pins_on_track`` opt-in and the generated floorplan
script, with OpenROAD stubbed. ``test_place_and_route_macro_pin_tracks.py``
covers the geometry and the report; the helpers it defines are reused here.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_macro_pin_tracks import (
    OFF_TRACK_CODE,
    parse_pin_track_report,
    pin_track_fields,
    pin_track_probe_lines,
    pin_track_warnings,
    with_require_pins_on_track,
)
from test_place_and_route import _setup_success_env, _stub_openroad_success
from test_place_and_route_macro_pin_tracks import (
    _SIGNALS,
    checked,
    lef,
    macro,
    stdout,
)

# -- the stage field, the warnings and the opt-in ----------------------------- #

_PREFIX = "macro pins off routing tracks (issue #10922): "
_WARNING = (
    _PREFIX
    + "u0 has 1 of 6 checked pins that no routing track crosses (C); the nearest "
    "origin with every pin on a track is offset by (0, -0.025) um. The detailed "
    "router reports such a pin as DRT-0418 and may fail to connect it; "
    "move the macro, or set macros[].require_pins_on_track to fail here "
    "(stages[0].macro_pin_tracks)"
)
_FAILURE = (
    "openroad 'floorplan' stage failed: macro u0 has 1 checked pin(s) that no "
    "routing track crosses (DRT-0418): C. The nearest origin with every pin on a "
    "track is offset by (0, -0.025) um (macros[].require_pins_on_track)"
)


def test_the_floorplan_stage_carries_the_report_and_announces_the_warning(
    tmp_path, capsys
):
    completed = SimpleNamespace(
        stdout=stdout([checked(*_SIGNALS)], location=(1075, 1045))
    )
    record = macro(lef(tmp_path / "blk.lef"), x=1.075, y=1.045)

    fields = pin_track_fields("floorplan", completed, [record])

    assert fields["macro_pin_tracks"]["off_track_pin_count"] == 1
    assert capsys.readouterr().err == f"klt place-and-route: warning: {_WARNING}\n"
    assert pin_track_warnings([fields, {"name": "place"}]) == [_WARNING]
    assert pin_track_warnings([]) == []


def test_only_the_floorplan_stage_carries_the_field(capsys):
    completed = SimpleNamespace(
        stdout=stdout([checked(*_SIGNALS)], location=(1075, 1045))
    )
    assert pin_track_fields("place", completed, []) == {}
    assert pin_track_fields("floorplan", completed, []) == {"macro_pin_tracks": None}
    assert pin_track_fields("floorplan", SimpleNamespace(stdout=None), []) == {
        "macro_pin_tracks": None
    }
    assert capsys.readouterr().err == ""


def test_require_pins_on_track_fails_the_stage_naming_the_macro_and_pins(tmp_path):
    completed = SimpleNamespace(
        stdout=stdout([checked(*_SIGNALS)], location=(1075, 1045))
    )
    record = macro(
        lef(tmp_path / "blk.lef"), x=1.075, y=1.045, require_pins_on_track=True
    )

    with pytest.raises(PlaceAndRouteError) as excinfo:
        pin_track_fields("floorplan", completed, [record])

    error = excinfo.value
    assert error.code == OFF_TRACK_CODE
    assert str(error) == _FAILURE
    assert error.details == {
        "macro_pin_tracks": parse_pin_track_report(completed.stdout, [record])
    }


def test_the_opt_in_fails_nothing_without_evidence(tmp_path, capsys):
    completed = SimpleNamespace(
        stdout=stdout([checked(*_SIGNALS)], location=(1075, 1045))
    )
    on_track = macro(lef(tmp_path / "blk.lef"), require_pins_on_track=True)
    lax = macro(lef(tmp_path / "lax.lef"), x=1.075, y=1.045)
    unmeasured = macro(
        lef(tmp_path / "gone.lef"), x=1.075, y=1.045, require_pins_on_track=True
    )
    blank = SimpleNamespace(stdout="[INFO DRT-0198] Annotate wires.")

    assert (
        pin_track_fields(
            "floorplan",
            SimpleNamespace(stdout=stdout([checked(*_SIGNALS)])),
            [on_track],
        )["macro_pin_tracks"]["off_track_pin_count"]
        == 0
    )
    assert (
        pin_track_fields("floorplan", completed, [lax])["macro_pin_tracks"][
            "off_track_pin_count"
        ]
        == 1
    )
    assert (
        pin_track_fields("floorplan", blank, [unmeasured])["macro_pin_tracks"]["status"]
        == "unmeasured"
    )
    assert "could not run" in capsys.readouterr().err


def test_many_off_track_pins_are_counted_after_eight_named(tmp_path):
    pins = {f"P[{i}]": ("met8", ["RECT 0 0 0.1 0.1"]) for i in range(10)}
    record = macro(lef(tmp_path / "blk.lef", pins), require_pins_on_track=True)
    terms = [("u0", "blk", "BLOCK", {pin: True for pin in pins})]
    text = stdout(terms, figures=dict.fromkeys(pins, "met8 0 0 100 100"))
    block = parse_pin_track_report(text, [record])

    assert block["macros"][0]["off_track_pin_count"] == 10
    (warning,) = pin_track_warnings([{"macro_pin_tracks": block}])
    named = "(P[0], P[1], P[2], P[3], P[4], P[5], P[6], P[7] and 2 more)"
    assert f"{named}; no manufacturing-grid origin" in warning
    with pytest.raises(
        PlaceAndRouteError, match=r"P\[7\] and 2 more\. No manufacturing-grid origin"
    ):
        pin_track_fields("floorplan", SimpleNamespace(stdout=text), [record])


@pytest.mark.parametrize("value", [1, "yes", "false", [True], None])
def test_require_pins_on_track_must_be_a_boolean(value):
    record = {"instance": "u0"}
    raw = [{"instance": "u0", "require_pins_on_track": value}]
    with pytest.raises(
        PlaceAndRouteError,
        match=r"macros\[0\]\.require_pins_on_track must be a boolean",
    ):
        with_require_pins_on_track([record], raw, PlaceAndRouteError)


def test_require_pins_on_track_is_recorded_on_the_validated_macros():
    raw = [
        {"instance": "u0", "require_pins_on_track": True},
        {"instance": "u1", "require_pins_on_track": False},
        {"instance": "u2"},
    ]
    records = [{"instance": entry["instance"]} for entry in raw]

    assert with_require_pins_on_track(records, raw, PlaceAndRouteError) is records

    assert [record.get("require_pins_on_track") for record in records] == [
        True,
        False,
        False,
    ]
    assert with_require_pins_on_track([], None, PlaceAndRouteError) == []


# -- the generated script and the stubbed flow -------------------------------- #


def test_the_probe_is_read_only_and_only_emitted_with_macros():
    assert pin_track_probe_lines([]) == []
    lines = pin_track_probe_lines([macro("blk.lef"), macro("blk.lef", instance="u1")])
    assert lines[-6:] == [
        "if {[catch {",
        "  klt_pin_track_grid",
        "  klt_pin_track_terms [list u0 u1]",
        "} klt_pin_track_error]} {",
        '  puts "KLT_PIN_TRACKS FAILED $klt_pin_track_error"',
        "}",
    ]
    script = "".join(lines)
    assert script.count("{") == script.count("}")
    assert "destroy" not in script


@pytest.mark.usefixtures("real_build_identity_git")
def test_a_floorplan_only_run_reports_the_pins_and_the_opt_in_fails(
    tmp_path, monkeypatch
):
    (tmp_path / ".git").mkdir(exist_ok=True)
    lef(tmp_path / "blk.lef")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[{"instance": "u0", "lef": "blk.lef", "x_um": 1.075, "y_um": 1.045}],
        target_stage="floorplan",
    )
    # Both the preflight and the floorplan probe can warn in the same run.
    monkeypatch.setattr(
        place_and_route,
        "preflight_tap_gap",
        lambda *args, **kwargs: (["tap-gap warning"], None),
    )
    _stub_openroad_success(monkeypatch)
    inner = place_and_route.subprocess.run
    scripts = {}

    def run(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        script = Path(cmd[-1])
        if script.stem.endswith("_floorplan"):
            scripts["floorplan"] = script.read_text(encoding="utf-8").splitlines()
            printed = stdout([checked(*_SIGNALS)], location=(1075, 1045)).splitlines()
            return fake_completed(stdout="\n".join([*printed, completed.stdout]))
        return completed

    patch_openroad_run(monkeypatch, run)
    report = run_place_and_route(request_path)

    entry = report["stages"][0]["macro_pin_tracks"]["macros"][0]
    assert (entry["off_track_pins"], entry["on_track_origin_um"]) == (
        ["C"],
        [1.075, 1.02],
    )
    assert report["warnings"].count("tap-gap warning") == 1
    assert report["warnings"].count(_WARNING) == 1
    floorplan = scripts["floorplan"]
    checkpoint = next(i for i, line in enumerate(floorplan) if "write_db " in line)
    assert floorplan.index("  klt_pin_track_terms [list u0]") > checkpoint
    assert not any("klt_pin_track" in line for line in floorplan[:checkpoint])

    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["macros"][0]["require_pins_on_track"] = True
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")
    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path)
    assert excinfo.value.code == OFF_TRACK_CODE
    assert "macro u0 has 1 checked pin(s)" in str(excinfo.value)
