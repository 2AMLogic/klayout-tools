"""Issue #12139: a completed sharded run retires its shard map, so a later
``--attach <map>`` of the path the caller still holds has to say where the
results went and how to report them. Driven through the CLI against the
intercepted batch transport."""

from __future__ import annotations

import json
import shlex

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import _launches
from test_sim_batch_corner_jobs import _UNITS, _Fleet, _request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_DIR = "artifacts"
_MAP = f"{_DIR}/{sb.BATCH_SHARDS_FILENAME}"
_RECORD = f"{_DIR}/batch-complete.json"
_SUBMIT = ("--submit-only", "-o", _DIR)
_RESUME = ("--resume", "-o", _DIR)
_ATTACH = ("--attach", _MAP, "--report-out", "r.json")
#: A completed run's exit code here: the request declares no measurement.
_NOT_CHECKED = 4


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """A three-shard, six-corner request in the working directory."""
    fake = _Fleet(monkeypatch)
    _request(tmp_path)
    monkeypatch.chdir(tmp_path)
    return fake


def _klt(capsys, *argv):
    """``(exit code, stdout document, stderr error)`` of one JSON invocation."""
    capsys.readouterr()
    code = main(
        ["sim", "request.json", "--backend", "batch", *argv, "--format", "json"]
    )
    out, err = capsys.readouterr()
    lines = err.splitlines()
    error = json.loads("\n".join(lines[lines.index("{") :])) if "{" in lines else {}
    return code, json.loads(out) if out else None, error.get("error")


def _rows(report):
    return [(c["corner_id"], c["status"], c.get("job_id")) for c in report["corners"]]


def _suggested(error):
    """The argv of the one command the diagnostic offers, minus ``klt``."""
    argv = shlex.split(error["message"].split("`")[-2])
    assert argv[:2] == ["klt", "sim"]
    return argv[1:]


def _complete(capsys):
    """Submit, then finish the sweep with ``--resume``, retiring the map."""
    code, receipt, _ = _klt(capsys, *_SUBMIT)
    assert code == 0
    code, report, _ = _klt(capsys, *_RESUME)
    assert code == _NOT_CHECKED and len(report["corners"]) == 6
    return receipt["manifest_path"], report


@pytest.mark.parametrize("extra", [(), ("--timeout-s", "90")], ids=["plain", "limit"])
@pytest.mark.parametrize("refused", [False, True], ids=["receipt", "capacity"])
def test_attach_after_resume_offers_a_command_that_recovers_the_report(
    tmp_path, fleet, capsys, refused, extra
):
    if refused:
        fleet.no_capacity = lambda ids: _UNITS[2] in ids
    code, receipt, error = _klt(capsys, *_SUBMIT, *extra)
    if refused:
        assert code == 1 and error["code"] == "batch_no_capacity"
        manifest = _MAP  # the retained map, as the failed submit left it
    else:
        assert code == 0
        manifest = receipt["manifest_path"]
    assert (tmp_path / manifest).is_file()
    fleet.no_capacity = None
    code, resumed, _ = _klt(capsys, *_RESUME, *extra)
    assert code == _NOT_CHECKED and not (tmp_path / manifest).exists()
    fleet.offline = True

    code, out, error = _klt(
        capsys, "--attach", manifest, "--report-out", "r.json", *extra
    )

    assert code == 1 and out is None
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert str(tmp_path / _RECORD) in error["message"] or _RECORD in error["message"]
    assert not (tmp_path / "r.json").exists()
    assert main(_suggested(error)) == _NOT_CHECKED
    recovered = json.loads((tmp_path / "r.json").read_text())
    assert _rows(recovered) == _rows(resumed)
    assert [row[:2] for row in _rows(recovered)] == [(u, "pass") for u in _UNITS]
    assert all(job_id for *_, job_id in _rows(recovered))


def test_live_map_attach_still_collects(tmp_path, fleet, capsys):
    assert _klt(capsys, *_SUBMIT)[0] == 0

    code, report, _ = _klt(capsys, *_ATTACH)

    assert code == _NOT_CHECKED and [row[0] for row in _rows(report)] == _UNITS
    assert _rows(json.loads((tmp_path / "r.json").read_text())) == _rows(report)


@pytest.mark.parametrize(
    ("damage", "cause"),
    [("missing", "No such file"), ("malformed", "is unreadable")],
)
def test_a_map_without_a_record_to_offer_keeps_its_map_error(
    tmp_path, fleet, capsys, damage, cause
):
    _complete(capsys)
    if damage == "missing":
        (tmp_path / _RECORD).unlink()
    else:
        (tmp_path / _MAP).write_text("{not json")

    code, out, error = _klt(capsys, *_ATTACH)

    assert code == 1 and out is None
    assert cause in error["message"]
    assert "batch-complete" not in error["message"]
    assert "--resume" not in error["message"]
    assert not (tmp_path / "r.json").exists()


@pytest.mark.parametrize("changed", ["request", "circuit"])
def test_the_offered_command_refuses_a_changed_request_or_circuit(
    tmp_path, fleet, capsys, changed
):
    _complete(capsys)
    if changed == "request":
        path = tmp_path / "request.json"
        request = json.loads(path.read_text())
        request["corners"]["temperature_c"] = list(range(10, 16))
        path.write_text(json.dumps(request))
    else:
        with (tmp_path / "body.spice").open("a") as handle:
            handle.write("R2 out 0 1k\n")
    launches = len(_launches(fleet.runner))

    code, out, error = _klt(capsys, *_ATTACH)

    assert code == 1 and out is None
    assert not (tmp_path / "r.json").exists()
    assert main(_suggested(error)) == 1
    assert "completion record" in capsys.readouterr().err
    assert len(_launches(fleet.runner)) == launches
    saved = tmp_path / "r.json"
    assert not saved.exists() or "corners" not in json.loads(saved.read_text())
