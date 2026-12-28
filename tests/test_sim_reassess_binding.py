"""What an archived grade is bound to before ``klt sim-reassess`` reuses it
(issue #11395): the circuit each corner ran, each sibling's policy, the
evidence requirements of a legacy shard, and the path the result is written to.

The real-``ngspice`` cases archive a ramp that stops at 1 V, change one input
so a fresh run would reach the 2 V target, and expect a refusal.
"""

from __future__ import annotations

import copy
import errno
import json
import os
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import grade_view
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools.cli import main, sim_reassess_cmd
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_netlist_identity import request_identity
from klayout_tools.sim_reassess import reassess_report
from test_sim_reassess_ngspice import _MISSED, _REACHED

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_RAMP = "V1 out 0 PWL(0 0 10n {vtop})\nR1 out 0 1k\n"
_SECTIONS = ".lib slow\n.param vtop=1\n.endl\n.lib fast\n.param vtop=3\n.endl\n"
_SUBCKT = ".subckt ramp out\nV1 out 0 PWL(0 0 10n {})\nR1 out 0 1k\n.ends\n"
_MEASUREMENTS = [_REACHED, _MISSED]


def _archive(directory: Path, files: dict[str, str], **request) -> tuple[dict, dict]:
    """``(request, report)`` of a real run, both written into ``directory``."""
    for name, text in files.items():
        (directory / name).write_text(text)
    document = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "0.1n 20n"},
        "measurements": copy.deepcopy(_MEASUREMENTS),
        "options": {"keep_artifacts": True},
        **copy.deepcopy(request),
    }
    (directory / "request.json").write_text(json.dumps(document))
    report = sim.run_sim(str(directory / "request.json"), backend="local")
    (directory / "report.json").write_text(json.dumps(report))
    return document, report


def _reassess(directory: Path, *names: str) -> dict:
    return reassess_report(
        str(directory / "request.json"),
        str(directory / "report.json"),
        list(names or ["thigh"]),
    )


def _rewrite(directory: Path, name: str, document: dict) -> None:
    (directory / name).write_text(json.dumps(document))


def _make_legacy(directory: Path, report: dict) -> None:
    del report["environment"]["request_identity"]
    for corner in report["corners"]:
        corner.pop("process_sections", None)
    _rewrite(directory, "report.json", report)


def _bundle(section: str, **entry) -> dict:
    sections = [{"section": section, **entry}] if entry else [section]
    return {"process": [{"name": "tt", "sections": sections}]}


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("legacy", [False, True])
def test_another_section_under_the_same_process_name_is_refused(tmp_path, legacy):
    files = {"body.spice": _RAMP, "models.lib": _SECTIONS}
    request, report = _archive(
        tmp_path, files, models={"lib": "models.lib"}, corners=_bundle("slow")
    )
    assert report["corners"][0]["process_sections"] == ["slow"]
    if legacy:
        _make_legacy(tmp_path, report)
    assert _reassess(tmp_path)["not_reached"] == 1

    request["corners"] = _bundle("fast")
    _rewrite(tmp_path, "request.json", request)
    with pytest.raises(SimError, match="process sections differ"):
        _reassess(tmp_path)


@_SKIP_NO_NGSPICE
def test_legacy_corner_without_a_deck_cannot_confirm_its_sections(tmp_path):
    files = {"body.spice": _RAMP, "models.lib": _SECTIONS}
    _, report = _archive(
        tmp_path, files, models={"lib": "models.lib"}, corners={"process": ["slow"]}
    )
    report["corners"][0]["artifacts"]["deck"] = None
    _make_legacy(tmp_path, report)

    (row,) = _reassess(tmp_path)["reassess"]["candidates"]

    assert row["reason"] == "definition_unconfirmed"
    assert "corners.process sections" in row["detail"]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "files, request_fields, changed, text, label",
    [
        (
            {"body.spice": _RAMP, "models.lib": _SECTIONS},
            {"models": {"lib": "models.lib"}, "corners": {"process": ["slow"]}},
            "models.lib",
            _SECTIONS.replace("vtop=1", "vtop=3"),
            "models.lib",
        ),
        (
            {"body.spice": _RAMP, "design.spice": ".param vtop=1\n"},
            {"models": {"param_file": "design.spice"}},
            "design.spice",
            ".param vtop=3\n",
            "models.param_file",
        ),
        (
            {"body.spice": _RAMP, "own.lib": _SECTIONS, "models.lib": _SECTIONS},
            {
                "models": {"lib": "models.lib"},
                "corners": _bundle("slow", lib="own.lib"),
            },
            "own.lib",
            _SECTIONS.replace("vtop=1", "vtop=3"),
            "section library",
        ),
        (
            {
                "body.spice": _SUBCKT.format(1) + "X1 out ramp\n",
                "other.spice": _SUBCKT.format(1),
            },
            {
                "netlist_overrides": {
                    "subckt": [{"name": "ramp", "replacement": "other.spice"}]
                }
            },
            "other.spice",
            _SUBCKT.format(3),
            "netlist_overrides replacement",
        ),
    ],
    ids=["models_lib", "param_file", "section_lib", "override"],
)
def test_changed_model_input_contents_are_refused(
    tmp_path, files, request_fields, changed, text, label
):
    _archive(tmp_path, files, **request_fields)
    assert _reassess(tmp_path)["not_reached"] == 1

    (tmp_path / changed).write_text(text)

    with pytest.raises(SimError, match=f"{label} does not match"):
        _reassess(tmp_path)


@_SKIP_NO_NGSPICE
def test_one_legacy_shard_keeps_its_definition_requirements(tmp_path):
    edges = {
        "name": "edges",
        "crossings": {"signal": "v(out)", "level": 0.5, "edge": "rise"},
        "limits": {"min": 1},
    }
    request, report = _archive(
        tmp_path,
        {"body.spice": _RAMP.replace("{vtop}", "1")},
        measurements=[edges, _MISSED],
    )
    request["measurements"][0]["crossings"]["edge"] = "fall"
    _rewrite(tmp_path, "request.json", request)
    # ``klt sim-merge`` of a shard run from this request and one predating
    # the identity, which counted the other edge.
    report["environment"]["request_identity"] = [request_identity(request), None]
    _rewrite(tmp_path, "report.json", report)

    (row,) = _reassess(tmp_path)["reassess"]["candidates"]

    assert (row["outcome"], row["reason"]) == ("retained", "definition_unconfirmed")
    assert "edges" in row["detail"]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "policy, value, archived",
    [("on_unreached", "null", "not_reached"), ("optional", True, "absent")],
)
def test_unselected_sibling_must_keep_its_policy(tmp_path, policy, value, archived):
    sibling = {**_MISSED, "name": "other", "spice": ".meas tran other when v(out)=3"}
    request, report = _archive(
        tmp_path,
        {"body.spice": _RAMP.replace("{vtop}", "1")},
        measurements=[_MISSED, {**sibling, policy: value}],
    )
    statuses = [m["status"] for m in report["corners"][0]["measurements"]]
    assert statuses == ["error", archived]

    del request["measurements"][1][policy]
    _rewrite(tmp_path, "request.json", request)

    with pytest.raises(SimError, match=f"'other' was archived as '{archived}'"):
        _reassess(tmp_path)


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("legacy", [False, True])
def test_par_target_matches_the_null_run(tmp_path, legacy):
    miss = {**_MISSED, "spice": ".meas tran thigh when v(out)=par('1 + 1') rise=1"}
    files = {"body.spice": _RAMP.replace("{vtop}", "1")}
    request, report = _archive(tmp_path, files, measurements=[_REACHED, miss])
    log = Path(report["corners"][0]["artifacts"]["log"]).read_text()
    assert "v(out)=v(pa_00) rise=1 failed!" in log
    if legacy:
        _make_legacy(tmp_path, report)

    derived = _reassess(tmp_path)

    oracle_dir = tmp_path / "oracle"
    oracle_dir.mkdir()
    _, oracle = _archive(
        oracle_dir, files, measurements=[_REACHED, {**miss, "on_unreached": "null"}]
    )
    assert derived["not_reached"] == 1
    assert grade_view(derived) == grade_view(oracle)


def _publish(directory: Path, target: Path) -> int:
    argv = ["sim-reassess", str(directory / "request.json")]
    argv += [str(directory / "report.json"), "--on-unreached-null", "thigh"]
    return main([*argv, "--format", "json", "--report-out", str(target)])


@_SKIP_NO_NGSPICE
def test_report_out_taken_during_grading_is_not_replaced(tmp_path, monkeypatch, capsys):
    _archive(tmp_path, {"body.spice": _RAMP.replace("{vtop}", "1")})
    target = tmp_path / "derived.json"

    def _while_another_run_publishes(*args):
        report = reassess_report(*args)
        target.write_text("another run's report")
        return report

    monkeypatch.setattr(
        sim_reassess_cmd, "reassess_report", _while_another_run_publishes
    )

    assert _publish(tmp_path, target) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "existing path" in captured.err
    assert target.read_text() == "another run's report"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("tmp")]


@_SKIP_NO_NGSPICE
def test_report_out_without_hard_links_still_creates(tmp_path, monkeypatch, capsys):
    _archive(tmp_path, {"body.spice": _RAMP.replace("{vtop}", "1")})
    target = tmp_path / "derived.json"

    def _unsupported(source, destination):
        raise OSError(errno.EPERM, os.strerror(errno.EPERM))

    monkeypatch.setattr(os, "link", _unsupported)

    assert _publish(tmp_path, target) == 0
    assert target.read_text() == capsys.readouterr().out
