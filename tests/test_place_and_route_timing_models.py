"""Per-corner Liberty timing models of the routed block (``pdk.sweep_corners``
with ``request.macro_views``, issue #11290): one session and one
``<hdl_toplevel>__<corner>.lib`` per swept corner, each finished so ``klt
liberty check --lef`` passes and checked against the abstract LEF, with the
report keys, ``--resume`` and ``--check`` that follow. Shares the fakes of
``test_place_and_route_macro_views.py``; the real engine runs in
``test_place_and_route_macro_views_live.py``.
"""

from __future__ import annotations

import os

import pytest

from helpers.place_and_route_macro_view_fakes import (
    _LEF,
    _LEF_EXTRA_PIN,
    CORNERS,
    SWEEP,
    SWEPT,
    _commit,
    _drifted,
    _lib,
    _setup,
    _stage_dir,
    _stub_view_writers,
    _timing_model,
    _timing_script,
)
from klayout_tools import place_and_route
from klayout_tools import place_and_route_macro_models as macro_models
from klayout_tools.cli import main
from klayout_tools.place_and_route import (
    check_place_and_route_report,
    run_place_and_route,
)
from klayout_tools.place_and_route_macro_views import (
    check_timing_model,
    corner_lib_paths,
    finalize_timing_model,
)
from test_place_and_route import _base_request, _make_pdk_install, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_each_swept_corner_gets_its_own_timing_model_session(tmp_path, monkeypatch):
    request_path, calls = _setup(
        tmp_path, monkeypatch, macro_views=True, post_route_spef=True, pdk=SWEEP
    )

    report = run_place_and_route(request_path)

    # One session per swept corner, after the route session's two views and
    # the read_spef session, each over the same routed checkpoint and the same
    # SPEF with that corner's Liberty.
    assert calls[3:] == [
        (f"pnr_gcd_timing_{corner}.tcl", "write_timing_model") for corner in SWEPT
    ]
    install = tmp_path / "install" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "lib"
    spef = _stage_dir(tmp_path) / "gcd_route.spef"
    for corner in SWEPT:
        lines = _timing_script(tmp_path, corner).read_text().splitlines()
        assert lines[0] == f"read_db {_stage_dir(tmp_path) / 'gcd_route.odb'}"
        assert lines[1] == f"read_liberty {install / f'sky130_fd_sc_hd__{corner}.lib'}"
        assert lines[-2] == f"read_spef {spef}"
        assert lines[-1] == (
            f"write_timing_model -library_name gcd__{corner} -cell_name gcd "
            f"{_stage_dir(tmp_path) / 'gcd.timing_models' / f'gcd__{corner}.lib'}"
        )
        assert "estimate_parasitics" not in "\n".join(lines)
        assert any(
            line.startswith("create_clock -name clk -period 1.1 ") for line in lines
        )
    assert report["macro_views"]["timing_models"] == [
        _timing_model(tmp_path, corner, "post_route_spef") for corner in SWEPT
    ]
    # The LEF is one, and describes the one routed layout every model shares.
    assert report["macro_views"]["lef"]["path"] == str(
        _stage_dir(tmp_path) / "gcd.abstract.lef"
    )
    assert not any(w.startswith("macro_views:") for w in report["warnings"])


def test_only_the_swept_corners_are_modelled(tmp_path, monkeypatch):
    """A corner the sweep leaves out gets no model, ``pdk.corner`` included:
    ``lib`` is that corner's model, and ``timing_models[]`` covers exactly
    what ``corners[]`` times."""
    request_path, _calls = _setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        post_route_spef=True,
        pdk={**SWEEP, "sweep_corners": [CORNERS[1]]},
    )

    report = run_place_and_route(request_path)

    assert (
        [m["corner"] for m in report["macro_views"]["timing_models"]]
        == [c["name"] for c in report["corners"]]
        == [CORNERS[1]]
    )
    assert report["macro_views"]["liberty_corner"] == CORNERS[0]
    assert not (
        _stage_dir(tmp_path) / "gcd.timing_models" / f"gcd__{CORNERS[0]}.lib"
    ).exists()


@pytest.mark.parametrize("boundary", [False, True])
def test_empty_sweep_narrates_only_a_clean_run_corner_session(
    tmp_path, monkeypatch, boundary
):
    steps: list = []
    real_step = macro_models.post_route_step
    monkeypatch.setattr(
        macro_models,
        "post_route_step",
        lambda step: steps.append(step) or real_step(step),
    )
    constraints = {"clock_port": "clk", "clock_period_ns": 1.1}
    if boundary:
        constraints["output_load_pf"] = 0.1
    request_path, calls = _setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        constraints=constraints,
        pdk={**SWEEP, "sweep_corners": []},
    )

    report = run_place_and_route(request_path)

    assert report["macro_views"]["timing_models"] == []
    assert steps == (["timing_models"] if boundary else [])
    model_session = "pnr_gcd_timing_@lib.tcl" if boundary else "pnr_gcd_route.tcl"
    assert calls == [
        ("pnr_gcd_route.tcl", "write_abstract_lef"),
        (model_session, "write_timing_model"),
    ]


def test_an_omitted_sweep_models_every_shipped_corner(tmp_path, monkeypatch):
    request_path, _calls = _setup(
        tmp_path, monkeypatch, macro_views=True, pdk={"cell_library": "sky130_fd_sc_hd"}
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=CORNERS[1])

    report = run_place_and_route(request_path)

    # An omitted `sweep_corners` sweeps every shipped corner, so it models
    # every shipped corner too.
    assert [m["corner"] for m in report["macro_views"]["timing_models"]] == SWEPT


def test_without_post_route_spef_the_models_are_estimates(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True, pdk=SWEEP)

    report = run_place_and_route(request_path)

    for corner in CORNERS:
        lines = _timing_script(tmp_path, corner).read_text().splitlines()
        assert "estimate_parasitics -global_routing" in lines
        assert not any(line.startswith("read_spef ") for line in lines)
        assert any(line.startswith("set_wire_rc ") for line in lines)
    assert report["macro_views"]["timing_models"] == [
        _timing_model(tmp_path, corner, "global_routing_estimate") for corner in SWEPT
    ]


def test_every_written_model_is_finished_and_passes_its_check(tmp_path, monkeypatch):
    request_path, _calls = _setup(
        tmp_path, monkeypatch, macro_views=True, post_route_spef=True, pdk=SWEEP
    )

    report = run_place_and_route(request_path)

    # OpenROAD's `area` with no `;` is terminated, and the LEF's power pins
    # -- which `write_timing_model` leaves out -- are declared, in every
    # model including the pdk.corner one.
    for name in (
        "gcd.timing.lib",
        *(f"gcd.timing_models/gcd__{corner}.lib" for corner in CORNERS),
    ):
        text = (_stage_dir(tmp_path) / name).read_text()
        assert "    area : 4267.827;\n" in text
        assert "    pg_pin(VPWR) {\n      pg_type : primary_power;\n    }\n" in text
        assert "    pg_pin(VGND) {\n      pg_type : primary_ground;\n    }\n" in text
    for model in report["macro_views"]["timing_models"]:
        assert model["liberty_check"] == {
            "status": "pass",
            "finding_count": 0,
            "findings": [],
        }
    lef = _stage_dir(tmp_path) / "gcd.abstract.lef"
    for corner in CORNERS:
        verdict = check_timing_model(
            str(_stage_dir(tmp_path) / "gcd.timing_models" / f"gcd__{corner}.lib"),
            str(lef),
        )
        assert verdict["status"] == "pass"


def test_a_model_that_fails_its_check_is_reported_not_raised(tmp_path, monkeypatch):
    # A pin the LEF declares that no model has: the parent's ORD-2001.
    request_path, _calls = _setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        post_route_spef=True,
        pdk=SWEEP,
        lef=_LEF.replace("  PIN z\n", _LEF_EXTRA_PIN + "  PIN z\n"),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    for model in report["macro_views"]["timing_models"]:
        assert model["liberty_check"]["status"] == "fail"
        assert [f["code"] for f in model["liberty_check"]["findings"]] == [
            "lef_only_pins"
        ]
        assert "spare" in model["liberty_check"]["findings"][0]["message"]
    warned = [
        w for w in report["warnings"] if w.startswith("macro_views: the timing model")
    ]
    assert "written at pdk.corner" in warned[0]
    assert [w.split("'")[1] for w in warned[1:]] == SWEPT
    assert all("lef_only_pins" in w for w in warned)


def test_the_run_corner_model_is_checked_when_nothing_is_swept(tmp_path, monkeypatch):
    request_path, _calls = _setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        pdk={**SWEEP, "sweep_corners": []},
        lef=_LEF.replace("  PIN z\n", _LEF_EXTRA_PIN + "  PIN z\n"),
    )

    report = run_place_and_route(request_path)

    check = report["macro_views"]["lib"]["liberty_check"]
    # The pin finding, and no `library_name_mismatch` beside it.
    assert [f["code"] for f in check["findings"]] == ["lef_only_pins"]
    assert any(
        "written at pdk.corner" in w and "macro_views.lib.liberty_check" in w
        for w in report["warnings"]
    )


def test_another_designs_prefixed_views_survive_cleanup(tmp_path, monkeypatch):
    """``gcd__tile``'s files start with ``gcd__``; they are not ``gcd``'s."""
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True, pdk=SWEEP)
    stage_dir = _stage_dir(tmp_path)
    sibling = [
        stage_dir / "gcd__tile.timing.lib",
        stage_dir / "gcd__tile.timing_models" / f"gcd__tile__{CORNERS[0]}.lib",
    ]
    for path in sibling:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("library")

    run_place_and_route(request_path)
    _write_request(tmp_path / "request.json", _base_request(pdk=SWEEP))
    run_place_and_route(request_path)

    assert [path.read_text() for path in sibling] == ["library"] * len(sibling)
    assert not (stage_dir / "gcd.timing_models").exists()


def test_a_dotted_corner_name_cannot_overwrite_another_designs_model(
    tmp_path, monkeypatch
):
    """Corner ``tile.timing`` of ``gcd`` and ``gcd__tile``'s own
    ``<name>.timing.lib`` share a file name, so they may not share a
    directory."""
    pdk = {**SWEEP, "sweep_corners": ["tile.timing"]}
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True, pdk=pdk)
    other = _stage_dir(tmp_path) / "gcd__tile.timing.lib"
    other.parent.mkdir(parents=True)
    other.write_text("library")

    report = run_place_and_route(request_path)

    assert other.read_text() == "library"
    (model,) = report["macro_views"]["timing_models"]
    assert model["liberty_check"]["status"] == "pass"
    assert model["lib"]["path"] == str(
        _stage_dir(tmp_path) / "gcd.timing_models" / "gcd__tile.timing.lib"
    )


def test_resume_never_certifies_an_earlier_runs_model(tmp_path, monkeypatch):
    """``--resume`` skips the route-stage cleanup, so a session that reports
    success without writing must not find the previous file in its place."""
    request_path, _calls = _setup(
        tmp_path, monkeypatch, macro_views=True, post_route_spef=True, pdk=SWEEP
    )
    run_place_and_route(request_path)
    stale = _stage_dir(tmp_path) / "gcd.timing_models" / f"gcd__{SWEPT[0]}.lib"
    stale.write_text(stale.read_text().replace("0.28301", "8.00000"))
    _stub_view_writers(monkeypatch, omit="write_timing_model")

    with pytest.raises(place_and_route.PlaceAndRouteError, match="wrote no file"):
        run_place_and_route(request_path, resume=True)

    assert not stale.exists()


def test_a_corner_the_writer_accepts_is_one_check_can_read(tmp_path, monkeypatch):
    request_path, _calls = _setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        pdk={**SWEEP, "sweep_corners": [CORNERS[0], "_cold"]},
    )
    report = run_place_and_route(request_path)
    assert (_stage_dir(tmp_path) / "gcd.timing_models" / "gcd___cold.lib").exists()

    result = check_place_and_route_report(_commit(tmp_path, report), request_path)

    assert result["status"] == "match", _drifted(result)


def test_rerouting_removes_a_model_for_a_corner_no_longer_swept(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True, pdk=SWEEP)
    run_place_and_route(request_path)
    _write_request(
        tmp_path / "request.json",
        _base_request(macro_views=True, pdk={**SWEEP, "sweep_corners": [CORNERS[0]]}),
    )

    run_place_and_route(request_path)

    assert (
        _stage_dir(tmp_path) / "gcd.timing_models" / f"gcd__{CORNERS[0]}.lib"
    ).exists()
    assert not (
        _stage_dir(tmp_path) / "gcd.timing_models" / f"gcd__{CORNERS[1]}.lib"
    ).exists()


def test_resume_regenerates_the_models_without_rerouting_route(tmp_path, monkeypatch):
    request_path, _calls = _setup(
        tmp_path, monkeypatch, macro_views=True, post_route_spef=True, pdk=SWEEP
    )
    first = run_place_and_route(request_path)

    (_stage_dir(tmp_path) / "gcd.timing_models" / f"gcd__{CORNERS[1]}.lib").unlink()
    reused = run_place_and_route(request_path, resume=True)

    # Written after the stages, like the read_spef session's model: a missing
    # one costs its own two-second session, never a re-route.
    assert reused["resume"]["resumed_stages"] == list(place_and_route.STAGE_ORDER)
    assert reused["macro_views"] == first["macro_views"]


def test_finalize_terminates_the_area_and_adds_the_lefs_power_pins(tmp_path):
    lef = tmp_path / "blk.abstract.lef"
    lef.write_text(_LEF.replace("gcd", "blk"))
    model = tmp_path / "blk__tt.lib"
    model.write_text(
        _lib("blk__tt", cell="blk").replace(
            '  comment : "";\n', '  comment : "Fri Dec 25";\n  date : "Dec 25";\n'
        )
    )

    finalize_timing_model(str(model), str(lef), "blk")

    text = model.read_text()
    assert text.index('cell ("blk") {\n') < text.index("pg_pin(VPWR)")
    assert text.index("pg_pin(VGND)") < text.index("area : 4267.827;\n")
    assert "4267.827\n" not in text
    assert '"Fri Dec 25"' not in text
    assert "  date :" not in text
    # Idempotent: a second pass changes nothing.
    finalize_timing_model(str(model), str(lef), "blk")
    assert model.read_text() == text


def test_finalize_leaves_a_model_it_cannot_read_to_the_check(tmp_path):
    lef = tmp_path / "blk.abstract.lef"
    lef.write_text(_LEF)
    model = tmp_path / "gcd__tt.lib"
    model.write_text('library (gcd__tt) {\n  cell ("gcd") {\n    area : 1 \n')

    finalize_timing_model(str(model), str(lef), "gcd")

    assert model.read_text() == 'library (gcd__tt) {\n  cell ("gcd") {\n    area : 1;\n'


def test_check_reports_a_delay_only_output_arc(tmp_path):
    lef = tmp_path / "gcd.abstract.lef"
    lef.write_text(_LEF)
    model = tmp_path / "gcd__tt.lib"
    model.write_text(
        _lib("gcd__tt").replace(
            '        rise_transition(scalar) { values("0.05000"); }\n', ""
        )
    )
    finalize_timing_model(str(model), str(lef), "gcd")

    verdict = check_timing_model(str(model), str(lef))

    assert verdict["finding_count"] == 1
    assert [f["code"] for f in verdict["findings"]] == [
        "output_transition_table_missing"
    ]
    assert "rise_transition missing" in verdict["findings"][0]["message"]


def test_corner_lib_paths_are_the_ones_in_the_designs_directory(tmp_path):
    assert corner_lib_paths(str(tmp_path), "gcd") == []
    models = tmp_path / "gcd.timing_models"
    models.mkdir()
    for name in ["gcd__tt.lib", "gcd___x.lib", "other__x.lib", "gcd__notes.txt"]:
        (models / name).write_text("")
    (tmp_path / "gcd__tile.timing.lib").write_text("")

    assert [os.path.basename(p) for p in corner_lib_paths(str(tmp_path), "gcd")] == [
        "gcd___x.lib",
        "gcd__tt.lib",
    ]


@pytest.mark.parametrize("portable", [False, True])
def test_check_rehashes_each_timing_model(tmp_path, monkeypatch, portable):
    (tmp_path / ".git").mkdir()
    request_path, _calls = _setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        post_route_spef=True,
        pdk=SWEEP,
        portable_paths=portable,
    )
    report = run_place_and_route(request_path)
    corner = CORNERS[1]
    model = next(
        m for m in report["macro_views"]["timing_models"] if m["corner"] == corner
    )["lib"]
    if portable:
        assert model["path"] == {
            "path": ".klt/place-and-route/gcd.timing_models/gcd__ss_100C_1v60.lib",
            "scope": "repo",
        }
    report_path = _commit(tmp_path, report)
    assert check_place_and_route_report(report_path, request_path)["status"] == "match"

    edited = _stage_dir(tmp_path) / "gcd.timing_models" / f"gcd__{CORNERS[1]}.lib"
    edited.write_text(edited.read_text().replace("0.28301", "0.28302"))
    assert _drifted(check_place_and_route_report(report_path, request_path)) == [
        (
            f"macro_views.timing_models[{CORNERS[1]}].lib.content_hash",
            ".klt/place-and-route/gcd.timing_models/gcd__ss_100C_1v60.lib",
        )
    ]

    edited.unlink()
    result = check_place_and_route_report(report_path, request_path)
    assert [c for c in result["checks"] if not c["match"]][-1]["actual"] is None


def test_check_never_passes_on_a_timing_model_record_it_cannot_read(
    tmp_path, monkeypatch
):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    report = run_place_and_route(request_path)
    for models in ("trust me", [{"corner": "../../etc/passwd", "lib": {}}], ["x"]):
        report["macro_views"]["timing_models"] = models
        result = check_place_and_route_report(_commit(tmp_path, report), request_path)
        assert result["status"] == "drifted"


def test_check_text_names_a_drifted_timing_model(tmp_path, monkeypatch, capsys):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    report_path = _commit(tmp_path, run_place_and_route(request_path))
    (_stage_dir(tmp_path) / "gcd.timing_models" / "gcd__tt_025C_1v80.lib").unlink()

    assert main(["place-and-route", request_path, "--check", report_path]) != 0
    assert "gcd__tt_025C_1v80.lib" in capsys.readouterr().out
