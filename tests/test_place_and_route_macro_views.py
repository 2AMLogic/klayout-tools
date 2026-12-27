"""``request.macro_views`` (issue #11141): the abstract LEF and the
``pdk.corner`` Liberty timing model of the routed block, their report keys
and ``--check``. The per-corner models of issue #11290 are
``test_place_and_route_timing_models.py``; both share the fakes in
``helpers/place_and_route_macro_view_fakes.py``. The real engine runs in
``test_place_and_route_macro_views_live.py``.
"""

from __future__ import annotations

import os

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.place_and_route_macro_view_fakes import (
    CORNERS,
    SWEEP,
    SWEPT,
    _commit,
    _drifted,
    _setup,
    _sha,
    _stage_dir,
    _stub_view_writers,
    _timing_model,
)
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    check_place_and_route_report,
    rerun_place_and_route_report,
    run_place_and_route,
)
from klayout_tools.place_and_route_merge_only import run_merge_from_def
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_field_must_be_boolean(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, macro_views="yes")
    with pytest.raises(PlaceAndRouteError, match="macro_views must be a boolean"):
        run_place_and_route(request_path)


def test_field_only_appends_two_route_lines(tmp_path, monkeypatch):
    request_path, calls = _setup(tmp_path, monkeypatch)
    plain = run_place_and_route(request_path)
    stage_dir = _stage_dir(tmp_path)
    scripts = {
        stage: (stage_dir / f"pnr_gcd_{stage}.tcl").read_text().splitlines()
        for stage in place_and_route.STAGE_ORDER
    }
    assert "macro_views" not in plain
    assert calls == []

    _write_request(tmp_path / "request.json", _base_request(macro_views=True))
    run_place_and_route(request_path)

    for stage in place_and_route.STAGE_ORDER:
        lines = (stage_dir / f"pnr_gcd_{stage}.tcl").read_text().splitlines()
        if stage != "route":
            assert lines == scripts[stage]
            continue
        assert lines[:-2] == scripts[stage]
        # After the checkpoint, so neither command can perturb it or a report.
        assert lines[-3].startswith("write_db ")
        assert lines[-2].startswith("write_abstract_lef ")
        assert lines[-1].startswith("write_timing_model -library_name gcd.timing ")
        assert "-cell_name gcd " in lines[-1]


def test_report_lists_both_views(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)

    report = run_place_and_route(request_path)

    lef = _stage_dir(tmp_path) / "gcd.abstract.lef"
    lib = _stage_dir(tmp_path) / "gcd.timing.lib"
    assert report["macro_views"] == {
        "cell_name": "gcd",
        "lef": {"path": str(lef), "content_hash": _sha(lef)},
        # Checked like every other model, under a library named for its file.
        "lib": {
            "path": str(lib),
            "content_hash": _sha(lib),
            "liberty_check": {"status": "pass", "finding_count": 0, "findings": []},
        },
        "liberty_corner": CORNERS[0],
        "parasitics_source": "global_routing_estimate",
        # Issue #11290: the install ships one corner, so one model, and it is
        # the run corner's -- under a name `klt liberty check` accepts.
        "timing_models": [
            _timing_model(tmp_path, CORNERS[0], "global_routing_estimate")
        ],
    }


def test_read_spef_session_writes_the_timing_model(tmp_path, monkeypatch):
    request_path, calls = _setup(
        tmp_path, monkeypatch, macro_views=True, post_route_spef=True
    )

    report = run_place_and_route(request_path)

    # The route session writes no timing model: an estimate is never left
    # where a post-route model is expected.
    assert calls == [
        ("pnr_gcd_route.tcl", "write_abstract_lef"),
        ("pnr_gcd_route_spef.tcl", "write_timing_model"),
        ("pnr_gcd_timing_tt_025C_1v80.tcl", "write_timing_model"),
    ]
    spef = (_stage_dir(tmp_path) / "pnr_gcd_route_spef.tcl").read_text()
    lines = spef.splitlines()
    assert lines[-1].startswith("write_timing_model ")
    assert any(line.startswith("read_spef ") for line in lines[:-1])
    assert report["macro_views"]["parasitics_source"] == "post_route_spef"
    assert report["macro_views"]["timing_models"] == [
        _timing_model(tmp_path, CORNERS[0], "post_route_spef")
    ]
    assert not any(w.startswith("macro_views:") for w in report["warnings"])


def test_incomplete_spef_annotation_is_warned(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, macro_views=True, post_route_spef=True
    )
    _stub_openroad_success_with_post_route_spef(
        monkeypatch, design_nets_annotated=2, design_nets_total=3
    )
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_view_writers(monkeypatch)

    report = run_place_and_route(request_path)

    assert any(w.startswith("macro_views:") for w in report["warnings"])


def test_null_when_route_is_not_reached(tmp_path, monkeypatch):
    request_path, calls = _setup(
        tmp_path, monkeypatch, macro_views=True, target_stage="place"
    )

    report = run_place_and_route(request_path)

    assert report["macro_views"] is None
    assert calls == []


def test_success_without_a_written_view_is_an_error(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, write=False, macro_views=True)

    with pytest.raises(PlaceAndRouteError, match="wrote no file at .*abstract.lef"):
        run_place_and_route(request_path)


def test_success_without_a_written_corner_model_is_an_error(tmp_path, monkeypatch):
    request_path, _calls = _setup(
        tmp_path,
        monkeypatch,
        omit="write_timing_model",
        macro_views=True,
        post_route_spef=True,
    )

    with pytest.raises(
        PlaceAndRouteError, match="wrote no file at .*gcd__tt_025C_1v80.lib"
    ):
        run_place_and_route(request_path)


def test_rerouting_without_the_field_removes_earlier_views(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    run_place_and_route(request_path)
    _write_request(tmp_path / "request.json", _base_request())

    run_place_and_route(request_path)

    assert not (_stage_dir(tmp_path) / "gcd.abstract.lef").exists()
    assert not (_stage_dir(tmp_path) / "gcd.timing.lib").exists()
    assert not (_stage_dir(tmp_path) / "gcd__tt_025C_1v80.lib").exists()


def test_resume_reruns_route_when_a_view_is_missing(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    first = run_place_and_route(request_path)

    reused = run_place_and_route(request_path, resume=True)
    assert reused["resume"]["resumed_stages"] == list(place_and_route.STAGE_ORDER)
    assert reused["macro_views"] == first["macro_views"]

    (_stage_dir(tmp_path) / "gcd.timing.lib").unlink()
    rerun = run_place_and_route(request_path, resume=True)
    assert rerun["resume"]["resumed_stages"] == ["floorplan", "place", "cts"]
    assert rerun["macro_views"] == first["macro_views"]


@pytest.mark.parametrize("portable", [False, True])
def test_check_rehashes_both_views(tmp_path, monkeypatch, portable):
    (tmp_path / ".git").mkdir()
    request_path, _calls = _setup(
        tmp_path, monkeypatch, macro_views=True, portable_paths=portable
    )
    report = run_place_and_route(request_path)
    if portable:
        assert report["macro_views"]["lef"]["path"] == {
            "path": ".klt/place-and-route/gcd.abstract.lef",
            "scope": "repo",
        }
    report_path = _commit(tmp_path, report)

    matching = check_place_and_route_report(report_path, request_path)
    assert matching["status"] == "match"
    assert len(matching["checks"]) == 5

    lef = _stage_dir(tmp_path) / "gcd.abstract.lef"
    lef.write_text(lef.read_text() + "# edited\n")
    edited = check_place_and_route_report(report_path, request_path)
    assert edited["status"] == "drifted"
    assert _drifted(edited) == [
        ("macro_views.lef.content_hash", ".klt/place-and-route/gcd.abstract.lef")
    ]

    (_stage_dir(tmp_path) / "gcd.timing.lib").unlink()
    deleted = check_place_and_route_report(report_path, request_path)
    assert [field for field, _file in _drifted(deleted)] == [
        "macro_views.lef.content_hash",
        "macro_views.lib.content_hash",
    ]
    assert deleted["checks"][-2]["actual"] is None


def test_check_of_a_report_from_before_timing_models_is_unchanged(
    tmp_path, monkeypatch
):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    report = run_place_and_route(request_path)
    del report["macro_views"]["timing_models"]
    report_path = _commit(tmp_path, report)

    result = check_place_and_route_report(report_path, request_path)

    assert result["status"] == "match"
    assert len(result["checks"]) == 4


def test_check_never_passes_on_a_timing_model_record_it_cannot_read(
    tmp_path, monkeypatch
):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    report = run_place_and_route(request_path)
    for models in ("trust me", [{"corner": "../../etc/passwd", "lib": {}}], ["x"]):
        report["macro_views"]["timing_models"] = models
        result = check_place_and_route_report(_commit(tmp_path, report), request_path)
        assert result["status"] == "drifted"


def test_check_text_names_the_drifted_file(tmp_path, monkeypatch, capsys):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    report_path = _commit(tmp_path, run_place_and_route(request_path))
    (_stage_dir(tmp_path) / "gcd.timing.lib").unlink()

    assert main(["place-and-route", request_path, "--check", report_path]) != 0
    assert "gcd.timing.lib" in capsys.readouterr().out


def test_check_text_names_a_drifted_timing_model(tmp_path, monkeypatch, capsys):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    report_path = _commit(tmp_path, run_place_and_route(request_path))
    (_stage_dir(tmp_path) / "gcd__tt_025C_1v80.lib").unlink()

    assert main(["place-and-route", request_path, "--check", report_path]) != 0
    assert "gcd__tt_025C_1v80.lib" in capsys.readouterr().out


def test_check_of_a_report_without_views_is_unchanged(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch)
    report_path = _commit(tmp_path, run_place_and_route(request_path))

    result = check_place_and_route_report(report_path, request_path)

    assert result["status"] == "match"
    assert [c["field"] for c in result["checks"]] == [
        "provenance.input.content_hash",
        "provenance.deck.content_hash",
    ]


def test_check_of_a_malformed_views_record_is_never_a_pass(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    report = run_place_and_route(request_path)
    report["macro_views"] = "trust me"

    result = check_place_and_route_report(_commit(tmp_path, report), request_path)

    assert result["status"] == "drifted"


def test_rerun_ignores_location_and_run_dependent_header(tmp_path, monkeypatch):
    request_path, _calls = _setup(
        tmp_path, monkeypatch, stamp=True, macro_views=True, pdk=SWEEP
    )
    committed = run_place_and_route(request_path)
    for name in (
        "gcd.timing.lib",
        "gcd.abstract.lef",
        *(f"gcd__{c}.lib" for c in CORNERS),
    ):
        assert "run " not in (_stage_dir(tmp_path) / name).read_text()
    # A consumer's scrubbed copy: only the file names still agree.
    for key in ("lef", "lib"):
        view = committed["macro_views"][key]
        view["path"] = "elsewhere/" + os.path.basename(view["path"])
    for model in committed["macro_views"]["timing_models"]:
        model["lib"]["path"] = "elsewhere/" + os.path.basename(model["lib"]["path"])

    result = rerun_place_and_route_report(_commit(tmp_path, committed), request_path)

    assert result["status"] == "match", result

    committed["macro_views"]["timing_models"][1]["lib"]["content_hash"] = "sha256:0"
    result = rerun_place_and_route_report(_commit(tmp_path, committed), request_path)
    assert result["status"] == "drifted"


# --------------------------------------------------------------------------- #
# Other entry points
# --------------------------------------------------------------------------- #


def test_each_rebuild_corner_emits_and_checks_its_own_views(tmp_path, monkeypatch):
    _isolate_pdk(monkeypatch, tmp_path)
    for corner in CORNERS:
        _make_pdk_install(tmp_path / "install", "sky130A", corner=corner)
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            pdk={"cell_library": "sky130_fd_sc_hd", "rebuild_corners": CORNERS},
            macro_views=True,
        ),
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_view_writers(monkeypatch)

    report = run_place_and_route(request_path)

    for run in report["corner_runs"]:
        views = run["macro_views"]
        assert views["liberty_corner"] == run["corner"]
        for key in ("lef", "lib"):
            assert os.path.dirname(views[key]["path"]) == run["output_dir"]
        # Each unit sweeps both shipped corners, into its own directory.
        assert [m["corner"] for m in views["timing_models"]] == SWEPT
        assert all(
            os.path.dirname(m["lib"]["path"]) == run["output_dir"]
            for m in views["timing_models"]
        )
    report_path = _commit(tmp_path, report)
    assert check_place_and_route_report(report_path, request_path)["status"] == "match"

    (_stage_dir(tmp_path) / CORNERS[1] / f"gcd__{CORNERS[1]}.lib").write_text(
        "edited\n"
    )
    result = check_place_and_route_report(report_path, request_path)
    assert _drifted(result) == [
        (
            f"corner_runs[{CORNERS[1]}].macro_views.timing_models[{CORNERS[1]}].lib.content_hash",
            f".klt/place-and-route/{CORNERS[1]}/gcd__{CORNERS[1]}.lib",
        )
    ]


def test_from_def_rejects_the_field(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, macro_views=True)
    routed = _write(tmp_path / "gcd.def", "fake def\n")

    with pytest.raises(PlaceAndRouteError, match="--from-def.*macro_views"):
        run_merge_from_def(request_path, str(routed))
