"""Refusals, identity checks and the CLI contract of ``klt sim-reassess``
(issue #11395).

The grading itself is in ``test_sim_reassess.py``. Here the archived report
is made by the same stubbed ngspice, then edited by hand where a refusal
needs a report ``klt sim`` would not write.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import (
    OTHER,
    PLAIN_LOG,
    TCROSS,
    archive,
    stub_engine,
    write_request,
)
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_reassess import reassess_report

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_BASE = {"netlist": "body.spice", "analysis": {"kind": "tran", "args": "1n 1u"}}


def _archive(tmp_path: Path, monkeypatch, measurements=None) -> tuple[Path, Path]:
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, measurements or [TCROSS, OTHER])
    return request, archive(tmp_path, request)


def _edit(path: Path, edit) -> Path:
    doc = json.loads(path.read_text())
    edit(doc)
    path.write_text(json.dumps(doc))
    return path


def _error(tmp_path: Path, request: Path, report: Path, *names: str) -> str:
    with pytest.raises(SimError) as excinfo:
        reassess_report(str(request), str(report), [*names])
    return str(excinfo.value)


def _cli(capsys, *argv) -> tuple[int, str, str]:
    code = main(["sim-reassess", "--format", "json", *(str(a) for a in argv)])
    out = capsys.readouterr()
    return code, out.out, out.err


def _request(tmp_path: Path, document: dict, name: str = "other.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(document))
    return path


# --------------------------------------------------------------------------- #
# Identity: the request, the report and the selection
# --------------------------------------------------------------------------- #


def test_a_selected_measurement_missing_from_the_report_is_an_error(
    tmp_path, monkeypatch
):
    request, report = _archive(tmp_path, monkeypatch)
    _edit(
        report,
        lambda d: (
            d.update(measurements=d["measurements"][:1]),
            [c.update(measurements=c["measurements"][:1]) for c in d["corners"]],
        ),
    )
    message = _error(tmp_path, request, report, "other")
    assert "--on-unreached-null names 'other'" in message
    assert "missing from the report" in message


def test_a_request_with_another_measurement_list_does_not_correspond(
    tmp_path, monkeypatch
):
    request, report = _archive(tmp_path, monkeypatch, [TCROSS])
    other = write_request(tmp_path, [TCROSS, OTHER], name="other.json")
    message = _error(tmp_path, other, report, "tcross")
    assert "does not correspond to the report" in message
    assert "[tcross, other]" in message and "[tcross]" in message


def test_a_selected_measurement_missing_from_the_request_is_an_error(
    tmp_path, monkeypatch
):
    request, report = _archive(tmp_path, monkeypatch)
    message = _error(tmp_path, request, report, "tr_high")
    assert "not a measurement of this request" in message and "tcross" in message


def test_a_non_meas_card_cannot_be_selected(tmp_path, monkeypatch):
    expr = {"name": "vmid", "expr": "v(mid)"}
    stub_engine(monkeypatch, PLAIN_LOG + "vmid                 =   1.000e+00\n")
    request = write_request(tmp_path, [TCROSS, expr])
    report = archive(tmp_path, request)
    message = _error(tmp_path, request, report, "vmid")
    assert "not a .meas card" in message and "spice measurement only" in message


def test_a_repeated_selection_is_refused(tmp_path, monkeypatch):
    request, report = _archive(tmp_path, monkeypatch)
    assert "twice" in _error(tmp_path, request, report, "tcross", "tcross")


def test_an_ambiguous_report_identity_is_refused(tmp_path, monkeypatch):
    request, report = _archive(tmp_path, monkeypatch)
    _edit(report, lambda d: d["measurements"].append(dict(d["measurements"][0])))
    message = _error(tmp_path, request, report, "tcross")
    assert "ambiguous measurement identity" in message and "'tcross'" in message


def test_a_corner_reporting_a_measurement_twice_is_refused(tmp_path, monkeypatch):
    request, report = _archive(tmp_path, monkeypatch)
    _edit(
        report,
        lambda d: d["corners"][0]["measurements"].append(
            dict(d["corners"][0]["measurements"][0])
        ),
    )
    message = _error(tmp_path, request, report, "tcross")
    assert "ambiguous measurement identity" in message


# --------------------------------------------------------------------------- #
# Engine and scope
# --------------------------------------------------------------------------- #


def test_a_report_from_another_engine_is_refused(tmp_path, monkeypatch):
    request, report = _archive(tmp_path, monkeypatch)
    _edit(report, lambda d: d["environment"].update(engine="xyce"))
    message = _error(tmp_path, request, report, "tcross")
    assert "engine 'xyce'" in message and "ngspice .meas evidence only" in message


def test_an_xyce_request_is_refused(tmp_path, monkeypatch):
    request, report = _archive(tmp_path, monkeypatch)
    xyce = write_request(tmp_path, [TCROSS, OTHER], engine="xyce", name="xyce.json")
    assert "engine 'xyce'" in _error(tmp_path, xyce, report, "tcross")


@pytest.mark.parametrize(
    "document, fragment",
    [
        ({**_BASE, "monte_carlo": {"n": 5}}, "monte_carlo request"),
        (
            {
                "netlist": "body.spice",
                "analysis_steps": [
                    {"name": "a", "analysis": {"kind": "tran", "args": "1n 1u"}}
                ],
            },
            "analysis_steps[]",
        ),
        (
            {
                **_BASE,
                "measurements": [
                    {
                        "name": "d",
                        "derive": {
                            "from": "x",
                            "axis": "params.k",
                            "reduce": "range",
                            "group_by": [],
                        },
                    },
                    {"name": "x", "expr": "v(in)"},
                ],
            },
            "derive",
        ),
        (
            {"netlist": "body.spice", "decks": [{"netlist": "body.spice"}]},
            "corner request",
        ),
    ],
)
def test_out_of_scope_requests_are_refused(tmp_path, monkeypatch, document, fragment):
    request, report = _archive(tmp_path, monkeypatch)
    other = _request(tmp_path, document)
    assert fragment in _error(tmp_path, other, report, "tcross")


@pytest.mark.parametrize(
    "edit, fragment",
    [
        (
            lambda d: d["corners"][0].update(monte_carlo={"sample_index": 0}),
            "Monte Carlo",
        ),
        (lambda d: d["measurements"][0].update(step="a"), "analysis_steps[]"),
        (lambda d: d["corners"][0].update(steps=[{"name": "a"}]), "analysis_steps[]"),
        (lambda d: d["measurements"][0].update(derive={"from": "x"}), "derive"),
        (lambda d: d.update(mode="regrade"), "mode 'regrade'"),
    ],
)
def test_out_of_scope_reports_are_refused(tmp_path, monkeypatch, edit, fragment):
    request, report = _archive(tmp_path, monkeypatch)
    _edit(report, edit)
    assert fragment in _error(tmp_path, request, report, "tcross")


# --------------------------------------------------------------------------- #
# Reading the inputs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "content, fragment",
    [
        (b"{}", "no corners[]"),
        (b"[]", "JSON object"),
        (b"not json", "not valid JSON"),
        (
            json.dumps(
                {"corners": [{"corner_id": "c", "measurements": [], "diagnostics": []}]}
            ).encode(),
            "no measurements[] rollup",
        ),
        (
            json.dumps(
                {
                    "corners": [
                        {
                            "corner_id": "c",
                            "measurements": [
                                {"name": "tcross", "value": None, "status": "error"}
                            ],
                            "diagnostics": [],
                            "artifacts": {},
                        }
                    ],
                    "measurements": [{"name": "tcross"}],
                }
            ).encode(),
            "engine None",
        ),
    ],
)
def test_a_malformed_report_is_an_error(tmp_path, content, fragment):
    request = write_request(tmp_path, [TCROSS], options={"keep_artifacts": False})
    report = tmp_path / "report.json"
    report.write_bytes(content)
    assert fragment in _error(tmp_path, request, report, "tcross")


def test_a_missing_input_is_an_error(tmp_path):
    request = tmp_path / "missing-request.json"
    assert "file not found" in _error(tmp_path, request, tmp_path / "r.json", "tcross")


def test_a_gzipped_report_is_read_and_hashed_as_stored(tmp_path, monkeypatch):
    request, report = _archive(tmp_path, monkeypatch)
    raw = report.read_bytes()
    zipped = tmp_path / "report.json.gz"
    zipped.write_bytes(gzip.compress(raw))

    block = reassess_report(str(request), str(zipped), ["tcross"])["reassess"]

    assert block["source_report"]["content_hash"] == (
        "sha256:" + hashlib.sha256(zipped.read_bytes()).hexdigest()
    )
    plain = "sha256:" + hashlib.sha256(raw).hexdigest()
    assert block["source_report"]["content_hash"] != plain
    assert block["regraded"] == 1


# --------------------------------------------------------------------------- #
# The CLI
# --------------------------------------------------------------------------- #


def test_cli_json_payload_and_exit_zero(tmp_path, monkeypatch, capsys):
    request, report = _archive(tmp_path, monkeypatch)
    code, out, err = _cli(capsys, request, report, "--on-unreached-null", "tcross")
    assert (code, err) == (0, "")
    payload = json.loads(out)
    assert payload["schema_version"] == 4 and payload["status"] == "pass"
    assert payload["reassess"]["policy"] == {"on_unreached": {"tcross": "null"}}
    assert payload["reassess"]["regraded"] == 1


def test_cli_exits_four_when_the_miss_is_retained(tmp_path, monkeypatch, capsys):
    request, report = _archive(tmp_path, monkeypatch)
    _edit(report, lambda d: d["corners"][0]["artifacts"].update(log=None))
    code, out, _ = _cli(capsys, request, report, "--on-unreached-null", "tcross")
    payload = json.loads(out)
    assert code == 4 and payload["status"] == "error"
    assert payload["reassess"]["candidates"][0]["reason"] == "log_not_retained"


def test_cli_exits_three_when_a_sibling_fails(tmp_path, monkeypatch, capsys):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, {**OTHER, "limits": {"max": 1e-9}}])
    report = archive(tmp_path, request)
    code, out, _ = _cli(capsys, request, report, "--on-unreached-null", "tcross")
    assert code == 3 and json.loads(out)["status"] == "fail"


def test_cli_error_envelope_names_the_verb(tmp_path, monkeypatch, capsys):
    request, report = _archive(tmp_path, monkeypatch)
    code, out, err = _cli(capsys, request, report, "--on-unreached-null", "nope")
    assert (code, out) == (1, "")
    envelope = json.loads(err)
    assert envelope["error"]["command"] == "sim-reassess"
    assert "not a measurement of this request" in envelope["error"]["message"]


def test_cli_text_error_names_the_verb_and_escapes_the_request_path(tmp_path, capsys):
    request = tmp_path / "missing\nrequest.json"
    code = main(
        ["sim-reassess", str(request), "report.json", "--on-unreached-null", "tcross"]
    )
    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert (
        captured.err
        == f"klt sim-reassess: file not found: {tmp_path}/missing\\nrequest.json\n"
    )


def test_cli_text_output_names_source_policy_and_candidates(
    tmp_path, monkeypatch, capsys
):
    request, report = _archive(tmp_path, monkeypatch)
    code = main(
        [
            "sim-reassess",
            str(request),
            str(report),
            "--on-unreached-null",
            "tcross",
            "--on-unreached-null",
            "other",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "klt sim-reassess: pass (1 regraded, 0 retained of 1 candidate(s)" in out
    assert "source status: error" in out
    row = (
        "tcross: error -> not_reached (request on_unreached: None; 1 regraded, "
        "0 retained)"
    )
    assert row in out
    assert (
        "default/1.800V/27C: tcross error -> not_reached; corner error -> pass" in out
    )


def test_cli_report_out_writes_the_derived_report_only(tmp_path, monkeypatch, capsys):
    request, report = _archive(tmp_path, monkeypatch)
    before = report.read_bytes()
    target = tmp_path / "derived" / "report.json.gz"
    target.parent.mkdir()
    code = main(
        [
            "sim-reassess",
            "--format",
            "json",
            str(request),
            str(report),
            "--on-unreached-null",
            "tcross",
            "--report-out",
            str(target),
        ]
    )
    stdout = json.loads(capsys.readouterr().out)
    assert code == 0
    written = json.loads(gzip.decompress(target.read_bytes()))
    assert written == stdout and written["reassess"]["regraded"] == 1
    assert report.read_bytes() == before and "reassess" not in json.loads(before)


@pytest.mark.parametrize("which", ["report", "request"])
def test_cli_report_out_may_not_name_an_input(tmp_path, monkeypatch, capsys, which):
    request, report = _archive(tmp_path, monkeypatch)
    target = report if which == "report" else request
    before = target.read_bytes()
    code = main(
        [
            "sim-reassess",
            "--format",
            "json",
            str(request),
            str(report),
            "--on-unreached-null",
            "tcross",
            "--report-out",
            str(target),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["error"]["command"] == "sim-reassess"
    assert "--report-out names" in envelope["error"]["message"]
    assert target.read_bytes() == before


def test_cli_requires_a_selection(tmp_path, monkeypatch, capsys):
    request, report = _archive(tmp_path, monkeypatch)
    with pytest.raises(SystemExit) as excinfo:
        main(["sim-reassess", str(request), str(report)])
    assert excinfo.value.code == 2
    assert "--on-unreached-null" in capsys.readouterr().err


def test_cli_report_out_write_error_names_reassessment(tmp_path, monkeypatch, capsys):
    request, report = _archive(tmp_path, monkeypatch)
    code, out, err = _cli(
        capsys,
        request,
        report,
        "--on-unreached-null",
        "tcross",
        "--report-out",
        tmp_path / "missing" / "report",
    )
    assert (code, out) == (1, "")
    assert json.loads(err)["error"]["command"] == "sim-reassess"
