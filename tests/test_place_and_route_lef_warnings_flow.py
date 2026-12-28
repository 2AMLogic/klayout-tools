"""``klt place-and-route`` wiring of the technology-LEF rule skip scan
(issue #10982) -- the counterpart of ``test_place_and_route_lef_warnings``,
which pins the scan point itself.

With the sibling suites' stubbed OpenROAD these tests pin: the response's
``lef_rule_coverage`` block and ``status`` ``ok_partial`` naming each skipped
rule once, on either stream, with the metal-density ``coverage`` declaration
untouched; an unchanged ``ok`` and empty ``warnings`` without a skipped rule;
exit ``0`` in both formats; ``request.fail_on_skipped_lef_rule`` off by
default and, when set, the standard error envelope naming the rule after the
first stage that discloses it; recovery from the committed scan
on ``--resume``; and the ``pdk.rebuild_corners`` aggregate on the local and
batch backends.
"""

# ruff: noqa: F401, F811  (the `fake` fixture is imported from a sibling module)

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.lef_rule_skips import assert_lef_rule_skips
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools import place_and_route_lef_warnings as lef_warnings
from klayout_tools.cli import main
from klayout_tools.coverage import RESULT_FULL, RESULT_PARTIAL, coverage_state
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import (
    _BASE_STRAPS,
    _base_request,
    _fake_def,
)
from test_place_and_route import (
    _setup_success_env as _setup_pnr_env,
)
from test_place_and_route import (
    _stub_openroad_success as _stub_pnr_openroad,
)
from test_place_and_route_batch import _run as _run_batch
from test_place_and_route_batch import fake
from test_place_and_route_corners import CORNERS
from test_place_and_route_corners import _setup as _setup_corners
from test_place_and_route_resume import _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: Verbatim disclosures from OpenROAD ``26Q3-1510-g6cb3f2b704``.
_ODB_0254 = (
    "[WARNING ODB-0254] unsupported LEF58_SPACING property for layer metA "
    ':"SPACING 0.09 SAMEMASK ; "'
)
_ODB_0279 = (
    "[WARNING ODB-0279] parse mismatch in layer property LEF58_MINSTEP for "
    'layer metA : "MINSTEP notanumber ;"'
)


def _records(*lines: str) -> list[lef_warnings.LefRuleSkip]:
    return lef_warnings.lef_rule_skip_records("\n".join(lines))


def _complete_power_def() -> str:
    return _fake_def(
        masters={
            "sky130_fd_sc_hd__nand2_1": 4,
            "sky130_fd_sc_hd__tapvpwrvgnd_1": 3,
        },
        special_nets=(("VPWR", 6, 4, 2), ("VGND", 6, 4, 2)),
    )


def _setup_env(tmp_path, monkeypatch, **overrides) -> str:
    """A `place`-stage request with complete measured power delivery, so
    `warnings` is `[]` before #10982's producer (the clean baseline)."""
    return _setup_pnr_env(
        tmp_path,
        monkeypatch,
        target_stage="place",
        power={"power_net": "VPWR", "ground_net": "VGND", "straps": _BASE_STRAPS},
        **overrides,
    )


def _stub_pnr_with_lef_warnings(
    monkeypatch, lines: list[str], *, stderr: bool = False, **stub_kwargs
) -> None:
    """Wrap the shared P&R fake so every stage's output carries the disclosure
    lines, exactly as a real run produces them (on either stream)."""
    _stub_pnr_openroad(monkeypatch, **stub_kwargs)
    inner = subprocess.run

    def fake_run(cmd, **kwargs):
        result = inner(cmd, **kwargs)
        if cmd[:2] == ["openroad", "-version"]:
            return result
        head = list(lines)
        return subprocess.CompletedProcess(
            args=result.args,
            returncode=result.returncode,
            stdout="\n".join([*([] if stderr else head), result.stdout]),
            stderr="\n".join([*(head if stderr else []), result.stderr]),
        )

    monkeypatch.setattr(place_and_route.subprocess, "run", fake_run)


def _stub_skipping_pnr(monkeypatch, lines: list[str] | None = None, **kwargs) -> None:
    _stub_pnr_with_lef_warnings(
        monkeypatch,
        lines if lines is not None else [_ODB_0254],
        stages=("floorplan", "place"),
        def_text=_complete_power_def(),
        **kwargs,
    )


def _lef_warning(report: dict) -> str:
    (warning,) = [w for w in report["warnings"] if "technology LEF rule" in w]
    return warning


# --- Single run. ---


def test_run_lists_each_skipped_rule_once_and_reports_ok_partial(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch)
    _stub_skipping_pnr(monkeypatch, [_ODB_0254, _ODB_0279])

    report = run_place_and_route(request_path)

    assert_lef_rule_skips(
        report, [("metA", "LEF58_MINSTEP"), ("metA", "LEF58_SPACING")]
    )
    block = report["lef_rule_coverage"]
    assert len(block["skipped"]) == 2
    assert coverage_state({"coverage": block}) == RESULT_PARTIAL
    assert "metA LEF58_SPACING [ODB-0254]" in _lef_warning(report)
    assert "metA LEF58_MINSTEP [ODB-0279]" in _lef_warning(report)
    # The metal-density declaration (#2781) keeps its own keys untouched.
    assert report["coverage"] == place_and_route._coverage_declaration()
    assert set(report["coverage"]) == {"metal_density_fill", "density_compliance"}


def test_clean_run_keeps_status_ok_and_adds_no_warning(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch)
    _stub_pnr_openroad(
        monkeypatch, stages=("floorplan", "place"), def_text=_complete_power_def()
    )

    report = run_place_and_route(request_path)

    assert_lef_rule_skips(report, [])
    assert coverage_state({"coverage": report["lef_rule_coverage"]}) == RESULT_FULL


def test_stderr_only_disclosures_count(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch)
    _stub_skipping_pnr(monkeypatch, stderr=True)

    report = run_place_and_route(request_path)

    assert_lef_rule_skips(report, [("metA", "LEF58_SPACING")])


def test_cli_exits_zero_for_ok_partial_in_both_formats(tmp_path, monkeypatch, capsys):
    request_path = _setup_env(tmp_path, monkeypatch)
    _stub_skipping_pnr(monkeypatch)

    assert main(["place-and-route", request_path, "--format", "json"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["lef_rule_coverage"]["skipped_rules"][0]["layer"] == "metA"
    assert "metA LEF58_SPACING [ODB-0254]" in captured.err
    assert main(["place-and-route", request_path, "--format", "text"]) == 0
    assert "status: ok_partial" in capsys.readouterr().out


# --- `request.fail_on_skipped_lef_rule`. ---


def test_fail_on_skipped_lef_rule_is_off_by_default(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch)
    _stub_skipping_pnr(monkeypatch)

    assert run_place_and_route(request_path)["status"] == "ok_partial"


def test_fail_on_skipped_lef_rule_refuses_naming_the_rule(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch, fail_on_skipped_lef_rule=True)
    _stub_skipping_pnr(monkeypatch)

    with pytest.raises(PlaceAndRouteError) as refused:
        run_place_and_route(request_path)

    assert refused.value.code == "lef_rule_skipped"
    assert "'floorplan' stage" in str(refused.value)
    assert "metA LEF58_SPACING [ODB-0254]" in str(refused.value)
    assert refused.value.details == {
        "stage": "floorplan",
        "lef_rule_skips": _records(_ODB_0254),
    }


def test_fail_on_skipped_lef_rule_stops_after_the_first_stage(tmp_path, monkeypatch):
    request_path = _setup_env(
        tmp_path,
        monkeypatch,
        fail_on_skipped_lef_rule=True,
        outputs={"dir": "artifacts"},
    )
    _stub_skipping_pnr(monkeypatch)
    ran = _record_stage_runs(monkeypatch)

    with pytest.raises(PlaceAndRouteError):
        run_place_and_route(request_path)

    assert ran == ["floorplan"]
    commit = tmp_path / "artifacts" / "gcd_floorplan.commit.json"
    assert json.loads(commit.read_text())["lef_rule_skips"] == _records(_ODB_0254)


@pytest.mark.parametrize(
    ("message", "layer", "property_name", "code"),
    [
        (
            "[WARNING ODB-0255] parse mismatch in layer property LEF58_SPACING "
            'ENDOFLINE for layer met1 :"SPACING 0.09 ENDOFLINE BROKEN ; "',
            "met1",
            "LEF58_SPACING",
            "ODB-0255",
        ),
        (
            "[WARNING ODB-0355] parse mismatch in layer property LEF58_SPACING "
            "WRONGDIRECTION for layer met2",
            "met2",
            "LEF58_SPACING",
            "ODB-0355",
        ),
        (
            "[WARNING ODB-0281] parse mismatch in layer property LEF58_Pitch for layer",
            None,
            "LEF58_Pitch",
            "ODB-0281",
        ),
    ],
)
def test_openroad_parse_mismatches_warn_or_refuse(
    tmp_path, monkeypatch, message, layer, property_name, code
):
    request_path = _setup_env(tmp_path, monkeypatch)
    _stub_skipping_pnr(monkeypatch, [message])

    report = run_place_and_route(request_path)

    assert report["status"] == "ok_partial"
    record = {
        "layer": layer,
        "property": property_name,
        "code": code,
        "kind": "parse_mismatch",
        "level": "warning",
        "message": message,
    }
    assert report["lef_rule_coverage"]["skipped_rules"] == [record]
    request = Path(request_path)
    request.write_text(
        json.dumps(dict(json.loads(request.read_text()), fail_on_skipped_lef_rule=True))
    )
    with pytest.raises(PlaceAndRouteError) as refused:
        run_place_and_route(request_path)
    assert refused.value.code == "lef_rule_skipped"
    assert refused.value.details == {"stage": "floorplan", "lef_rule_skips": [record]}


def test_cli_refusal_is_the_standard_error_envelope(tmp_path, monkeypatch, capsys):
    request_path = _setup_env(tmp_path, monkeypatch, fail_on_skipped_lef_rule=True)
    _stub_skipping_pnr(monkeypatch)

    assert main(["place-and-route", request_path, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "place-and-route"
    assert error["code"] == "lef_rule_skipped"
    assert "metA LEF58_SPACING [ODB-0254]" in error["message"]
    assert error["lef_rule_skips"][0]["property"] == "LEF58_SPACING"


def test_engine_failure_outranks_the_skipped_rule_refusal(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch, fail_on_skipped_lef_rule=True)
    _stub_skipping_pnr(monkeypatch)
    inner = place_and_route.subprocess.run
    monkeypatch.setattr(
        place_and_route.subprocess,
        "run",
        lambda cmd, **kwargs: (
            fake_completed(returncode=1, stdout=f"{_ODB_0254}\n[ERROR ORD-0001] boom\n")
            if cmd[:2] != ["openroad", "-version"]
            else inner(cmd, **kwargs)
        ),
    )

    with pytest.raises(PlaceAndRouteError) as failed:
        run_place_and_route(request_path)

    assert failed.value.code != "lef_rule_skipped"
    assert not (failed.value.details or {}).get("lef_rule_skips")


def test_non_boolean_flag_is_a_request_error(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch)
    path = Path(request_path)
    path.write_text(
        json.dumps(_base_request(fail_on_skipped_lef_rule="yes")), encoding="utf-8"
    )

    with pytest.raises(
        PlaceAndRouteError, match="request.fail_on_skipped_lef_rule must be a boolean"
    ):
        run_place_and_route(request_path)


# --- `--resume` and `pdk.rebuild_corners`. ---


def test_resume_recovers_the_rule_from_committed_scans_once(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch, outputs={"dir": "artifacts"})
    _stub_skipping_pnr(monkeypatch)
    first = run_place_and_route(request_path)
    _stub_pnr_openroad(
        monkeypatch, stages=("floorplan", "place"), def_text=_complete_power_def()
    )
    ran = _record_stage_runs(monkeypatch)

    resumed = run_place_and_route(request_path, resume=True)

    assert ran == []
    assert resumed["resume"]["resumed_stages"] == ["floorplan", "place"]
    assert_lef_rule_skips(resumed, [("metA", "LEF58_SPACING")])
    assert resumed["lef_rule_coverage"] == first["lef_rule_coverage"]


def test_strict_resume_refuses_after_stdout_is_archived(tmp_path, monkeypatch):
    request_path = _setup_env(tmp_path, monkeypatch, outputs={"dir": "artifacts"})
    _stub_skipping_pnr(monkeypatch)
    first = run_place_and_route(request_path)
    assert first["status"] == "ok_partial"
    invocation = first["engine_logs"][0]["invocation_id"]
    logs = tmp_path / "artifacts" / "openroad-logs" / invocation
    (logs / "stdout.log").rename(logs / "stdout.archived")
    assert (logs / "stderr.log").is_file()
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["fail_on_skipped_lef_rule"] = True
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")
    ran = _record_stage_runs(monkeypatch)

    with pytest.raises(PlaceAndRouteError) as refused:
        run_place_and_route(request_path, resume=True)

    assert ran == []
    assert refused.value.code == "lef_rule_skipped"
    assert refused.value.details == {
        "stage": "floorplan",
        "lef_rule_skips": _records(_ODB_0254),
    }


def test_resume_replays_a_legacy_stage_then_reuses_its_clean_scan(
    tmp_path, monkeypatch
):
    request_path = _setup_env(tmp_path, monkeypatch, outputs={"dir": "artifacts"})
    _stub_skipping_pnr(monkeypatch, [])
    first = run_place_and_route(request_path)
    output = tmp_path / "artifacts"
    commit = output / "gcd_floorplan.commit.json"
    record = json.loads(commit.read_text())
    assert record.pop("lef_rule_skips") == []
    record["schema"] = "klt.place_and_route.stage_commit/1"
    commit.write_text(json.dumps(record))
    stdout = (
        output
        / "openroad-logs"
        / first["engine_logs"][0]["invocation_id"]
        / "stdout.log"
    )
    stdout.unlink()
    ran = _record_stage_runs(monkeypatch)

    replayed = run_place_and_route(request_path, resume=True)

    assert ran == ["floorplan", "place"]
    assert replayed["resume"]["resumed_stages"] == []
    assert json.loads(commit.read_text())["lef_rule_skips"] == []
    stdout = (
        output
        / "openroad-logs"
        / replayed["engine_logs"][0]["invocation_id"]
        / "stdout.log"
    )
    stdout.unlink()
    ran.clear()
    resumed = run_place_and_route(request_path, resume=True)
    assert ran == []
    assert resumed["resume"]["resumed_stages"] == ["floorplan", "place"]
    assert resumed["lef_rule_coverage"] == first["lef_rule_coverage"]


def _warn_corner(monkeypatch, corner: str, lines: list[str]) -> None:
    """Prepend the disclosure lines to every OpenROAD launch under
    ``<corner>/``, the way a real unit's own LEF read would."""
    inner = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        result = inner(cmd, **kwargs)
        if cmd[:2] == ["openroad", "-version"] or f"/{corner}/" not in cmd[-1]:
            return result
        return subprocess.CompletedProcess(
            args=result.args,
            returncode=result.returncode,
            stdout="\n".join([*lines, result.stdout]),
            stderr=result.stderr,
        )

    patch_openroad_run(monkeypatch, fake_run)


def test_rebuild_corners_partial_unit_makes_the_aggregate_partial(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_corners(tmp_path, monkeypatch)
    _stub_pnr_openroad(monkeypatch, stages=("floorplan",))
    _warn_corner(monkeypatch, CORNERS[0], [_ODB_0254])

    report = run_place_and_route(request_path)

    assert report["status"] == "ok_partial"
    assert report["failed_corners"] == []
    first, second = report["corner_runs"]
    assert_lef_rule_skips(first, [("metA", "LEF58_SPACING")], check_warnings=False)
    assert_lef_rule_skips(second, [], check_warnings=False)

    assert main(["place-and-route", request_path, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok_partial"
    assert main(["place-and-route", request_path, "--format", "text"]) == 0
    out = capsys.readouterr().out
    assert "status: ok_partial" in out
    assert f"{CORNERS[0]}: ok_partial, worst_slack_ns=" in out
    assert f"{CORNERS[1]}: ok, worst_slack_ns=" in out


def test_rebuild_corners_strict_flag_fails_only_the_skipping_unit(
    tmp_path, monkeypatch
):
    request_path = _setup_corners(tmp_path, monkeypatch)
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["fail_on_skipped_lef_rule"] = True
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")
    _stub_pnr_openroad(monkeypatch, stages=("floorplan",))
    _warn_corner(monkeypatch, CORNERS[1], [_ODB_0254])

    report = run_place_and_route(request_path)

    assert report["status"] == "failed"
    assert report["failed_corners"] == [CORNERS[1]]
    first, second = report["corner_runs"]
    assert first["status"] == "ok"
    assert second["status"] == "failed"
    assert second["error_code"] == "lef_rule_skipped"
    assert "metA LEF58_SPACING [ODB-0254]" in second["error"]


def test_batch_backend_accepts_an_ok_partial_unit(fake):
    outputs = fake.default_outputs(CORNERS[0])
    report = json.loads(outputs["report.json"])
    report["status"] = "ok_partial"
    outputs["report.json"] = json.dumps(report)
    fake.outputs[CORNERS[0]] = outputs

    report = _run_batch(fake)

    assert report["status"] == "ok_partial"
    assert report["failed_corners"] == []
    first, second = report["corner_runs"]
    assert (first["status"], second["status"]) == ("ok_partial", "ok")
    assert report["engine_version"] == "26Q3"
