"""``klt sim --portable-paths`` with ``analysis.passes``: each pass's rawfile,
``corners[].passes[].raw``, is a kept artifact too (issue #10968).

Split from ``test_sim_portable_report.py``, which covers the rest of a flagged
report.
"""

from __future__ import annotations

import json
import os

import pytest

from helpers.subprocess_fakes import fake_completed
from helpers.tool_probes import SKIP_NO_NGSPICE as real_ngspice
from klayout_tools.cli import main
from klayout_tools.sim_corner_point import CornerPoint
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_passes import _PASS_A, _PASS_B
from test_sim_passes import _request as _pass_request
from test_sim_portable_report import _REPORT, _lint, _sweep


@real_ngspice
@pytest.mark.usefixtures("real_build_identity_git")
def test_each_pass_rawfile_opens_from_the_advertised_base(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    request = _pass_request(tmp_path, [_PASS_A, _PASS_B])

    report = _sweep(capsys, request, "--portable-paths", "-o", "runs/measured")

    base = tmp_path / report["outdir"]["path"]
    raws = [passed["raw"] for passed in report["corners"][0]["passes"]]
    assert len(set(raws)) == 2
    assert all(not os.path.isabs(raw) and (base / raw).is_file() for raw in raws)
    assert _lint(capsys, request.parent / _REPORT) == []


@pytest.mark.parametrize("portable", [True, False], ids=["portable", "plain"])
def test_batch_pass_rawfiles_name_the_installed_copy(
    tmp_path, monkeypatch, capsys, portable
):
    """The worker's path never reaches the report, with or without the flag."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    remote_root = "/var/tmp/eda-x/outputs/artifacts"
    point = CornerPoint(None, {}, 27)  # what `_batch_request` expands to
    document = json.loads(_sim_report(corner_ids=("tt",), points=[point]))
    corner = document["corners"][0]
    corner["artifacts"] = {"log": f"{remote_root}/tt.log"}
    corner["passes"] = [
        None,  # A malformed entry does not stop collection of valid passes.
        {"name": "a", "raw": f"{remote_root}/tt.pass.raw"},
        {"name": "b", "raw": None},
    ]
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {
        "report.json": json.dumps(document),
        "artifacts/tt.log": "log",
        "artifacts/tt.pass.raw": "pass",
    }
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _write_request(
        tmp_path, _batch_request(tmp_path, options={"keep_artifacts": True})
    )
    flags = ["--portable-paths"] if portable else []

    main(["sim", str(request), "--format", "json", *flags])

    raws = [
        None if p is None else p["raw"]
        for p in json.loads(capsys.readouterr().out)["corners"][0]["passes"]
    ]
    installed = tmp_path / ".klt/sim/tt.pass.raw"
    assert raws == [None, "tt.pass.raw" if portable else str(installed), None]
    assert installed.read_text() == "pass"
