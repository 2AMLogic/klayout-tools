"""``netlist_sha256`` in the ``klt extract --backend batch`` report (issue #9603).

The report documents ``netlist_sha256: string | null``
(``docs/cli/extract.md`` report-field table). A runner report that omits the
digest must not leave the key absent in the client report, or a consumer that
indexes it (``cli/extract_text.py``) raises ``KeyError``.

The fake runner and its fixtures come from ``test_extract_batch`` (a top-level
module: ``tests/`` has no ``__init__.py``), which sits at its file-size ceiling
and so cannot take these cases itself.
"""

from __future__ import annotations

import hashlib
import json

from helpers.fake_s3_batch import FakeS3BatchRunner as _FakeRunner
from klayout_tools.cli import main
from test_extract_batch import NETLIST, _argv

# Fixtures pytest must find in *this* module's namespace: requested by name
# below.
from test_extract_batch import fake as fake
from test_extract_batch import repo as repo


def _drop_from_runner_report(fake: _FakeRunner, *keys: str) -> None:
    report = json.loads(fake.outputs["report.json"])
    for key in keys:
        del report[key]
    fake.outputs["report.json"] = json.dumps(report)


def test_runner_report_without_a_digest_still_reports_netlist_sha256_null(
    repo, fake, tmp_path, capsys
):
    # The documented shape is `netlist_sha256: string | null` (docs/cli/extract.md
    # report-field table): a runner report that omits the digest must not leave
    # the key absent in the client report, or `report["netlist_sha256"]` raises.
    _drop_from_runner_report(fake, "netlist_sha256")
    out = tmp_path / "o.spice"
    assert main(_argv(repo, out)) == 0
    assert out.read_text(encoding="utf-8") == NETLIST
    report = json.loads(capsys.readouterr().out)
    assert "netlist_sha256" in report
    assert report["netlist_sha256"] is None
    assert report["netlist_path"] == str(out)


def test_runner_supplied_netlist_digest_passes_through_unchanged(
    repo, fake, tmp_path, capsys
):
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["netlist_sha256"] == hashlib.sha256(NETLIST.encode()).hexdigest()


def test_no_netlist_run_without_a_digest_reports_path_and_digest_null(
    repo, fake, tmp_path, capsys
):
    _drop_from_runner_report(fake, "netlist_sha256")
    assert main(_argv(repo, tmp_path / "o.spice", "--no-netlist")) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["netlist_path"] is None
    assert "netlist_sha256" in report
    assert report["netlist_sha256"] is None
