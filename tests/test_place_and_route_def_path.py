"""Issue #8295: a relative ``floorplan.def_path`` resolves against the request
file's own directory, like ``netlist`` -- never the process cwd.

Before the fix the path was written into the floorplan Tcl verbatim, so
OpenROAD (which runs in the caller's cwd) opened ``<cwd>/<def_path>``: a
request that worked beside its DEF failed with ``ORD-0003`` from anywhere
else, and a same-named DEF in the cwd was read silently instead of the
requested one.

These cases live in their own module rather than
``test_place_and_route.py`` to stay under that file's size-ratchet ceiling
(the same reason as ``test_place_and_route_tracks.py``).
"""

from __future__ import annotations

import os

import pytest

from klayout_tools.place_and_route import (
    _validate_request_level,
    run_place_and_route,
)
from test_place_and_route import (
    _base_request,
    _script_lines,
    _setup_success_env,
    _stub_openroad_success,
    _write,
)

# The OpenROAD stub patches the shared `subprocess.run`; provenance's live
# build-identity `git` probe must keep the real runner (as in
# `test_place_and_route.py`).
pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DEF_TEXT = "VERSION 5.8 ;\nDESIGN gcd ;\nEND DESIGN\n"
#: Deliberately different from ``_DEF_TEXT``, so a Tcl line naming the
#: decoy is distinguishable from one naming the requested DEF.
_DECOY_TEXT = "VERSION 5.8 ;\nDESIGN decoy ;\nEND DESIGN\n"


def _floorplan_read_def_line(request_path: str) -> str:
    """The one ``read_def`` line of the generated floorplan Tcl -- the path
    OpenROAD itself opens, relative to *its* cwd when not absolute."""
    script = os.path.join(
        os.path.dirname(os.path.abspath(request_path)),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    lines = [ln for ln in _script_lines(script) if ln.startswith("read_def ")]
    assert len(lines) == 1, lines
    return lines[0]


def _setup_def_request(
    tmp_path, monkeypatch, *, def_path: str, request_dir=None
) -> str:
    """A ``floorplan: {"method": "def"}`` request whose ``inverter.def`` sits
    beside it, with OpenROAD stubbed for the ``floorplan`` stage alone."""
    request_dir = tmp_path if request_dir is None else request_dir
    request_dir.mkdir(exist_ok=True)
    request_path = _setup_success_env(
        request_dir,
        monkeypatch,
        target_stage="floorplan",
        constraints=None,
        io=None,
        floorplan={"method": "def", "def_path": def_path},
    )
    _write(request_dir / "inverter.def", _DEF_TEXT)
    _stub_openroad_success(monkeypatch, stages=("floorplan",))
    return request_path


def _chdir_elsewhere(tmp_path, monkeypatch, *, decoy: bool = False) -> None:
    """Run from a directory unrelated to the request, optionally holding a
    same-named DEF that must never be read."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if decoy:
        _write(elsewhere / "inverter.def", _DECOY_TEXT)
    monkeypatch.chdir(elsewhere)


def test_relative_def_path_resolves_against_the_request_directory_issue_8295(
    tmp_path, monkeypatch
):
    request_path = _setup_def_request(tmp_path, monkeypatch, def_path="inverter.def")
    _chdir_elsewhere(tmp_path, monkeypatch)

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "floorplan"
    assert _floorplan_read_def_line(request_path) == (
        f"read_def -floorplan_initialize {tmp_path}/inverter.def"
    )


def test_same_named_def_in_the_cwd_is_never_read_issue_8295(tmp_path, monkeypatch):
    """The silent wrong-file hazard: the cwd holds its own ``inverter.def``,
    which the pre-fix verbatim Tcl would have opened instead."""
    request_path = _setup_def_request(tmp_path, monkeypatch, def_path="inverter.def")
    _chdir_elsewhere(tmp_path, monkeypatch, decoy=True)

    run_place_and_route(request_path)

    assert _floorplan_read_def_line(request_path) == (
        f"read_def -floorplan_initialize {tmp_path}/inverter.def"
    )


def test_absolute_def_path_is_passed_through_unchanged_issue_8295(
    tmp_path, monkeypatch
):
    """An absolute ``def_path`` (e.g. a DEF from an earlier run elsewhere)
    is already unambiguous, so it reaches the Tcl byte-for-byte."""
    foreign = tmp_path / "previous-run" / "inverter.def"
    foreign.parent.mkdir(parents=True)
    _write(foreign, _DEF_TEXT)
    request_path = _setup_def_request(tmp_path, monkeypatch, def_path=str(foreign))
    _chdir_elsewhere(tmp_path, monkeypatch)

    run_place_and_route(request_path)

    assert _floorplan_read_def_line(request_path) == (
        f"read_def -floorplan_initialize {foreign}"
    )


@pytest.mark.parametrize(
    ("def_path", "expected"),
    [
        ("sub/inverter.def", "sub/inverter.def"),
        ("./inverter.def", "inverter.def"),
        ("sub/../inverter.def", "inverter.def"),
    ],
    ids=["subdirectory", "dot-slash", "parent-component"],
)
def test_relative_def_path_directory_components_issue_8295(
    tmp_path, monkeypatch, def_path, expected
):
    """A subdirectory or ``..`` component is joined and normalized against
    the request directory, exactly as ``_resolve_netlist`` does."""
    (tmp_path / "sub").mkdir()
    _write(tmp_path / "sub" / "inverter.def", _DEF_TEXT)
    request_path = _setup_def_request(tmp_path, monkeypatch, def_path=def_path)
    _chdir_elsewhere(tmp_path, monkeypatch)

    run_place_and_route(request_path)

    assert _floorplan_read_def_line(request_path) == (
        f"read_def -floorplan_initialize {tmp_path}/{expected}"
    )


def test_request_given_as_a_relative_path_anchors_on_its_own_directory_issue_8295(
    tmp_path, monkeypatch
):
    """``place_and_route.py`` takes ``abspath`` of the request path, so a
    request reached through a relative path still resolves ``def_path``
    beside itself -- not beside whatever that path was relative to."""
    request_dir = tmp_path / "req"
    request_path = _setup_def_request(
        tmp_path, monkeypatch, def_path="inverter.def", request_dir=request_dir
    )
    # A decoy beside the *invoking* directory, i.e. where a cwd-relative
    # `inverter.def` would have landed.
    _write(tmp_path / "inverter.def", _DECOY_TEXT)
    monkeypatch.chdir(tmp_path)

    run_place_and_route(os.path.relpath(request_path, tmp_path))

    assert _floorplan_read_def_line(request_path) == (
        f"read_def -floorplan_initialize {request_dir}/inverter.def"
    )


# --------------------------------------------------------------------------- #
# `_validate_request_level`: the one site every consumer (single corner,
# rebuild-corners, resume, the batch runner) goes through.
# --------------------------------------------------------------------------- #

_UTILIZATION = {
    "method": "utilization",
    "utilization_pct": 38,
    "site": "unithd",
    "core_margin_um": 2.0,
}
_EXPLICIT = {
    "method": "explicit",
    "site": "unithd",
    "die_area_um": [0, 0, 92.13, 92.13],
    "core_area_um": [2.3, 2.72, 89.7, 89.76],
}


def _validated_floorplan(tmp_path, floorplan) -> dict:
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    return _validate_request_level(
        _base_request(floorplan=floorplan), str(tmp_path)
    ).floorplan


@pytest.mark.parametrize(
    ("floorplan", "expected_def_path"),
    [
        ({"method": "def", "def_path": "inverter.def"}, "inverter.def"),
        ({"method": "def", "def_path": "sub/../inverter.def"}, "inverter.def"),
    ],
    ids=["bare", "normalized"],
)
def test_validation_resolves_relative_def_path_issue_8295(
    tmp_path, floorplan, expected_def_path
):
    assert _validated_floorplan(tmp_path, floorplan)["def_path"] == os.path.join(
        str(tmp_path), expected_def_path
    )


def test_validation_leaves_absolute_def_path_alone_issue_8295(tmp_path):
    absolute = os.path.join(str(tmp_path), "elsewhere", "inverter.def")
    assert _validated_floorplan(tmp_path, {"method": "def", "def_path": absolute}) == {
        "method": "def",
        "def_path": absolute,
    }


@pytest.mark.parametrize(
    "floorplan",
    [
        {"method": "def", "def_path": ""},
        {"method": "def", "def_path": 123},
    ],
    ids=["empty", "non-string"],
)
def test_validation_does_not_judge_def_path_issue_8295(tmp_path, floorplan):
    """Only a non-empty relative *string* is rewritten. Anything else is
    passed to OpenROAD exactly as before -- this change resolves paths, it
    does not add a pre-flight check (the issue's Out of Scope)."""
    assert _validated_floorplan(tmp_path, floorplan) == floorplan


@pytest.mark.parametrize(
    "floorplan", [_UTILIZATION, _EXPLICIT], ids=["utilization", "explicit"]
)
def test_other_floorplan_methods_pass_through_untouched_issue_8295(tmp_path, floorplan):
    assert _validated_floorplan(tmp_path, floorplan) == floorplan


def test_resolution_does_not_mutate_the_request_document_issue_8295(tmp_path):
    """The batch backend packages the *raw* request for the fleet, which
    resolves it against its own staged request directory; so the validated
    copy is absolutized without touching the document it came from."""
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request = _base_request(floorplan={"method": "def", "def_path": "inverter.def"})
    original = {"method": "def", "def_path": "inverter.def"}

    checks = _validate_request_level(request, str(tmp_path))

    assert checks.floorplan["def_path"] == os.path.join(str(tmp_path), "inverter.def")
    assert request["floorplan"] == original
