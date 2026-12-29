"""``klt place-and-route --eco`` (issue #11364): the parsed response, the
run against a stubbed engine, and the CLI.

The ECO document and the generated sessions are
``tests/test_place_and_route_eco.py``; the real-engine tier is
``tests/test_place_and_route_eco_live.py``. Here a fake engine writes the
artifacts a real session leaves (guide files, the DRC report, the outputs)
and prints the marker blocks, covering the ``ok`` and ``failed`` verdicts,
the refusal paths, and that the inputs keep their bytes.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools.cli import main
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_eco import run_eco
from klayout_tools.place_and_route_eco_report import (
    guide_changes,
    guide_coverage,
    parse_applied_edits,
    parse_check,
    parse_grid,
    parse_placement,
    parse_routing,
)
from klayout_tools.place_and_route_eco_script import check_markers
from test_place_and_route import _setup_success_env
from test_place_and_route_eco import _document, _write

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_VERSION = "26Q3-771-gdeadbeef"
_CLEAN_ANTENNA = (
    "===KLT_ANTENNA_VIOLATIONS_BEGIN===\nFound 0 net violations.\n"
    "===KLT_ANTENNA_VIOLATIONS_END===\n"
)


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def _block(
    where: str, check: str, violators: int, sentinel: str = "KLT_ECO_CHECK_OK"
) -> str:
    begin, end = check_markers(where, check)
    rows = "".join(f"pin_{i}/A 1.50 1.92 -0.42 (VIOLATED)\n" for i in range(violators))
    return f"{begin}\nmax slew\n{rows}{sentinel}\n{end}\n"


def test_parse_check_distinguishes_zero_from_not_run():
    stdout = _block("BEFORE_EST", "MAX_TRANSITION", 0) + _block(
        "BEFORE_EST", "MAX_CAPACITANCE", 2
    )
    assert parse_check(stdout, "BEFORE_EST", "MAX_TRANSITION") == {
        "coverage": "checked",
        "unit": "ns",
        "violation_count": 0,
    }
    assert parse_check(stdout, "BEFORE_EST", "MAX_CAPACITANCE")["violation_count"] == 2
    not_run = parse_check(stdout, "AFTER_EST", "MAX_TRANSITION")
    assert not_run["coverage"] == "not_run" and not_run["violation_count"] is None
    unsupported = parse_check(
        _block("AFTER_EST", "MAX_TRANSITION", 3, "KLT_ECO_CHECK_UNSUPPORTED boom"),
        "AFTER_EST",
        "MAX_TRANSITION",
    )
    assert unsupported["coverage"] == "unsupported"
    assert unsupported["violation_count"] is None
    assert "boom" in unsupported["reason"]


def test_parse_grid_routing_and_placement():
    stdout = "\n".join(
        [
            "===KLT_ECO_GRID_BEGIN===",
            "KLT_ECO_GRID_X 0 6900 13800 20700",
            "KLT_ECO_GRID_Y 0 6900 13800 20700",
            "KLT_ECO_DBU 1000",
            "===KLT_ECO_GRID_END===",
            "===KLT_ECO_ROUTED_BEGIN===",
            "KLT_ECO_DESIGN_IS_ROUTED 1",
            "===KLT_ECO_ROUTED_END===",
            "KLT_ECO_FILLER_COUNT 12",
            "===KLT_ECO_MOVES_BEGIN===",
            "KLT_ECO_MOVED _5_ 1000 2000 1500 2000",
            "===KLT_ECO_MOVES_END===",
        ]
    )
    grid = [0, 6900, 13800, 20700]
    assert parse_grid(stdout) == (grid, grid, 1000)
    assert parse_routing(stdout) == {"design_is_routed": True}
    assert parse_routing("") == {"design_is_routed": None}
    assert parse_placement(stdout, 1000) == {
        "moved_instance_count": 1,
        "moved_instances": [
            {"instance": "_5_", "from_um": [1.0, 2.0], "to_um": [1.5, 2.0]}
        ],
        "filler_count": 12,
    }
    assert parse_placement("", None)["moved_instances"] == []


@pytest.mark.parametrize(
    "line",
    [
        "0" * 26 + "x",
        "0" * 26 + "\r",
        "0 6900 13800 [INFO GRT-0001] interleaved",
    ],
)
def test_parse_grid_rejects_a_garbled_grid_line_promptly(line):
    stdout = (
        f"===KLT_ECO_GRID_BEGIN===\nKLT_ECO_GRID_X {line}\n"
        "KLT_ECO_GRID_Y 0 6900\nKLT_ECO_DBU 1000\n===KLT_ECO_GRID_END===\n"
    )
    started = time.monotonic()
    assert parse_grid(stdout) == ([], [], None)
    # A backtracking pattern takes seconds on 26 digits and doubles per digit;
    # the bound is loose so a loaded runner does not trip it.
    assert time.monotonic() - started < 1.0


def test_parse_grid_accepts_negative_coordinates_and_a_trailing_space():
    stdout = (
        "===KLT_ECO_GRID_BEGIN===\nKLT_ECO_GRID_X -6900 0 6900 \n"
        "KLT_ECO_GRID_Y 0\n===KLT_ECO_GRID_END===\n"
    )
    assert parse_grid(stdout) == ([-6900, 0, 6900], [0], None)


def test_parse_applied_edits_collects_targeted_nets():
    stdout = "\n".join(
        [
            "KLT_ECO_BUFFERED 1 eco_buf_01 _126_ eco_buf_0_net1",
            "KLT_ECO_RESIZED 0 _149_ nor2b_1 nor2b_4",
            "KLT_ECO_RESIZED_NET 0 busy",
            "KLT_ECO_RESIZED_NET 0 _126_",
            "KLT_ECO_FINAL inserted eco_buf_01 29440 10880 buf_2",
            "KLT_ECO_FINAL resized _149_ 26680 13600 nor2b_4",
        ]
    )
    applied = parse_applied_edits(stdout, frozenset({"_126_"}), 1000)
    assert applied["targeted_nets"] == ["_126_", "busy", "eco_buf_0_net1"]
    assert applied["inserted_buffers"] == [
        {
            "instance": "eco_buf_01",
            "net": "_126_",
            "new_net": "eco_buf_0_net1",
            "x_um": 29.44,
            "y_um": 10.88,
            "cell": "buf_2",
        }
    ]
    assert applied["resized_instances"][0]["to"] == "nor2b_4"
    missing = parse_applied_edits("", frozenset(), None)
    assert missing["inserted_buffers"] == []


def test_guide_coverage_ignores_reordered_split_and_duplicated_boxes(tmp_path):
    grid = [0, 6900, 13800, 20700]
    before = _write(
        tmp_path / "before.guide",
        "a\n(\n0 0 13800 6900 met1\n6900 6900 13800 13800 met2\n)\n"
        "b\n(\n0 0 13800 6900 met1\n)\n"
        "c\n(\n0 0 6900 6900 met1\n)\n",
    )
    after = _write(
        tmp_path / "after.guide",
        "a\n(\n6900 6900 13800 13800 met2\n0 0 6900 6900 met1\n"
        "6900 0 13800 6900 met1\n)\n"
        "b\n(\n0 0 6900 6900 met1\n6900 0 13800 6900 met1\n0 0 6900 6900 met1\n)\n"
        "c\n(\n0 0 13800 6900 met1\n)\n"
        "new\n(\n0 0 6900 6900 met1\n)\n",
    )
    layers: dict[str, int] = {}
    first = guide_coverage(before, grid, grid, layers)
    second = guide_coverage(after, grid, grid, layers)
    changes = guide_changes(first, second, frozenset({"a", "new"}))
    assert changes == {
        "basis": "gcell_coverage",
        "compared_net_count": 3,
        "changed_net_count": 1,
        "targeted_changed_net_count": 0,
        "untargeted_changed_net_count": 1,
        "untargeted_changed_nets": ["c"],
        "untargeted_changed_nets_sampled": False,
        "new_nets": ["new"],
        "removed_nets": [],
    }


def test_guide_changes_cap_the_untargeted_sample():
    before = {f"n{i}": frozenset({(0, 0, 0)}) for i in range(25)}
    after = {f"n{i}": frozenset({(0, 0, 1)}) for i in range(25)}
    changes = guide_changes(before, after, frozenset())
    assert changes["untargeted_changed_net_count"] == 25
    assert len(changes["untargeted_changed_nets"]) == 20
    assert changes["untargeted_changed_nets_sampled"] is True


# --------------------------------------------------------------------------- #
# End to end against a stubbed engine
# --------------------------------------------------------------------------- #
def _repair_stdout(*, routed: int = 1, drc_lines: int = 0, moves: bool = False) -> str:
    spef = _block("BEFORE_SPEF", "MAX_TRANSITION", 7) + _block(
        "BEFORE_SPEF", "MAX_CAPACITANCE", 1
    )
    moves_block = (
        "===KLT_ECO_MOVES_BEGIN===\nKLT_ECO_MOVED _9_ 1000 2000 1500 2000\n"
        "===KLT_ECO_MOVES_END===\n"
        if moves
        else "===KLT_ECO_MOVES_BEGIN===\n===KLT_ECO_MOVES_END===\n"
    )
    return (
        f"OpenROAD {_VERSION}\n"
        + spef
        + _block("BEFORE_EST", "MAX_TRANSITION", 21)
        + _block("BEFORE_EST", "MAX_CAPACITANCE", 1)
        + _CLEAN_ANTENNA
        + "KLT_ECO_BUFFERED 1 eco_buf_01 _126_ eco_buf_0_net1\n"
        "KLT_ECO_RESIZED 0 _149_ nor2b_1 nor2b_4\n"
        "KLT_ECO_RESIZED_NET 0 busy\n"
        "===KLT_ECO_GRID_BEGIN===\nKLT_ECO_GRID_X 0 6900 13800 20700\n"
        "KLT_ECO_GRID_Y 0 6900 13800 20700\nKLT_ECO_DBU 1000\n===KLT_ECO_GRID_END===\n"
        f"===KLT_ECO_ROUTED_BEGIN===\nKLT_ECO_DESIGN_IS_ROUTED {routed}\n"
        "===KLT_ECO_ROUTED_END===\n"
        "===KLT_ROUTING_COMPLETENESS_BEGIN===\n"
        "KLT_ROUTING_COMPLETENESS signal_nets=10 unrouted=0\n"
        "===KLT_ROUTING_COMPLETENESS_END===\n"
        "KLT_ECO_FILLER_COUNT 12\n"
        + moves_block
        + "KLT_ECO_FINAL inserted eco_buf_01 29440 10880 lib__buf_2\n"
        "KLT_ECO_FINAL resized _149_ 26680 13600 lib__nor2b_4\n"
        "KLT_ECO_COMPLETE\n"
    )


_AFTER_STDOUT = (
    f"OpenROAD {_VERSION}\n"
    + _block("AFTER_EST", "MAX_TRANSITION", 0)
    + _block("AFTER_EST", "MAX_CAPACITANCE", 0)
    + _CLEAN_ANTENNA
    + "KLT_ECO_COMPLETE\n"
)


def _stub_engine(monkeypatch, tmp_path: Path, *, routed: int = 1, moves: bool = False):
    """A fake engine writing every artifact the real sessions leave."""
    calls: list[str] = []
    odb_path = str(tmp_path / "top_route.odb")

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout=f"{_VERSION} \n")
        metrics_path, script_path = cmd[-2], cmd[-1]
        Path(metrics_path).write_text("{}", encoding="utf-8")
        calls.append(Path(script_path).name)
        if script_path.endswith("_eco.tcl"):
            out = Path(script_path).parent
            # The caller's database rides along the script's own inputs.
            assert odb_path in kwargs["env"]["KLT_OPENROAD_INPUT_FILES"].splitlines()
            _write(
                out / "top_eco_before.guide",
                "_126_\n(\n0 0 6900 6900 met1\n)\nother\n(\n0 0 6900 6900 met1\n)\n",
            )
            _write(
                out / "top_eco.guide",
                "_126_\n(\n0 0 13800 6900 met1\n)\nother\n(\n0 0 6900 6900 met1\n)\n"
                "eco_buf_0_net1\n(\n0 0 6900 6900 met1\n)\n",
            )
            (out / "top_eco_route_drc.rpt").write_text("", encoding="utf-8")
            for name in ("top_eco.odb", "top_eco.def", "top_eco.v"):
                (out / name).write_text(f"fake {name}\n", encoding="utf-8")
            return fake_completed(stdout=_repair_stdout(routed=routed, moves=moves))
        assert script_path.endswith("_eco_after.tcl"), script_path
        return fake_completed(stdout=_AFTER_STDOUT)

    patch_openroad_run(monkeypatch, fake_run)
    return calls


def _eco_env(tmp_path: Path, monkeypatch, **document) -> tuple[str, str]:
    request = _setup_success_env(tmp_path, monkeypatch, hdl_toplevel="top")
    _write(tmp_path / "top.spef", "*D_NET a 1.0\n")
    eco = tmp_path / "eco.json"
    eco.write_text(
        json.dumps(_document(tmp_path, **{"spef": "top.spef", **document})),
        encoding="utf-8",
    )
    return request, str(eco)


def test_run_eco_reports_the_repair(tmp_path, monkeypatch, capsys):
    request, eco = _eco_env(tmp_path, monkeypatch)
    odb = tmp_path / "top_route.odb"
    before = hashlib.sha256(odb.read_bytes()).hexdigest()
    calls = _stub_engine(monkeypatch, tmp_path)
    report = run_eco(request, eco)
    assert calls == ["top_eco.tcl", "top_eco_after.tcl"]
    assert report["status"] == "ok"
    assert report["engine_version"] == _VERSION
    assert report["hdl_toplevel"] == "top"
    assert report["odb_path"] == str(
        tmp_path / ".klt" / "place-and-route" / "top_eco.odb"
    )
    edits = report["eco"]["edits"]
    assert (
        edits["requested_count"],
        edits["resize_count"],
        edits["buffer_count"],
    ) == (2, 1, 1)
    assert edits["targeted_nets"] == ["_126_", "busy", "eco_buf_0_net1"]
    assert edits["inserted_buffers"][0]["instance"] == "eco_buf_01"
    assert edits["resized_instances"][0]["x_um"] == 26.68
    checks = report["eco"]["electrical_checks"]
    assert set(checks["before"]) == {"input_spef", "global_routing_estimate"}
    assert checks["before"]["input_spef"]["max_transition"]["violation_count"] == 7
    estimate = checks["before"]["global_routing_estimate"]["max_transition"]
    assert estimate["violation_count"] == 21
    assert checks["after"]["parasitic_basis"] == "global_routing_estimate"
    assert checks["after"]["max_transition"]["violation_count"] == 0
    assert checks["input_spef_times_the_edited_design"] is False
    guides = report["eco"]["guide_changes"]
    assert (guides["compared_net_count"], guides["changed_net_count"]) == (2, 1)
    assert (
        guides["targeted_changed_net_count"],
        guides["untargeted_changed_net_count"],
    ) == (1, 0)
    assert guides["new_nets"] == ["eco_buf_0_net1"]
    routing = report["eco"]["routing"]
    assert routing["design_is_routed"] is True
    assert routing["route_drc_violation_count"] == 0
    assert routing["unrouted_net_count"] == 0
    assert routing["signal_net_count"] == 10
    assert report["eco"]["placement"] == {
        "moved_instance_count": 0,
        "moved_instances": [],
        "filler_count": 12,
    }
    assert report["eco"]["input"]["content_hash"].startswith("sha256:")
    assert report["provenance"]["input"]["role"] == "layout"
    assert report["warnings"] == []
    assert hashlib.sha256(odb.read_bytes()).hexdigest() == before
    assert capsys.readouterr().out == ""


def test_run_eco_without_a_spef_reports_no_spef_measurement(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch, spef=None)
    _stub_engine(monkeypatch, tmp_path)
    report = run_eco(request, eco)
    checks = report["eco"]["electrical_checks"]
    assert set(checks["before"]) == {"global_routing_estimate"}
    assert report["eco"]["input"]["spef_path"] is None
    assert checks["input_spef_times_the_edited_design"] is False


def test_run_eco_fails_on_drc_unrouted_or_unrouted_design(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, tmp_path, routed=0)
    report = run_eco(request, eco)
    assert report["status"] == "failed"
    assert report["eco"]["routing"]["design_is_routed"] is False
    assert any("routed" in warning for warning in report["warnings"])


def test_run_eco_warns_about_moved_instances(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, tmp_path, moves=True)
    report = run_eco(request, eco)
    assert report["status"] == "ok"
    assert report["eco"]["placement"]["moved_instance_count"] == 1
    assert report["eco"]["placement"]["moved_instances"][0]["instance"] == "_9_"
    assert any("_9_" in warning for warning in report["warnings"])


def test_run_eco_engine_failure_names_the_edit(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout=f"{_VERSION} \n")
        return fake_completed(
            returncode=1,
            stderr=(
                "Error: top_eco.tcl, 179 eco edits[1]: instance '_nope_' "
                "is not in the design\n"
            ),
        )

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PlaceAndRouteError, match="edits\\[1\\]: instance '_nope_'"):
        run_eco(request, eco)


def test_run_eco_refuses_to_overwrite_its_input(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch)
    odb = tmp_path / ".klt" / "place-and-route" / "top_eco.odb"
    odb.parent.mkdir(parents=True)
    odb.write_bytes(b"previous round")
    Path(eco).write_text(
        json.dumps(_document(tmp_path, odb=str(odb))), encoding="utf-8"
    )
    with pytest.raises(PlaceAndRouteError, match="overwrite its own input"):
        run_eco(request, eco)


def test_run_eco_refuses_flow_only_request_fields(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch)
    document = json.loads(Path(request).read_text(encoding="utf-8"))
    document["post_route_spef"] = True
    request = _write(Path(request), json.dumps(document))
    with pytest.raises(PlaceAndRouteError, match="request.post_route_spef"):
        run_eco(request, eco)


def test_run_eco_needs_a_wire_rc_model(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch)
    document = json.loads(Path(request).read_text(encoding="utf-8"))
    del document["io"]
    request = _write(Path(request), json.dumps(document))
    with pytest.raises(
        PlaceAndRouteError, match="request.io.layer_v or request.library.wire_rc"
    ):
        run_eco(request, eco)


def test_cli_json_and_text(tmp_path, monkeypatch, capsys):
    request, eco = _eco_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, tmp_path)
    assert main(["place-and-route", request, "--eco", eco, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ok"
    assert main(["place-and-route", request, "--eco", eco]) == 0
    text = capsys.readouterr().out
    assert "status: ok" in text
    assert "edits: 2 requested (1 resize, 1 buffer), 2 applied" in text
    assert "before input_spef: 7 / 1" in text
    assert "before global_routing_estimate: 21 / 1" in text
    assert "after  global_routing_estimate: 0 / 0" in text
    assert (
        "guide changes: 1 of 2 compared nets (1 targeted, 0 untargeted); new nets: 1"
    ) in text
    assert "route_drc_violation_count=0 unrouted_net_count=0" in text


def test_cli_failure_exits_one_with_the_report(tmp_path, monkeypatch, capsys):
    request, eco = _eco_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, tmp_path, routed=0)
    assert main(["place-and-route", request, "--eco", eco, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "failed"
    assert "klt place-and-route: warning:" in captured.err
    assert main(["place-and-route", request, "--eco", eco]) == 1
    captured = capsys.readouterr()
    assert "status: failed" in captured.out
    assert "klt place-and-route: warning: the engine does not report" in captured.err


@pytest.mark.parametrize(
    "flags",
    [
        ["--from-def", "x.def"],
        ["--check", "report.json"],
        ["--resume"],
        ["--rerun"],
        ["--backend", "batch"],
        ["--wait-for-capacity", "1"],
        ["--submit-only"],
        ["--attach", "manifest.json"],
        ["--job-status", "job-1"],
    ],
)
def test_cli_refuses_flag_combinations(tmp_path, monkeypatch, capsys, flags):
    request, eco = _eco_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, tmp_path)
    argv = ["place-and-route", request, "--eco", eco, "--format", "json", *flags]
    assert main(argv) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["message"].startswith("--eco cannot be combined with ")
    assert error["message"].endswith(flags[0])


def test_cli_reports_a_bad_document(tmp_path, monkeypatch, capsys):
    request, eco = _eco_env(tmp_path, monkeypatch)
    Path(eco).write_text(
        json.dumps({"odb": "top_route.odb", "edits": []}), encoding="utf-8"
    )
    assert main(["place-and-route", request, "--eco", eco, "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "at least one edit" in error["message"]
