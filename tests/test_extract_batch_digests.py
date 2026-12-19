"""``netlist_normalized_sha256`` in the ``klt extract --backend batch`` report
(issue #9606): documented ``string | null`` in ``docs/json-contract.md``, so the
key is always present -- the runner's digest when it emits one, ``null`` when
it does not (a relaxed ``runner_version_check`` skew, or a ``--no-netlist``
run). Split from ``test_extract_batch.py``, whose ``repo`` / ``fake`` /
``no_local_extract`` fixtures this shares, so that file stays under the
500-line ratchet.
"""

from __future__ import annotations

import hashlib
import json

from helpers.fake_s3_batch import FakeS3BatchRunner as _FakeRunner
from klayout_tools.cli import main
from test_extract_batch import _argv
from test_extract_batch import fake as fake
from test_extract_batch import no_local_extract as no_local_extract
from test_extract_batch import repo as repo


def _set_runner_report_key(fake: _FakeRunner, key: str, value: object) -> None:
    """Rewrite one key of the stub runner's ``report.json``; ``value`` of
    :data:`_DROP` removes the key (a runner that never emitted it)."""
    report = json.loads(fake.outputs["report.json"])
    if value is _DROP:
        report.pop(key, None)
    else:
        report[key] = value
    fake.outputs["report.json"] = json.dumps(report)


_DROP = object()


def test_missing_normalized_digest_is_reported_as_null(
    repo, fake, no_local_extract, tmp_path, capsys
):
    """Issue #9606: ``netlist_normalized_sha256`` is documented ``string | null``
    -- a runner report without it must still carry the key, as ``null``."""
    _set_runner_report_key(fake, "netlist_normalized_sha256", _DROP)
    assert "netlist_normalized_sha256" not in json.loads(fake.outputs["report.json"])
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    report = json.loads(capsys.readouterr().out)
    assert "netlist_normalized_sha256" in report
    assert report["netlist_normalized_sha256"] is None


def test_runner_normalized_digest_is_passed_through(
    repo, fake, no_local_extract, tmp_path, capsys
):
    digest = hashlib.sha256(b"normalized").hexdigest()
    _set_runner_report_key(fake, "netlist_normalized_sha256", digest)
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    assert json.loads(capsys.readouterr().out)["netlist_normalized_sha256"] == digest


def test_no_netlist_run_reports_null_normalized_digest(
    repo, fake, no_local_extract, tmp_path, capsys
):
    _set_runner_report_key(fake, "netlist_sha256", None)
    _set_runner_report_key(fake, "netlist_normalized_sha256", _DROP)
    assert main(_argv(repo, tmp_path / "o.spice", "--no-netlist")) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["netlist_sha256"] is None
    assert report["netlist_normalized_sha256"] is None
