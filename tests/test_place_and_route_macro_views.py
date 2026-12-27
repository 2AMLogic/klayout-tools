"""``request.macro_views`` (issue #11141): the abstract LEF and Liberty timing
model of the routed block, their report keys and ``--check``.

Reuses ``test_place_and_route``'s fake PDK install and stubbed OpenROAD, plus
a layer that acts out ``write_abstract_lef``/``write_timing_model``. Only the
last test runs a real engine.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    check_place_and_route_report,
    rerun_place_and_route_report,
    run_place_and_route,
)
from klayout_tools.place_and_route_batch_job import unit_request
from klayout_tools.place_and_route_merge_only import run_merge_from_def
from test_place_and_route import (
    _REAL_SKY130_PNR_VARIANT,
    _TCL_PATH_WORD,
    HAVE_OPENROAD,
    _base_request,
    _decode_tcl_path,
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

CORNERS = ["tt_025C_1v80", "ss_100C_1v60"]
_VIEW_COMMANDS = ("write_abstract_lef", "write_timing_model")


def _stub_view_writers(
    monkeypatch, *, stamp: bool = False, write: bool = True
) -> list[tuple[str, str]]:
    """Act out the view commands of whichever script the installed fake just
    ran. ``stamp`` gives every file header text unique to that write; ``write``
    false reports success without writing. Returns ``(script, command)``."""
    base_fake_run = place_and_route.subprocess.run
    calls: list[tuple[str, str]] = []
    serial = itertools.count()

    def fake_run(cmd, **kwargs):
        completed = base_fake_run(cmd, **kwargs)
        if cmd[:2] == ["openroad", "-version"]:
            return completed
        for line in Path(cmd[-1]).read_text().splitlines():
            command = line.split(" ", 1)[0]
            if command not in _VIEW_COMMANDS:
                continue
            calls.append((Path(cmd[-1]).name, command))
            if not write:
                continue
            path = Path(_decode_tcl_path(re.findall(_TCL_PATH_WORD, line)[-1]))
            run = next(serial)
            if command == "write_abstract_lef":
                header = f"# written by run {run}\n" if stamp else ""
                path.write_text(header + "VERSION 5.8 ;\nMACRO gcd\nEND gcd\n")
            else:
                header = (
                    f'  date : "run {run}";\n  comment : "run {run}";\n'
                    if stamp
                    else '  comment : "";\n'
                )
                path.write_text("library (gcd) {\n" + header + "}\n")
        return completed

    patch_openroad_run(monkeypatch, fake_run)
    return calls


def _setup(
    tmp_path, monkeypatch, *, stamp: bool = False, write: bool = True, **overrides
) -> tuple[str, list[tuple[str, str]]]:
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    if overrides.get("post_route_spef"):
        _stub_openroad_success_with_post_route_spef(monkeypatch)
        _stub_run_extract_for_post_route_spef(monkeypatch)
    else:
        _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return request_path, _stub_view_writers(monkeypatch, stamp=stamp, write=write)


def _stage_dir(tmp_path) -> Path:
    return tmp_path / ".klt" / "place-and-route"


def _commit(tmp_path, report: dict) -> str:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return str(path)


def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _drifted(result: dict) -> list[tuple[str, str | None]]:
    return [(c["field"], c.get("file")) for c in result["checks"] if not c["match"]]


# --------------------------------------------------------------------------- #
# Request, stage scripts and report
# --------------------------------------------------------------------------- #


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
        assert lines[-1].startswith("write_timing_model -library_name gcd ")
        assert "-cell_name gcd " in lines[-1]


def test_report_lists_both_views(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)

    report = run_place_and_route(request_path)

    lef = _stage_dir(tmp_path) / "gcd.abstract.lef"
    lib = _stage_dir(tmp_path) / "gcd.timing.lib"
    assert report["macro_views"] == {
        "cell_name": "gcd",
        "lef": {"path": str(lef), "content_hash": _sha(lef)},
        "lib": {"path": str(lib), "content_hash": _sha(lib)},
        "liberty_corner": "tt_025C_1v80",
        "parasitics_source": "global_routing_estimate",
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
    ]
    spef = (_stage_dir(tmp_path) / "pnr_gcd_route_spef.tcl").read_text()
    lines = spef.splitlines()
    assert lines[-1].startswith("write_timing_model ")
    assert any(line.startswith("read_spef ") for line in lines[:-1])
    assert report["macro_views"]["parasitics_source"] == "post_route_spef"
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


def test_rerouting_without_the_field_removes_earlier_views(tmp_path, monkeypatch):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    run_place_and_route(request_path)
    _write_request(tmp_path / "request.json", _base_request())

    run_place_and_route(request_path)

    assert not (_stage_dir(tmp_path) / "gcd.abstract.lef").exists()
    assert not (_stage_dir(tmp_path) / "gcd.timing.lib").exists()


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


# --------------------------------------------------------------------------- #
# `--check` / `--rerun`
# --------------------------------------------------------------------------- #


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
    assert len(matching["checks"]) == 4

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
    assert deleted["checks"][-1]["actual"] is None


def test_check_text_names_the_drifted_file(tmp_path, monkeypatch, capsys):
    request_path, _calls = _setup(tmp_path, monkeypatch, macro_views=True)
    report_path = _commit(tmp_path, run_place_and_route(request_path))
    (_stage_dir(tmp_path) / "gcd.timing.lib").unlink()

    assert main(["place-and-route", request_path, "--check", report_path]) != 0
    assert "gcd.timing.lib" in capsys.readouterr().out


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
    request_path, _calls = _setup(tmp_path, monkeypatch, stamp=True, macro_views=True)
    committed = run_place_and_route(request_path)
    lib = _stage_dir(tmp_path) / "gcd.timing.lib"
    assert "run " not in lib.read_text()
    assert "run " not in (_stage_dir(tmp_path) / "gcd.abstract.lef").read_text()
    # A consumer's scrubbed copy: only the file names still agree.
    for key in ("lef", "lib"):
        view = committed["macro_views"][key]
        view["path"] = "elsewhere/" + os.path.basename(view["path"])

    result = rerun_place_and_route_report(_commit(tmp_path, committed), request_path)

    assert result["status"] == "match", result

    committed["macro_views"]["lib"]["content_hash"] = "sha256:0"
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
    report_path = _commit(tmp_path, report)
    assert check_place_and_route_report(report_path, request_path)["status"] == "match"

    (_stage_dir(tmp_path) / CORNERS[1] / "gcd.timing.lib").write_text("edited\n")
    result = check_place_and_route_report(report_path, request_path)
    assert _drifted(result) == [
        (
            f"corner_runs[{CORNERS[1]}].macro_views.lib.content_hash",
            f".klt/place-and-route/{CORNERS[1]}/gcd.timing.lib",
        )
    ]


def test_from_def_rejects_the_field(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, macro_views=True)
    routed = _write(tmp_path / "gcd.def", "fake def\n")

    with pytest.raises(PlaceAndRouteError, match="--from-def.*macro_views"):
        run_merge_from_def(request_path, str(routed))


def test_batch_unit_request_carries_the_field():
    request = _base_request(macro_views=True, backend="batch")

    assert unit_request(request, None)["macro_views"] is True


# --------------------------------------------------------------------------- #
# Real OpenROAD
# --------------------------------------------------------------------------- #

_COUNTER = """module ctr (clk, rst_n, en, q);
  input clk, rst_n, en;
  output [1:0] q;
  wire [1:0] q, d;
  wire c;
  sky130_fd_sc_hd__xor2_1 x0 (.A(q[0]), .B(en), .X(d[0]));
  sky130_fd_sc_hd__and2_1 a0 (.A(q[0]), .B(en), .X(c));
  sky130_fd_sc_hd__xor2_1 x1 (.A(q[1]), .B(c), .X(d[1]));
  sky130_fd_sc_hd__dfrtp_1 f0 (.CLK(clk), .D(d[0]), .RESET_B(rst_n), .Q(q[0]));
  sky130_fd_sc_hd__dfrtp_1 f1 (.CLK(clk), .D(d[1]), .RESET_B(rst_n), .Q(q[1]));
endmodule
"""

_PARENT = """module parent (input clk, rst_n, en, output [1:0] q);
  ctr u0 (.clk(clk), .rst_n(rst_n), .en(en), .q(q));
endmodule
"""


@pytest.mark.skipif(not HAVE_OPENROAD, reason="openroad is not installed")
@pytest.mark.skipif(
    _REAL_SKY130_PNR_VARIANT is None,
    reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
)
@pytest.mark.parametrize("spef", [False, True], ids=["estimate", "spef"])
def test_openroad_reads_both_views_back(tmp_path, monkeypatch, spef):
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ctr.v").write_text(_COUNTER)
    (tmp_path / "parent.v").write_text(_PARENT)
    floorplan = _base_request()["floorplan"] | {"utilization_pct": 20}
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            netlist="ctr.v",
            hdl_toplevel="ctr",
            floorplan=floorplan | {"core_margin_um": 10.0},
            constraints={"clock_port": "clk", "clock_period_ns": 10},
            post_route_spef=spef,
            macro_views=True,
        ),
    )

    report = run_place_and_route(request_path)

    views = report["macro_views"]
    assert views["parasitics_source"] == (
        "post_route_spef" if spef else "global_routing_estimate"
    )
    report_path = _commit(tmp_path, report)
    assert check_place_and_route_report(report_path, request_path)["status"] == "match"

    # A parent design that instantiates the block links against the two views.
    library = Path(root) / variant / "libs.ref" / "sky130_fd_sc_hd"
    script = tmp_path / "read_back.tcl"
    script.write_text(
        "\n".join(
            [
                f"read_lef {library}/techlef/sky130_fd_sc_hd__nom.tlef",
                f"read_lef {library}/lef/sky130_fd_sc_hd.lef",
                f"read_lef {views['lef']['path']}",
                f"read_liberty {library}/lib/sky130_fd_sc_hd__tt_025C_1v80.lib",
                f"read_liberty {views['lib']['path']}",
                f"read_verilog {tmp_path / 'parent.v'}",
                "link_design parent",
                "create_clock -name clk -period 10 [get_ports clk]",
                "set_input_delay -clock clk 1.0 [get_ports en]",
                "set block [ord::get_db_block]",
                'puts "MASTER [[[$block findInst u0] getMaster] getName]"',
                "report_checks -path_delay max -through [get_pins u0/en]",
                "",
            ]
        )
    )
    completed = subprocess.run(
        ["openroad", "-no_init", "-exit", str(script)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert "[ERROR" not in output
    assert "MASTER ctr" in output
    assert "library setup time" in output
