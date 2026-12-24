"""The values a ``--batch-set`` refusal and its notices name stay on their
lines in ``klt sim`` text (issue #10770).

Beside each member's file name, a set's text carries strings from outside
``klt``: the values a member's error names from its request (a measurement's
name, a model-library ref, ``models.pdk``), the two report paths
``--report-out`` is refused with, and the job ids the fleet answered with
that the retry notices list. Printed raw, an escape code in one drove the
terminal and a line break in one added a row a reader takes for the set's
own. Each is now shown with its control characters as escapes, on the one
line it belongs to; the JSON envelope keeps every message as composed. The
tests drive the CLI entry point -- the stall notice's own formatter, once --
and compare whole output, so a forged row cannot hide behind a substring
match. Nothing submits: a dry run and a scripted ``run`` are all the cases
need.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim_set_member
from test_sim_batch import _batch_request, _write_body
from test_sim_request_error_text import _CASES, _HOSTILE
from test_sim_set_text_escapes import (
    _PAYLOAD,
    _SHOWN,
    _klt_sim,
    _lines,
    _members,
    _refused_once,
    _script,
)

#: The preflight refusal's message, behind the ``klt sim: `` text prefix.
_REFUSAL = "--batch-set refused before submitting anything: "
_REFUSED = f"klt sim: {_REFUSAL}"

#: The errors a member's request raises, each naming a value of that request.
_MEMBER_ERRORS = [
    "batch PDK",
    "corner section library",
    "expanded model library",
    "measurement name",
    "model library",
]


def _failing_member(tmp_path: Path, monkeypatch, case: str, value: str) -> str:
    """The request file of ``case`` (see ``test_sim_request_error_text``) with
    ``value`` where its error names one: the member the preflight refuses."""
    spec = _CASES[case]
    if spec.expand_pdk_root:
        monkeypatch.setenv("PDK_ROOT", str(tmp_path))
    (member, *_) = spec.argv(tmp_path, value)
    return member


@pytest.mark.parametrize("hostile", sorted(_HOSTILE))
@pytest.mark.parametrize("case", _MEMBER_ERRORS)
def test_the_preflight_refusal_fits_what_a_members_request_names(
    tmp_path, capsys, monkeypatch, case, hostile
):
    """A member's error names a value of its request -- a measurement's name,
    a model-library ref, ``models.pdk`` -- and the refusal fits it on the
    member's line, as a single request's error line does."""
    value, shown = _HOSTILE[hostile]
    member = _failing_member(tmp_path, monkeypatch, case, value)

    code, out, err = _klt_sim(capsys, "--batch-set", member, "--dry-run")

    message = _CASES[case].message.format(dir=tmp_path, value=shown)
    assert (code, out) == (1, "")
    assert err == _lines(
        f"{_REFUSED}1 of 1 request(s) failed validation:", f"  {member}: {message}"
    )


@pytest.mark.parametrize("case", _MEMBER_ERRORS)
def test_json_keeps_a_members_request_values_as_composed(
    tmp_path, capsys, monkeypatch, case
):
    """The JSON is the contract: the refusal's message holds the member's
    value as its request gave it."""
    value, _ = _HOSTILE["line break"]
    member = _failing_member(tmp_path, monkeypatch, case, value)

    code, _, err = _klt_sim(
        capsys, "--batch-set", member, "--dry-run", "--format", "json"
    )

    message = _CASES[case].message.format(dir=tmp_path, value=value)
    refusal = f"{_REFUSAL}1 of 1 request(s) failed validation:\n  {member}: {message}"
    envelope = {
        "schema_version": 1,
        "error": {
            "command": "sim",
            "message": refusal,
            "code": "batch_set_preflight_failed",
        },
    }
    assert code == 1
    assert err == json.dumps(envelope, indent=2) + "\n"


def test_another_members_overlapping_string_leaves_the_value_fitted(tmp_path, capsys):
    """A ``description`` in the second member begins before the first one's
    engine and ends inside it: the engine stays fitted on its row."""
    _write_body(tmp_path)
    value, shown = "x\x1b\nstatus: pass", "x\\x1b\\nstatus: pass"
    refused, passing = tmp_path / "a.json", tmp_path / "b.json"
    refused.write_text(json.dumps({**_batch_request(tmp_path), "engine": value}))
    passing.write_text(
        json.dumps(
            {**_batch_request(tmp_path), "description": "unsupported engine 'x\x1b"}
        )
    )

    code, _, err = _klt_sim(
        capsys, "--batch-set", str(refused), str(passing), "--dry-run"
    )

    message = _CASES["engine"].message.format(value=shown)
    assert (code, err) == (
        1,
        _lines(
            f"{_REFUSED}1 of 2 request(s) failed validation:",
            f"  {refused}: {message}",
        ),
    )


def test_a_whitespace_only_string_of_a_request_leaves_the_refusal_rows(
    tmp_path, capsys
):
    """Whitespace alone is not fitted, so it cannot reach the line breaks
    ``klt`` wrote between the header and its rows: the refusal keeps them."""
    _write_body(tmp_path)
    absent = str(tmp_path / "absent.json")
    passing = tmp_path / "req0.json"
    passing.write_text(
        json.dumps({**_batch_request(tmp_path), "options": {"label": "\n  "}})
    )

    code, _, err = _klt_sim(capsys, "--batch-set", absent, str(passing), "--dry-run")

    assert (code, err) == (
        1,
        f"{_REFUSED}1 of 2 request(s) failed validation:\n"
        f"  {absent}: file not found: {absent}\n",
    )


def _aggregate(tmp_path: Path, name: str) -> tuple[str, str, str]:
    """A member request, an ``--outdir`` under ``name`` and the
    ``--report-out`` naming that member's report through it."""
    (member,) = _members(tmp_path, "req0.json")
    outdir = tmp_path / name
    return member, str(outdir), f"{outdir}/req0/./report.json"


def test_the_aggregate_destination_refusal_fits_both_paths(tmp_path, capsys):
    """``--report-out`` naming a member's report is refused before anything
    runs, naming both paths. Each holds the outdir as it was given: the
    escape code and the line break in it are shown as escapes, and the
    refusal stays one line."""
    member, outdir, aggregate = _aggregate(tmp_path, _PAYLOAD)

    code, out, err = _klt_sim(
        capsys, "--batch-set", member, "--dry-run", "--portable-paths",
        "--outdir", outdir, "--report-out", aggregate,
    )  # fmt: skip

    shown = f"{tmp_path}/{_SHOWN}"
    assert (code, out) == (1, "")
    assert err == (
        f"klt sim: --report-out '{shown}/req0/./report.json' would overwrite "
        f"member report '{shown}/req0/report.json'\n"
    )


def test_the_aggregate_destination_refusal_for_ordinary_paths_is_unchanged(
    tmp_path, capsys
):
    member, outdir, aggregate = _aggregate(tmp_path, "café")

    code, _, err = _klt_sim(
        capsys, "--batch-set", member, "--dry-run", "--portable-paths",
        "--outdir", outdir, "--report-out", aggregate,
    )  # fmt: skip

    assert (code, err) == (
        1,
        f"klt sim: --report-out '{aggregate}' would overwrite member report "
        f"'{outdir}/req0/report.json'\n",
    )


def test_json_keeps_the_aggregate_destination_refusal_as_composed(tmp_path, capsys):
    member, outdir, aggregate = _aggregate(tmp_path, _PAYLOAD)

    code, _, err = _klt_sim(
        capsys, "--batch-set", member, "--dry-run", "--portable-paths",
        "--outdir", outdir, "--report-out", aggregate, "--format", "json",
    )  # fmt: skip

    envelope = {
        "schema_version": 1,
        "error": {
            "command": "sim",
            "message": f"--report-out '{aggregate}' would overwrite member report "
            f"'{outdir}/req0/report.json'",
        },
    }
    assert code == 1
    assert err == json.dumps(envelope, indent=2) + "\n"


def test_the_set_report_write_error_fits_the_report_path(tmp_path, capsys):
    """A ``--report-out`` the set's report cannot be written to: the path is
    the caller's, and is shown as a single run's is."""
    (plain,) = _members(tmp_path, "req0.json")
    report_out = tmp_path / "missing" / f"{_PAYLOAD}.json"

    code, out, err = _klt_sim(
        capsys, "--batch-set", plain, "--dry-run", "--report-out", str(report_out)
    )

    assert (code, out) == (1, "")
    assert err == (
        f"klt sim: could not write report to '{tmp_path}/missing/{_SHOWN}.json': "
        "[Errno 2] No such file or directory\n"
    )


def test_the_capacity_retry_notice_fits_the_cancelled_job_ids(
    tmp_path, monkeypatch, capsys
):
    """The jobs a retry cancelled first are named as the fleet answered with
    them: an id holding an escape code and a line break is fitted on the
    notice, which stays one line."""
    (named,) = _members(tmp_path, "req0.json")
    monkeypatch.setattr(
        sim_set_member, "_withdrawal_probe", lambda *_: lambda _: "pending"
    )
    _script(
        monkeypatch,
        run=_refused_once(f"job-{_PAYLOAD}"),
        cancel=lambda path, job_id: None,
    )

    code, _, err = _klt_sim(
        capsys, "--batch-set", named, "--capacity-retries", "1",
        "--outdir", str(tmp_path / "out"),
    )  # fmt: skip

    assert code == 0
    assert err == _lines(
        f"klt sim: {named}: launch refused (batch_no_capacity); "
        f"cancelled job-{_SHOWN} and re-submitting the member (retry 1 of 1) in 5s"
    )


def test_the_stall_notice_fits_the_job_ids(capsys):
    """A job still ``pending`` past its wait budget is named twice on its
    retry notice, as is each one cancelled with it."""
    sim_set_member._announce_capacity_retry(
        "req0.json", [f"job-{_PAYLOAD}", "job-2"], None, 30.0, 1, 1, 5.0
    )

    ids = f"job-{_SHOWN}, job-2"
    assert capsys.readouterr().err == (
        f"klt sim: req0.json: batch job {ids} did not launch within 30s "
        f"(still pending); cancelled {ids} and re-submitting the member "
        "(retry 1 of 1) in 5s\n"
    )
