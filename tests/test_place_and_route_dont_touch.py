"""``request.dont_touch`` (issue #11745): request validation, the lines added
to the stage scripts, the name lookup itself (run under ``tclsh`` against a
stand-in for OpenDB), the response echo, ``--resume`` and ``--eco``."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route, place_and_route_dont_touch
from klayout_tools._tcl import tcl_literal
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    load_request,
    run_place_and_route,
)
from klayout_tools.place_and_route_base import RequestRejectedError
from klayout_tools.place_and_route_dont_touch import (
    DontTouch,
    dont_touch_hint,
    dont_touch_link_error,
    validate_dont_touch,
)
from klayout_tools.place_and_route_eco_request import load_eco_flow_request
from klayout_tools.place_and_route_power_request import _validate_power
from klayout_tools.place_and_route_stage_output import _engine_error_message
from test_place_and_route import (
    _base_request,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write_request,
)
from test_place_and_route_library import _stage_lines
from test_place_and_route_resume import STAGES, _env, _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

SKY = "sky130_fd_sc_hd"
_APPLY = list(place_and_route_dont_touch._APPLY_TCL)
_REQUEST = {"instances": ["d0", "reg[3]"], "nets": ["n1"]}
_NEEDS_TCLSH = pytest.mark.skipif(
    shutil.which("tclsh") is None, reason="requires a Tcl interpreter"
)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (["d0"], "must be a JSON object"),
        ("d0", "must be a JSON object"),
        ({"instance": ["d0"]}, r"unknown key\(s\): instance"),
        ({"instances": "d0"}, "instances must be an array"),
        ({"instances": [3]}, "instances must be an array"),
        ({"nets": [""]}, "nets must be an array"),
        ({"nets": ["  "]}, "nets must be an array"),
        ({"nets": None}, "nets must be an array"),
    ],
)
def test_wrong_shape_is_an_error_at_load_time(tmp_path, value, message):
    with pytest.raises(PlaceAndRouteError, match=message):
        validate_dont_touch(value)
    # `load_request` is what a run, `--check` and `--rerun` all read with.
    path = _write_request(tmp_path / "r.json", _base_request(dont_touch=value))
    with pytest.raises(PlaceAndRouteError, match="request.dont_touch"):
        load_request(path)


def test_check_mode_rejects_a_wrong_shape(tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"schema_version": 1}', encoding="utf-8")
    path = _write_request(
        tmp_path / "r.json", _base_request(dont_touch={"cells": ["d0"]})
    )
    with pytest.raises(PlaceAndRouteError, match=r"unknown key\(s\): cells"):
        place_and_route.check_place_and_route_report(str(report), path)


def test_either_list_is_optional_and_repeats_collapse():
    assert validate_dont_touch(None) == DontTouch()
    assert validate_dont_touch({}) == DontTouch(requested=True)
    parsed = validate_dont_touch({"instances": ["a", "b", "a"]})
    assert (parsed.instances, parsed.nets) == (("a", "b"), ())
    assert DontTouch().applied_fields() == {}
    assert parsed.applied_fields() == {
        "dont_touch": {"instances": ["a", "b"], "nets": []}
    }


# --------------------------------------------------------------------------- #
# Stage scripts
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("value", [None, {}, {"instances": [], "nets": []}])
def test_scripts_are_unchanged_without_names(stage, value):
    lines = _stage_lines(SKY, stage)
    assert validate_dont_touch(value).stage_lines(stage, lines) is lines


def test_floorplan_checks_after_linking_and_applies_before_the_checkpoint():
    lines = _stage_lines(SKY, "floorplan")
    protected = validate_dont_touch(_REQUEST).stage_lines("floorplan", lines)

    linked = protected.index("link_design top") + 1
    assert protected[linked].startswith("proc klt_dont_touch_resolve ")
    saved = protected.index("write_db /tmp/out.odb")
    assert protected[saved - len(_APPLY) : saved] == _APPLY
    # Nothing else is added or moved.
    added = len(protected) - len(lines)
    check_end = linked + added - len(_APPLY)
    assert [*protected[:linked], *protected[check_end : saved - len(_APPLY)]] == (
        lines[: lines.index("write_db /tmp/out.odb")]
    )
    assert protected[saved:] == lines[lines.index("write_db /tmp/out.odb") :]


def test_floorplan_applies_after_the_power_grid_connects_supplies():
    """``global_connect`` skips a do-not-touch instance (``ODB-0383``)."""
    power = _validate_power(
        {"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"}, SKY, None
    )
    lines = validate_dont_touch(_REQUEST).stage_lines(
        "floorplan", _stage_lines(SKY, "floorplan", power=power)
    )
    assert lines.index("global_connect") < lines.index(_APPLY[0])


@pytest.mark.parametrize("stage", ["place", "cts"])
def test_later_stages_rely_on_the_checkpoint(stage):
    lines = _stage_lines(SKY, stage)
    assert validate_dont_touch(_REQUEST).stage_lines(stage, lines) is lines


def test_route_holds_instance_flags_off_for_global_connect():
    lines = _stage_lines(SKY, "route")
    assert lines.count("global_connect") == 2  # row rails, then fillers

    protected = validate_dont_touch(_REQUEST).stage_lines("route", lines)

    assert protected[0] == "proc klt_dont_touch_global_connect {} {"
    assert "global_connect" not in [line.strip() for line in protected[-len(lines) :]]
    assert protected[-len(lines) :] == [
        "klt_dont_touch_global_connect" if line == "global_connect" else line
        for line in lines
    ]
    # Protected nets do not affect supply connections.
    nets_only = validate_dont_touch({"nets": ["n1"]})
    assert nets_only.stage_lines("route", lines) is lines


# --------------------------------------------------------------------------- #
# The name lookup, executed
# --------------------------------------------------------------------------- #

#: A stand-in for the OpenDB block: exact-name lookups, one flag per object.
_FAKE_ODB = r"""
namespace eval ord { proc get_db_block {} { return block } }
set ::all(inst) {}
set ::all(net) {}
set ::id 0
proc add {kind name} {
    set object obj[incr ::id]
    set ::label($object) $name
    set ::flag($object) 0
    dict set ::byname($kind) $name $object
    lappend ::all($kind) $object
    interp alias {} $object {} call $object
}
proc call {object op args} {
    switch -- $op {
        getName { return $::label($object) }
        setDoNotTouch { set ::flag($object) [lindex $args 0] }
        isDoNotTouch { return $::flag($object) }
    }
}
proc find {kind name} {
    if {[dict exists $::byname($kind) $name]} {
        return [dict get $::byname($kind) $name]
    }
    return NULL
}
proc block {op args} {
    switch -- $op {
        getInsts { return $::all(inst) }
        getNets { return $::all(net) }
        findInst { return [find inst [lindex $args 0]] }
        findNet { return [find net [lindex $args 0]] }
    }
}
proc flagged {kind} {
    foreach object $::all($kind) {
        if {$::flag($object)} { puts "$kind $::label($object)" }
    }
}
"""

#: Spellings OpenDB holds for escaped identifiers, bus bits and hierarchy
#: (read from OpenROAD 26Q3 after ``link_design``).
_DB_INSTANCES = [
    r"d0",
    r"reg\[3\]",
    r"u_a\/u_b",
    r"u_sub/g\[1\]",
    r"a*b?",
    r"x$y;z",
    r"br{",
    r"bs\\x",
    r"with space",
]
_DB_NETS = [r"data[0]", r"esc\[3\]", r"hier\/net", r"w}"]


def _run_tcl(tmp_path, instances, nets, request, extra=()):
    script = tmp_path / "lookup.tcl"
    lines = ["link_design top", *extra, "write_db out.odb"]
    lines = validate_dont_touch(request).stage_lines("floorplan", lines)
    lines = [
        _FAKE_ODB,
        *(f"add inst {tcl_literal(name)}" for name in instances),
        *(f"add net {tcl_literal(name)}" for name in nets),
        "proc link_design {top} {}",
        "proc write_db {path} { flagged inst; flagged net }",
        *lines,
    ]
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return subprocess.run(
        ["tclsh", str(script)], capture_output=True, text=True, timeout=60
    )


@_NEEDS_TCLSH
def test_names_are_matched_literally(tmp_path):
    request = {
        "instances": [
            "d0",
            "reg[3]",
            "u_a/u_b",
            "u_sub/g[1]",
            "a*b?",
            "x$y;z",
            "br{",
            r"bs\x",
            "with space",
        ],
        "nets": ["data[0]", r"esc\[3\]", "hier/net", "w}"],
    }
    decoys = ["d1", "reg3", "axbc", "bsx"]

    done = _run_tcl(tmp_path, _DB_INSTANCES + decoys, _DB_NETS + ["data0"], request)

    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        *(f"inst {name}" for name in _DB_INSTANCES),
        *(f"net {name}" for name in _DB_NETS),
    ]


@_NEEDS_TCLSH
def test_every_unresolved_name_is_reported_and_nothing_runs_after(tmp_path):
    request = {
        # A glob, a net listed as an instance, and two plain misses.
        "instances": ["d0", "d*", "n1", "gone[2]"],
        "nets": ["d0", "n1"],
    }

    done = _run_tcl(tmp_path, ["d0", "d1"], ["n1"], request, extra=["puts LATER"])

    assert done.returncode == 3
    assert "LATER" not in done.stdout
    error = dont_touch_link_error(done.stdout)
    for name in ("'d*'", "'n1'", "'gone[2]'"):
        assert f"instance {name} is not in the linked design" in error
    assert "request.dont_touch.nets: net 'd0' is not in the linked design" in error
    assert "instance 'd0'" not in error and "net 'n1'" not in error


@_NEEDS_TCLSH
def test_an_unescaped_spelling_of_two_objects_is_ambiguous(tmp_path):
    instances = [r"p\/q[0]", r"p/q\[0\]"]

    done = _run_tcl(tmp_path, instances, [], {"instances": ["p/q[0]"]})

    assert done.returncode == 3
    assert "instance 'p/q[0]' matches more than one" in dont_touch_link_error(
        done.stdout
    )
    # The database's own spelling still selects one of them.
    done = _run_tcl(tmp_path, instances, [], {"instances": [r"p/q\[0\]"]})
    assert done.stdout.splitlines() == [r"inst p/q\[0\]"]


@_NEEDS_TCLSH
def test_global_connect_runs_unprotected_and_restores(tmp_path):
    script = tmp_path / "held.tcl"
    script.write_text(
        _FAKE_ODB
        + "add inst d0\nadd inst d1\n[find inst d0] setDoNotTouch 1\n"
        + "proc global_connect {} { puts CONNECT; flagged inst }\n"
        + place_and_route_dont_touch._HELD_CONNECT_TCL
        + "\nklt_dont_touch_global_connect\nputs AFTER\nflagged inst\n",
        encoding="utf-8",
    )

    done = subprocess.run(
        ["tclsh", str(script)], capture_output=True, text=True, timeout=60
    )

    assert done.stdout.splitlines() == ["CONNECT", "AFTER", "inst d0"], done.stderr


def test_link_error_is_none_without_its_block():
    assert dont_touch_link_error("") is None
    assert dont_touch_link_error("[INFO ODB-0128] Design: top") is None


# --------------------------------------------------------------------------- #
# The run: response, request errors, engine failures, --resume, --eco
# --------------------------------------------------------------------------- #


def _run(tmp_path, monkeypatch, **request):
    path = _setup_success_env(tmp_path, monkeypatch, **request)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return run_place_and_route(path)


def test_response_echoes_the_applied_names(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, dont_touch={"instances": ["d0", "d0"]})

    assert report["applied"]["dont_touch"] == {"instances": ["d0"], "nets": []}
    scripts = tmp_path / ".klt" / "place-and-route"
    floorplan = (scripts / "pnr_gcd_floorplan.tcl").read_text(encoding="utf-8")
    assert _APPLY[0] in floorplan


def test_response_has_no_field_without_the_request(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch)

    assert "dont_touch" not in report["applied"]
    for script in (tmp_path / ".klt" / "place-and-route").glob("*.tcl"):
        assert "dont_touch" not in script.read_text(encoding="utf-8").lower()


def test_an_unresolved_name_is_a_request_error(tmp_path, monkeypatch):
    path = _setup_success_env(tmp_path, monkeypatch, dont_touch={"nets": ["gone"]})
    stdout = "\n".join(
        [
            place_and_route_dont_touch._CHECK_BEGIN,
            "net\tmissing\tgone",
            place_and_route_dont_touch._CHECK_END,
        ]
    )
    patch_openroad_run(
        monkeypatch, lambda cmd, **kwargs: fake_completed(stdout, returncode=3)
    )

    with pytest.raises(RequestRejectedError, match="net 'gone' is not in the linked"):
        run_place_and_route(path)


@pytest.mark.parametrize(
    "output",
    [
        "[ERROR ODB-0370] Attempt to disconnect term CLK of dont_touch instance ff",
        "[ERROR ODB-0372] Attempt to disconnect iterm ff/CLK of dont_touch net clk",
        "[ERROR ODB-0373] Attempt to connect iterm to dont_touch net n1",
        "[WARNING ODB-1211] InsertBufferBeforeLoads: Load pin 'l0/A' is dont_touch."
        " Cannot insert a buffer.\n"
        "[ERROR RSZ-3006] Failed to insert buffer before loads for net n1",
    ],
)
def test_a_blocked_stage_points_at_the_field(output):
    message = _engine_error_message("cts", fake_completed(output, returncode=1))

    assert "if request.dont_touch names it" in message


def test_unrelated_failures_get_no_dont_touch_clause():
    skipped = "[WARNING ODB-0383] d0 is marked do not touch and will be skipped"
    assert dont_touch_hint(f"{skipped}\n[ERROR CTS-0001] other") is None


def test_resume_replays_every_stage_when_the_names_change(tmp_path, monkeypatch):
    path = _env(tmp_path, monkeypatch, dont_touch={"instances": ["d0"]})
    run_place_and_route(path)
    ran = _record_stage_runs(monkeypatch)

    run_place_and_route(path, resume=True)
    assert ran == []

    for names in ({"instances": ["d1"]}, None):
        overrides = {} if names is None else {"dont_touch": names}
        _write_request(
            tmp_path / "request.json",
            _base_request(outputs={"dir": "artifacts"}, **overrides),
        )
        ran.clear()
        report = run_place_and_route(path, resume=True)
        assert ran == STAGES
        assert report["resume"] == {"resumed_stages": []}


def test_eco_refuses_the_field(tmp_path):
    path = _write_request(
        tmp_path / "r.json", _base_request(dont_touch={"instances": ["d0"]})
    )
    with pytest.raises(PlaceAndRouteError, match="request.dont_touch guards"):
        load_eco_flow_request(path)
