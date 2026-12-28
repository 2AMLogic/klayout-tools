"""``netlist_sha256`` / ``spef_sha256`` / ``spef_content_hash`` in the
``klt extract --backend batch`` report (issue #9603).

The report documents ``netlist_sha256: string | null``,
``spef_sha256: string | null`` and ``spef_content_hash: string | null``
(``docs/cli/extract.md`` report-field table). A runner report that omits a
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
from test_extract_batch import (
    NETLIST,
    SPEF,
    _argv,
    _request_doc,
    _run_doc,
    _runner_outputs,
)

# Fixtures pytest must find in *this* module's namespace: requested by name
# below.
from test_extract_batch import fake as fake
from test_extract_batch import repo as repo


def _drop_from_runner_report(fake: _FakeRunner, *keys: str) -> None:
    report = json.loads(fake.outputs["report.json"])
    for key in keys:
        del report[key]
    fake.outputs["report.json"] = json.dumps(report)


def _set_in_runner_report(fake: _FakeRunner, **fields: object) -> None:
    report = json.loads(fake.outputs["report.json"])
    report.update(fields)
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
    # `{path, scope}` since schema 6 (issue #9595); `out` is outside `repo`.
    assert report["netlist_path"] == {"path": None, "scope": "external"}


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


# --------------------------------------------------------------------------- #
# spef_sha256 (the SPEF half of #9603)
# --------------------------------------------------------------------------- #


def test_runner_report_without_a_spef_digest_still_reports_spef_sha256_null(
    repo, fake, tmp_path, capsys
):
    # `--spef` run, runner omits the digest: the SPEF is still accepted on
    # existence alone (write_collected), so the key is `null` with `spef_path`
    # set. That is the documented tolerance; only the missing key is the defect.
    fake.outputs = _runner_outputs(spef=True)
    _drop_from_runner_report(fake, "spef_sha256")
    spef = tmp_path / "out" / "o.spef"
    assert _run_doc(_request_doc(repo, tmp_path)) == 0
    assert spef.read_text(encoding="utf-8") == SPEF
    report = json.loads(capsys.readouterr().out)
    # The `{path, scope}` envelope (issue #9586): the SPEF is outside the repo.
    assert report["spef_path"] == {"path": None, "scope": "external"}
    assert "spef_sha256" in report
    assert report["spef_sha256"] is None


def test_runner_supplied_spef_digest_passes_through_unchanged(
    repo, fake, tmp_path, capsys
):
    fake.outputs = _runner_outputs(spef=True)
    assert _run_doc(_request_doc(repo, tmp_path)) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["spef_sha256"] == hashlib.sha256(SPEF.encode()).hexdigest()


def test_run_without_spef_and_without_a_digest_reports_path_and_digest_null(
    repo, fake, tmp_path, capsys
):
    # "`spef_sha256` is null exactly when `spef_path` is": both null here, and
    # the key is present even though the runner omitted it.
    _drop_from_runner_report(fake, "spef_sha256")
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["spef_path"] is None
    assert "spef_sha256" in report
    assert report["spef_sha256"] is None


# --------------------------------------------------------------------------- #
# spef_content_hash (the `sha256:<hex>` form `klt sta` records; issue #9586)
# --------------------------------------------------------------------------- #


def test_runner_report_without_spef_content_hash_still_reports_it_null(
    repo, fake, tmp_path, capsys
):
    # `--spef` run against a runner that predates `spef_content_hash` (the
    # relaxed `runner_version_check` skew): the SPEF is accepted on existence
    # alone, so the key is `null` with `spef_path` set. Only the missing key is
    # the defect.
    fake.outputs = _runner_outputs(spef=True)
    # Precondition, so this cannot pass by the fixture growing the key.
    assert "spef_content_hash" not in json.loads(fake.outputs["report.json"])
    spef = tmp_path / "out" / "o.spef"
    assert _run_doc(_request_doc(repo, tmp_path)) == 0
    assert spef.read_text(encoding="utf-8") == SPEF
    report = json.loads(capsys.readouterr().out)
    assert report["spef_path"] == {"path": None, "scope": "external"}
    assert "spef_content_hash" in report
    assert report["spef_content_hash"] is None


def test_runner_supplied_spef_content_hash_passes_through_unchanged(
    repo, fake, tmp_path, capsys
):
    fake.outputs = _runner_outputs(spef=True)
    supplied = "sha256:" + hashlib.sha256(SPEF.encode()).hexdigest()
    _set_in_runner_report(fake, spef_content_hash=supplied)
    assert _run_doc(_request_doc(repo, tmp_path)) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["spef_content_hash"] == supplied


def test_run_without_spef_reports_spef_path_and_spef_content_hash_null(
    repo, fake, tmp_path, capsys
):
    # "`null` exactly when `spef_path` is": both null here, and the key is
    # present even though the runner omitted it.
    assert "spef_content_hash" not in json.loads(fake.outputs["report.json"])
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["spef_path"] is None
    assert "spef_content_hash" in report
    assert report["spef_content_hash"] is None
