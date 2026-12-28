"""``klt sim --submit-only --format text`` for a sharded submit (issue #9977).

The sharded receipt has no single ``job_id`` (it carries ``shards[]`` and
``manifest_path``), so the default text format crashed with ``KeyError`` after
the fleet jobs had already launched. The text receipt now names every shard
and the shard map, and prints the ``--attach`` command that collects them --
repeating the submit-time flags the shard map's ``request_sha256`` covers.

Every test drives ``klayout_tools.cli.main`` against the fake fleet from
``test_sim_batch._split_runner``; nothing here reaches ``aws`` or S3.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.cli.parser import create_parser
from klayout_tools.cli.sim_job_text import attach_command
from test_sim_batch import (
    _SET_MEASUREMENT,
    FAKE_BUCKET,
    _batch_request,
    _FakeRunner,
    _grade_shard_reports,
    _install_fake_batch_transport,
    _split_runner,
    _write_body,
    _write_request,
)
from test_sim_dry_run_batch_ceiling import _write_request as _write_grid_request

_SHARD_LINE = re.compile(
    rf"^  shard (\d+): (klt-sim-[0-9a-f]+)  "
    rf"(s3://{FAKE_BUCKET}/jobs/(klt-sim-[0-9a-f]+))$"
)
_UNITS = [
    "default/1.800V/0C",
    "default/1.800V/1C",
    "default/1.800V/2C",
    "default/1.800V/3C",
]


@pytest.fixture(autouse=True)
def _batch_env(monkeypatch):
    """No fleet config from this host: every batch knob comes from the request."""
    for name in (
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


def _fake_fleet(monkeypatch):
    """The fake fleet, grading each shard's report under its request ids."""
    runner, sizes = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    return runner, sizes


def _four_unit_request(tmp_path: Path) -> str:
    return _write_grid_request(
        tmp_path,
        timeout_s=300,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1, 2, 3]},
        measurements=[_SET_MEASUREMENT],
        batch={"max_job_seconds": 3600},
    )


def _receipt_lines(capsys) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _attach_argv(line: str) -> list[str]:
    """The printed command as ``main`` takes it (``klt`` dropped)."""
    assert line.startswith("attach with: "), line
    argv = shlex.split(line.removeprefix("attach with: "))
    assert argv[:2] == ["klt", "sim"]
    return argv[1:]


def test_sharded_submit_text_receipt_names_every_shard_and_the_map(
    tmp_path, monkeypatch, capsys
):
    runner, _ = _fake_fleet(monkeypatch)
    path = _four_unit_request(tmp_path)
    out = tmp_path / "out"

    assert main(["sim", path, "--submit-only", "--hosts", "3", "-o", str(out)]) == 0

    lines = _receipt_lines(capsys)
    assert lines[0] == "submitted: 4 units  shards: 3"
    shards = [_SHARD_LINE.match(line) for line in lines[1:4]]
    assert all(shards), lines
    assert [int(match.group(1)) for match in shards] == [0, 1, 2]
    for match in shards:
        assert match.group(2) == match.group(3).rsplit("/", 1)[1]
    launched = [argv[3] for argv in runner.argvs_matching("launch", "--apply")]
    assert sorted(match.group(2) for match in shards) == sorted(launched)
    document = json.loads((out / sb.BATCH_SHARDS_FILENAME).read_text())
    assert [entry["job_id"] for entry in document["shards"]] == [
        match.group(2) for match in shards
    ]
    manifest = f"{out / sb.BATCH_SHARDS_FILENAME}"
    assert lines[4:] == [
        f"manifest: {manifest}",
        f"attach with: klt sim {path} --attach {manifest} --hosts 3 -o {out}",
    ]


@pytest.mark.parametrize(
    ("flag", "field"),
    [
        ([], None),
        (["--max-units-per-job", "2"], "batch.max_units_per_job"),
        (["--capacity-retries", "2"], "batch.capacity_retries"),
        (["--max-workers", "2"], "options.max_workers"),
        (["--budget-s", "3600.0"], "options.wall_clock_budget_s"),
        (["--timeout-s", "240.0"], "options.timeout_s"),
    ],
)
def test_printed_attach_command_collects_every_unit_in_order(
    tmp_path, monkeypatch, capsys, flag, field
):
    """The command exactly as printed -- no flag added, none removed -- collects
    all four units in request order. Each flag that covers a request field is
    load-bearing: dropped, the same attach is refused before any shard is read
    (``--hosts`` is not compared on attach, so the bare case is the control)."""
    _fake_fleet(monkeypatch)
    path = _four_unit_request(tmp_path)
    out = tmp_path / "out"

    submit = ["sim", path, "--backend", "batch", "--submit-only", "--hosts", "3"]
    assert main([*submit, "-o", str(out), *flag]) == 0
    (attach_line,) = [
        line for line in _receipt_lines(capsys) if line.startswith("attach with: ")
    ]
    argv = _attach_argv(attach_line)
    assert argv[:4] == ["sim", path, "--attach", f"{out / sb.BATCH_SHARDS_FILENAME}"]
    assert argv[4:8] == ["--backend", "batch", "--hosts", "3"]
    assert argv[8:] == [*flag, "-o", str(out)]

    if field is not None:
        at = argv.index(flag[0])
        assert main(argv[:at] + argv[at + len(flag) :]) == 1
        assert f"differing request field(s): {field}" in capsys.readouterr().err

    assert main(argv) == 0

    report = json.loads((out / "report.json").read_text())
    assert [corner["corner_id"] for corner in report["corners"]] == _UNITS
    assert all(corner["status"] == "pass" for corner in report["corners"])


def test_unsharded_text_receipt_is_unchanged(tmp_path, monkeypatch, capsys):
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))

    assert main(["sim", str(path), "--submit-only"]) == 0

    submitted, job, poll_with = _receipt_lines(capsys)
    job_id = submitted.split()[1]
    assert job_id.startswith("klt-sim-")
    assert submitted == f"submitted: {job_id}  units: 1"
    assert re.fullmatch(
        rf"job: s3://{FAKE_BUCKET}/jobs/{job_id}  "
        r"launched_at: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
        job,
    )
    assert poll_with == f"poll with: klt sim <request> --job-status {job_id}"


def test_sharded_json_receipt_is_unchanged(tmp_path, monkeypatch, capsys):
    _fake_fleet(monkeypatch)
    path = _four_unit_request(tmp_path)

    assert main(["sim", path, "--submit-only", "--hosts", "3", "--format", "json"]) == 0

    receipt = json.loads(capsys.readouterr().out)
    assert receipt["sharded"] is True
    assert {"job_id", "job_uri", "request", "attach"}.isdisjoint(receipt)
    assert set(receipt) - {"diagnostics"} == {
        "schema_version",
        "status",
        "sharded",
        "shards",
        "manifest_path",
        "bucket",
        "region",
        "jobs_prefix",
        "launched_at",
        "request_sha256",
        "unit_count",
        "job_ceiling",
    }


def test_attach_command_repeats_the_submit_flags_attach_needs():
    """Every digest-covered override comes back in a stable order; the flags
    ``--attach`` refuses or has no use for never do."""
    args = create_parser().parse_args(
        [
            "sim",
            "req.json",
            "--submit-only",
            "--backend",
            "batch",
            "--hosts",
            "3",
            "--max-units-per-job",
            "2",
            "--max-concurrent-jobs",
            "1",
            "--wait-for-capacity",
            "600",
            "--capacity-retries",
            "2",
            "--max-workers",
            "4",
            "--budget-s",
            "3600",
            "--pdk-root",
            "/pdks",
            "--timeout-s",
            "30",
            "--require-pdk-match",
            "-o",
            "out dir",
            "--report-out",
            "r.json",
            "--portable-paths",
            "--format",
            "text",
        ]
    )

    command = attach_command(args, "out dir/batch-shards.json")

    assert command == (
        "klt sim req.json --attach 'out dir/batch-shards.json' --backend batch "
        "--hosts 3 --max-units-per-job 2 --capacity-retries 2 --max-workers 4 "
        "--budget-s 3600.0 --pdk-root /pdks --timeout-s 30.0 "
        "--require-pdk-match -o 'out dir'"
    )


def test_attach_command_omits_what_was_never_given():
    args = create_parser().parse_args(["sim", "req.json", "--submit-only"])

    assert attach_command(args, "/abs/batch-shards.json") == (
        "klt sim req.json --attach /abs/batch-shards.json"
    )
