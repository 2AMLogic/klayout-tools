"""A failure after the route stage commits is loud, named and resumable
(issue #9493).

The report: ``klt place-and-route --format json`` exited 0 with ``{}`` on
stdout and no DEF/GDS after every stage committed. No traced klt path can do
that, so these tests do both halves of "reproduce or refute": each post-route
step is forced to fail (every one exits non-zero with a JSON error envelope
naming the step), and the two checks an exit-code-only caller relies on are
pinned (a status-less report, a step that leaves no GDS). Reuses
``test_place_and_route``'s stubbed OpenROAD; failures are injected at the
first call inside each step so the real, decorated step function runs.
"""

from __future__ import annotations

import json
import os

import pytest

from klayout_tools import (
    place_and_route,
    place_and_route_gds_merge,
    place_and_route_pin_connectivity,
)
from klayout_tools.cli import main, place_and_route_cmd
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_post_route import (
    PostRouteStepError,
    post_route_step,
    require_artifact,
)
from test_place_and_route import (
    _base_request,
    _isolate_pdk,
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_with_pdk_layer_map,
    _stub_openroad_success,
    _write,
    _write_request,
)
from test_place_and_route_resume import STAGES, _env, _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _run_cli(capsys, request_path: str, fmt: str = "json") -> tuple[int, str, str]:
    code = main(["place-and-route", request_path, "--format", fmt])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _failing(exc: BaseException):
    def fail(*_args, **_kwargs):
        raise exc

    return fail


def _real_merge_env(tmp_path, monkeypatch) -> str:
    """Stubbed OpenROAD, but the real (decorated) ``_merge_def_to_gds``."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    request_path = _setup_success_env(
        tmp_path, monkeypatch, outputs={"dir": "artifacts"}
    )
    _stub_openroad_success(monkeypatch)
    return request_path


# --------------------------------------------------------------------------- #
# Each post-route step, forced to fail: non-zero exit + an envelope naming it.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("exc", "detail"),
    [
        (RuntimeError("klayout read failed"), "RuntimeError: klayout read failed"),
        (
            PlaceAndRouteError("DEF does not define top cell 'gcd'"),
            "DEF does not define top cell 'gcd'",
        ),
    ],
    ids=["unexpected-exception", "flow-error"],
)
def test_merge_failure_is_a_json_error_envelope(
    tmp_path, monkeypatch, capsys, exc, detail
):
    request_path = _real_merge_env(tmp_path, monkeypatch)
    monkeypatch.setattr(place_and_route, "_resolve_gds_view", _failing(exc))

    code, out, err = _run_cli(capsys, request_path)

    assert code == 1
    assert out == ""  # no report on stdout for a caller to mistake for success
    error = json.loads(err)["error"]
    assert error["command"] == "place-and-route"
    assert error["step"] == "def_to_gds_merge"
    assert error["message"] == f"post-route step 'def_to_gds_merge' failed: {detail}"


def test_pin_connectivity_audit_failure_is_a_json_error_envelope(
    tmp_path, monkeypatch, capsys
):
    request_path = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(
        place_and_route_pin_connectivity,
        "def_net_instance_pins",
        _failing(KeyError("net")),
    )

    code, out, err = _run_cli(capsys, request_path)

    assert code == 1
    assert out == ""
    error = json.loads(err)["error"]
    assert error["step"] == "pin_connectivity_audit"
    assert error["message"] == (
        "post-route step 'pin_connectivity_audit' failed: KeyError: 'net'"
    )


def test_post_route_failure_in_text_format_names_the_step(
    tmp_path, monkeypatch, capsys
):
    request_path = _real_merge_env(tmp_path, monkeypatch)
    monkeypatch.setattr(
        place_and_route, "_resolve_gds_view", _failing(RuntimeError("boom"))
    )

    code, out, err = _run_cli(capsys, request_path, fmt="text")

    assert code == 1
    assert out == ""
    assert err == (
        "klt place-and-route: post-route step 'def_to_gds_merge' failed: "
        "RuntimeError: boom\n"
    )


@pytest.mark.parametrize(
    ("step", "patched"),
    [
        ("min_area_repair", "repair_min_area"),
        ("power_stack_repair", "repair_power_stack"),
        ("m4_grid_repair", "repair_m4_grid"),
        ("via_pad_trim", "trim_via_pads"),
    ],
)
def test_failing_merge_pass_names_itself(tmp_path, monkeypatch, step, patched):
    """The repair passes run *inside* the merge; the error names the pass,
    not just "the merge" (the innermost step wins), and nothing is
    half-written."""
    pytest.importorskip("klayout.db")
    from test_place_and_route_min_area import _build_fixture

    kwargs = _build_fixture(tmp_path)
    monkeypatch.setattr(
        place_and_route_gds_merge, patched, _failing(RuntimeError("pass exploded"))
    )

    with pytest.raises(PlaceAndRouteError) as caught:
        place_and_route._merge_def_to_gds(**kwargs)

    assert str(caught.value) == (
        f"post-route step '{step}' failed: RuntimeError: pass exploded"
    )
    assert caught.value.details == {"step": step}
    assert not os.path.exists(kwargs["out_path"])


@pytest.mark.parametrize("writes_empty_file", [False, True], ids=["no-file", "empty"])
def test_merge_that_leaves_no_gds_is_an_error(tmp_path, monkeypatch, writes_empty_file):
    """The audit downgrades an unreadable stream to ``unchecked``; without the
    post-condition a merge that wrote nothing would succeed with a
    ``gds_path`` naming no file (exit 0)."""
    pytest.importorskip("klayout.db")
    from test_place_and_route_min_area import _build_fixture

    kwargs = _build_fixture(tmp_path)
    real_write_layout = place_and_route_gds_merge.write_layout

    def write_nothing(layout, path, error_cls):
        # Only the final output is lost; the merge also stages scratch GDS
        # files through the same helper.
        if path != kwargs["out_path"]:
            return real_write_layout(layout, path, error_cls)
        if writes_empty_file:
            open(path, "w").close()

    monkeypatch.setattr(place_and_route_gds_merge, "write_layout", write_nothing)

    with pytest.raises(PlaceAndRouteError) as caught:
        place_and_route._merge_def_to_gds(**kwargs)

    assert caught.value.details == {"step": "route_artifacts"}
    assert f"the GDS '{kwargs['out_path']}' is missing or empty" in str(caught.value)


def test_missing_routed_def_names_the_file_and_the_step(tmp_path):
    """The DEF half of "no DEF/GDS": the merge cannot read what the route
    stage should have written, and says which file."""
    pytest.importorskip("klayout.db")
    from test_place_and_route_min_area import _build_fixture

    kwargs = _build_fixture(tmp_path)
    os.unlink(kwargs["def_path"])

    with pytest.raises(PlaceAndRouteError) as caught:
        place_and_route._merge_def_to_gds(**kwargs)

    assert caught.value.details == {"step": "def_to_gds_merge"}
    assert f"could not read DEF '{kwargs['def_path']}'" in str(caught.value)


def test_unchecked_pin_connectivity_is_reported_not_swallowed(tmp_path, monkeypatch):
    """The one deliberate catch in the post-route block
    (``audit_pin_connectivity``) turns an unreadable stream into an evidence
    gap that the report states, not into a silent success."""
    request_path = _env(tmp_path, monkeypatch)

    report = run_place_and_route(request_path)

    check = report["stages"][-1]["congestion"]["completeness"]["pin_connectivity"]
    assert check["status"] == "unchecked"
    assert check["reason"]


# --------------------------------------------------------------------------- #
# The exit-code-only caller: an empty report is never emitted as success.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("fmt", ["json", "text"])
@pytest.mark.parametrize(
    "report",
    [{}, {"schema_version": 1, "engine": "openroad"}, {"status": None}],
    ids=["empty", "no-status", "null-status"],
)
def test_report_without_a_status_is_not_success(monkeypatch, capsys, report, fmt):
    """`{}` + exit 0 must be impossible: the report is judged before any of
    it reaches stdout."""
    monkeypatch.setattr(
        place_and_route_cmd, "run_place_and_route", lambda *a, **k: report
    )

    code, out, err = _run_cli(capsys, "request.json", fmt=fmt)

    assert code == 1
    assert out == ""
    if fmt == "json":
        error = json.loads(err)["error"]
        assert error["code"] == "report_missing_status"
        assert error["command"] == "place-and-route"
        assert "status" in error["message"]
    else:
        assert err.startswith("klt place-and-route: ")
        assert "status" in err


def test_report_with_a_status_still_emits(monkeypatch, capsys):
    report = {"status": "ok", "stage_reached": "route", "schema_version": 1}
    monkeypatch.setattr(
        place_and_route_cmd, "run_place_and_route", lambda *a, **k: report
    )

    code, out, _err = _run_cli(capsys, "request.json")

    assert code == 0
    assert json.loads(out) == report


# --------------------------------------------------------------------------- #
# `pdk.rebuild_corners`: a unit's post-route failure is that unit's failure.
# --------------------------------------------------------------------------- #

_CORNERS = ["tt_025C_1v80", "ss_100C_1v60"]


def _corners_env(tmp_path, monkeypatch) -> str:
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    for corner in _CORNERS:
        _make_pdk_install(install_root, "sky130A", corner=corner)
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    pdk = {"cell_library": "sky130_fd_sc_hd", "rebuild_corners": list(_CORNERS)}
    request_path = _write_request(
        tmp_path / "request.json", _base_request(pdk=pdk, constraints=None)
    )
    _stub_openroad_success(monkeypatch)
    return request_path


def test_rebuild_corners_unit_post_route_failure_keeps_the_aggregate(
    tmp_path, monkeypatch, capsys
):
    request_path = _corners_env(tmp_path, monkeypatch)
    real_merge = place_and_route._merge_def_to_gds
    _stub_merge_with_pdk_layer_map(monkeypatch)
    stub_merge = place_and_route._merge_def_to_gds
    calls: list[str] = []

    def merge(**kwargs):
        # The first corner runs the real (decorated) merge, which fails at
        # its first step; the second corner gets the stub.
        calls.append(kwargs["out_path"])
        return (real_merge if len(calls) == 1 else stub_merge)(**kwargs)

    monkeypatch.setattr(place_and_route, "_merge_def_to_gds", merge)
    monkeypatch.setattr(
        place_and_route,
        "_resolve_gds_view",
        _failing(RuntimeError("unit merge failed")),
    )

    code, out, _err = _run_cli(capsys, request_path)

    assert code == 1
    report = json.loads(out)  # the aggregate is still emitted, unlike a traceback
    assert report["status"] == "failed"
    assert report["failed_corners"] == [_CORNERS[0]]
    first, second = report["corner_runs"]
    assert first["step"] == "def_to_gds_merge"
    assert first["error"] == (
        "post-route step 'def_to_gds_merge' failed: RuntimeError: unit merge failed"
    )
    assert second["status"] == "ok"


# --------------------------------------------------------------------------- #
# The route stage commit survives a post-route failure; --resume re-merges only.
# --------------------------------------------------------------------------- #


def test_resume_after_a_post_route_failure_does_not_reroute(tmp_path, monkeypatch):
    request_path = _real_merge_env(tmp_path, monkeypatch)
    with monkeypatch.context() as broken:
        broken.setattr(
            place_and_route, "_resolve_gds_view", _failing(RuntimeError("merge died"))
        )
        with pytest.raises(PlaceAndRouteError, match="def_to_gds_merge"):
            run_place_and_route(request_path)

    artifacts = tmp_path / "artifacts"
    assert (artifacts / "gcd_route.commit.json").is_file()
    assert (artifacts / "gcd_route.odb").is_file()
    assert (artifacts / "gcd.def").is_file()
    assert not (artifacts / "gcd.gds").exists()

    _stub_merge_with_pdk_layer_map(monkeypatch)
    ran = _record_stage_runs(monkeypatch)
    resumed = run_place_and_route(request_path, resume=True)

    assert [stage for stage in ran if stage in STAGES] == []
    assert resumed["resume"] == {"resumed_stages": STAGES}
    assert resumed["status"] == "ok"
    assert (artifacts / "gcd.gds").is_file()


# --------------------------------------------------------------------------- #
# `post_route_step` / `require_artifact` themselves.
# --------------------------------------------------------------------------- #


def test_post_route_step_passes_success_and_baseexceptions_through():
    with post_route_step("anything"):
        pass
    with pytest.raises(KeyboardInterrupt):
        with post_route_step("anything"):
            raise KeyboardInterrupt


def test_post_route_step_keeps_the_original_error_attributes():
    original = PlaceAndRouteError(
        "no capacity", code="batch_no_capacity", job_id="j1", details={"vcpu": 4}
    )

    with pytest.raises(PostRouteStepError) as caught:
        with post_route_step("def_to_gds_merge"):
            raise original

    wrapped = caught.value
    assert wrapped.__cause__ is original
    assert (wrapped.code, wrapped.job_id) == ("batch_no_capacity", "j1")
    assert wrapped.details == {"vcpu": 4, "step": "def_to_gds_merge"}
    assert wrapped.step == "def_to_gds_merge"


def test_post_route_step_innermost_name_wins_and_works_as_a_decorator():
    @post_route_step("def_to_gds_merge")
    def merge():
        with post_route_step("min_area_repair"):
            raise ValueError("deep")

    with pytest.raises(PostRouteStepError) as caught:
        merge()

    assert caught.value.step == "min_area_repair"
    assert str(caught.value) == (
        "post-route step 'min_area_repair' failed: ValueError: deep"
    )
    # The decorator re-arms per call (a fresh context each time).
    with pytest.raises(PostRouteStepError):
        merge()


def test_require_artifact(tmp_path):
    good = tmp_path / "a.gds"
    good.write_bytes(b"\x00")
    require_artifact("GDS", str(good))

    for path in (tmp_path / "missing.gds", tmp_path):  # absent, not a file
        with pytest.raises(PostRouteStepError, match="is missing or empty"):
            require_artifact("GDS", str(path))
    empty = tmp_path / "empty.gds"
    empty.write_bytes(b"")
    with pytest.raises(PostRouteStepError, match="is missing or empty"):
        require_artifact("GDS", str(empty))
