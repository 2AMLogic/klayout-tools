"""``request.outputs.dir`` (issue #4231): a place-and-route request may name
the directory its artifacts are written to, mirroring ``klt synthesize``'s
``outputs.dir`` (#3795). Reuses ``test_place_and_route``'s stubbed OpenROAD.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    rerun_place_and_route_report,
    run_place_and_route,
)
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_with_pdk_layer_map,
    _stub_openroad_success,
    _write,
    _write_macro_lef,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CORNERS = ["tt_025C_1v80", "ss_100C_1v60"]


def _setup(tmp_path, monkeypatch, *, outputs=None, multi=False, **extra) -> str:
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    for corner in CORNERS if multi else [None]:
        if corner:
            _make_pdk_install(install_root, "sky130A", corner=corner)
        else:
            _make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    kwargs = {"target_stage": "floorplan", "constraints": None, "io": None}
    if multi:
        kwargs["pdk"] = {
            "cell_library": "sky130_fd_sc_hd",
            "rebuild_corners": list(CORNERS),
        }
    request = _base_request(**kwargs)
    if outputs is not None:
        request["outputs"] = outputs
    request.update(extra)
    _stub_openroad_success(monkeypatch, stages=("floorplan",))
    return _write_request(tmp_path / "request.json", request)


def test_outputs_dir_replaces_the_default_stage_root(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, outputs={"dir": "artifacts/par"})

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert (tmp_path / "artifacts" / "par" / "gcd_floorplan.odb").is_file()
    assert not (tmp_path / ".klt" / "place-and-route").exists()


def test_outputs_dir_with_portable_paths_is_repo_relative(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    request_path = _setup_success_env(
        tmp_path, monkeypatch, outputs={"dir": "artifacts"}, portable_paths=True
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_with_pdk_layer_map(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["def_path"] == {"path": "artifacts/gcd.def", "scope": "repo"}
    assert report["gds_path"]["path"].startswith("artifacts/")
    assert (tmp_path / "artifacts" / "gcd.def").is_file()
    assert ".klt" not in json.dumps(report)


def test_absolute_outputs_dir(tmp_path, monkeypatch):
    target = tmp_path / "elsewhere"
    request_path = _setup(tmp_path, monkeypatch, outputs={"dir": str(target)})

    run_place_and_route(request_path)

    assert (target / "gcd_floorplan.odb").is_file()


def test_multi_corner_runs_land_under_outputs_dir(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path, monkeypatch, outputs={"dir": "artifacts"}, multi=True
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    for run in report["corner_runs"]:
        assert run["output_dir"] == str(tmp_path / "artifacts" / run["corner"])
        assert (tmp_path / "artifacts" / run["corner"] / "gcd_floorplan.odb").is_file()
    assert not (tmp_path / ".klt" / "place-and-route").exists()


@pytest.mark.parametrize(
    ("outputs", "message"),
    [
        ("artifacts", "request.outputs must be an object"),
        ({"dir": ""}, "non-empty string"),
        ({"dir": 3}, "non-empty string"),
        ({"directory": "x"}, "directory"),
    ],
)
def test_malformed_outputs_rejected(tmp_path, monkeypatch, outputs, message):
    request_path = _setup(tmp_path, monkeypatch, outputs=outputs)

    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(request_path)


def test_populated_outputs_dir_is_refused(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, outputs={"dir": "artifacts"})
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "prior.txt").write_text("evidence")

    with pytest.raises(PlaceAndRouteError, match="outputs.dir"):
        run_place_and_route(request_path)
    assert (tmp_path / "artifacts" / "prior.txt").read_text() == "evidence"


def test_empty_existing_outputs_dir_is_accepted(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, outputs={"dir": "artifacts"})
    (tmp_path / "artifacts").mkdir()

    run_place_and_route(request_path)

    assert (tmp_path / "artifacts" / "gcd_floorplan.odb").is_file()


def test_outputs_dir_equal_to_request_dir_is_refused(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, outputs={"dir": "."})

    with pytest.raises(PlaceAndRouteError, match="outputs.dir"):
        run_place_and_route(request_path)


def test_rerun_reuses_outputs_dir_in_place(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, outputs={"dir": "artifacts"})
    report = run_place_and_route(request_path)
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")

    result = rerun_place_and_route_report(str(report_path), request_path)

    assert result["status"] == "match"
    assert not (tmp_path / ".klt" / "place-and-route").exists()


def test_omitted_outputs_keeps_default_stage_root(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch)

    run_place_and_route(request_path)

    assert (tmp_path / ".klt" / "place-and-route" / "gcd_floorplan.odb").is_file()


# --------------------------------------------------------------------------- #
# Issue #9424: a pre-flight rejection must not leave a derived macro LEF in the
# stage root, where `_own_stage_root` would read it as retained evidence and
# hide the request's real error behind a retry's "prior evidence is retained".
# --------------------------------------------------------------------------- #

#: sky130hd's own strap geometry against a 10 um `explicit` core -- the
#: request shape `test_run_rejects_power_straps_too_wide_for_explicit_floorplan_core`
#: rejects with `PDN-0185` before OpenROAD is invoked.
_STRAPS_TOO_WIDE = {
    "floorplan": {
        "method": "explicit",
        "die_area_um": [0, 0, 20, 20],
        "core_area_um": [5, 5, 15, 15],
        "site": "unithd",
    },
    "power": {
        "straps": [
            {"layer": "met5", "width_um": 1.6, "pitch_um": 27.2, "offset_um": 13.6}
        ]
    },
}


def _aliased_macro(cell: str = "Y") -> dict:
    """`vendor.lef` declares `MACRO X`; `cell` is the name the netlist uses."""
    return {
        "instance": f"u_{cell}",
        "cell": cell,
        "lef": "vendor.lef",
        "x_um": 2,
        "y_um": 0,
    }


def _setup_rejected_alias_request(
    tmp_path, monkeypatch, *, macros, outputs=None
) -> str:
    """An aliased-macro request the PDN pre-flight rejects, with OpenROAD
    stubbed to fail the test if invoked."""
    _write_macro_lef(tmp_path / "vendor.lef", "X")

    def fail_if_called(cmd, **kwargs):
        raise AssertionError(f"OpenROAD must not be invoked: {cmd}")

    patch_openroad_run(monkeypatch, fail_if_called)
    return _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=macros,
        **({"outputs": outputs} if outputs is not None else {}),
        **_STRAPS_TOO_WIDE,
    )


@pytest.mark.parametrize("cell", ["Y", "X"])
def test_preflight_rejection_leaves_outputs_dir_empty(tmp_path, monkeypatch, cell):
    """Two back-to-back runs of a request that fails the PDN pre-flight both
    report the real `PDN-0185` request error: the derived LEF an alias makes
    the first run write into `outputs.dir` before the pre-flight is removed
    again, so the retry is not refused as "prior evidence is retained".
    `cell=X` (no alias, nothing derived) behaves as before."""
    request_path = _setup_rejected_alias_request(
        tmp_path,
        monkeypatch,
        macros=[_aliased_macro(cell)],
        outputs={"dir": "evidence"},
    )

    for _ in range(2):
        with pytest.raises(PlaceAndRouteError) as excinfo:
            run_place_and_route(request_path)
        assert "PDN-0185" in str(excinfo.value)

    assert os.listdir(tmp_path / "evidence") == []


def test_preflight_rejection_removes_every_derived_macro_lef(tmp_path, monkeypatch):
    """Two aliases bound from one vendor LEF leave two derived LEFs behind the
    pre-flight; both go."""
    request_path = _setup_rejected_alias_request(
        tmp_path,
        monkeypatch,
        macros=[_aliased_macro("Y"), _aliased_macro("Z")],
        outputs={"dir": "evidence"},
    )

    with pytest.raises(PlaceAndRouteError, match="PDN-0185"):
        run_place_and_route(request_path)

    assert os.listdir(tmp_path / "evidence") == []


@pytest.mark.parametrize(
    ("outputs", "reuse_outputs_dir"),
    [({"dir": "evidence"}, True), (None, False)],
    ids=["rerun-into-outputs-dir", "default-stage-root"],
)
def test_preflight_rejection_keeps_pre_existing_stage_root_content(
    tmp_path, monkeypatch, outputs, reuse_outputs_dir
):
    """Only what the run itself added goes: a file that was in the stage root
    before the run -- a `--rerun` into a populated `outputs.dir`, or evidence
    under the default `.klt/place-and-route/`, which has no such guard --
    survives the rejection untouched."""
    request_path = _setup_rejected_alias_request(
        tmp_path, monkeypatch, macros=[_aliased_macro()], outputs=outputs
    )
    root = tmp_path / "evidence" if outputs else tmp_path / ".klt" / "place-and-route"
    root.mkdir(parents=True)
    (root / "prior.txt").write_text("evidence", encoding="utf-8")

    with pytest.raises(PlaceAndRouteError, match="PDN-0185"):
        run_place_and_route(request_path, reuse_outputs_dir=reuse_outputs_dir)

    assert os.listdir(root) == ["prior.txt"]


def test_rerun_preflight_rejection_retains_prior_run_artifacts(tmp_path, monkeypatch):
    """`--rerun` over a completed run's directory keeps every artifact of
    that run, its derived LEF included, when the re-run's request fails the
    pre-flight: those files predate the re-run, so they are its evidence."""
    _write_macro_lef(tmp_path / "vendor.lef", "X")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        outputs={"dir": "evidence"},
        macros=[_aliased_macro()],
        target_stage="floorplan",
        floorplan={
            "method": "explicit",
            "die_area_um": [0, 0, 120, 120],
            "core_area_um": [10, 10, 110, 110],
            "site": "unithd",
        },
        power=_STRAPS_TOO_WIDE["power"],
    )
    _stub_openroad_success(monkeypatch)
    run_place_and_route(request_path)
    before = sorted(os.listdir(tmp_path / "evidence"))
    assert any(name.startswith("macro_") for name in before)

    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["floorplan"]["core_area_um"] = _STRAPS_TOO_WIDE["floorplan"]["core_area_um"]
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")
    with pytest.raises(PlaceAndRouteError, match="PDN-0185"):
        run_place_and_route(request_path, reuse_outputs_dir=True)

    assert sorted(os.listdir(tmp_path / "evidence")) == before


def test_stage_failure_retains_derived_macro_lef(tmp_path, monkeypatch):
    """Once a stage has started writing, a failure keeps its artifacts and
    the derived LEF alike: the pre-flight is over, and this is the evidence a
    failed run has always left behind for debugging."""
    _write_macro_lef(tmp_path / "vendor.lef", "X")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        outputs={"dir": "evidence"},
        macros=[_aliased_macro()],
        target_stage="floorplan",
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef \n")
        return fake_completed(returncode=1, stderr="[ERROR] boom\n")

    patch_openroad_run(monkeypatch, fake_run)

    with pytest.raises(PlaceAndRouteError, match="floorplan' stage failed"):
        run_place_and_route(request_path)

    assert any(name.startswith("macro_") for name in os.listdir(tmp_path / "evidence"))
