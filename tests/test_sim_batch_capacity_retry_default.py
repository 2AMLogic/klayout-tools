"""``--capacity-retries`` on by default for a sharded request, end to end
through ``--batch-set`` (issue #9725).

Split from ``test_sim_batch_capacity_retry.py`` to keep it under the
file-size ceiling; the fake fleet and fixtures are imported from there and
from ``test_sim_batch``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set
from test_sim_batch import (
    _batch_request,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_capacity_retry import _NO_CAPACITY, _LaunchAwareRunner

_REFUSED = 2


def _one_unit_per_shard_set(tmp_path, monkeypatch, *, retries):
    """Run a one-member set shaped like the issue's: three units split into
    three one-unit shards, the first two launches refused for capacity, and
    no ``--capacity-retries`` on the set."""
    runner = _LaunchAwareRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=("tt_1.800_0",))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    sleeps: list[float] = []
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: sleeps.append)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["corners"] = {"temperature_c": [25, 27, 39]}
    if retries is not None:
        request["batch"]["capacity_retries"] = retries
    for _ in range(_REFUSED):
        runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    out = tmp_path / "out"
    paths = [str(_write_request(tmp_path, request))]
    envelope = sim_set.run_sim_set(paths, outdir=str(out), max_units_per_job=1)
    (entry,) = envelope["requests"]
    report = json.loads(Path(entry["report"]).read_text())
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    return runner, sleeps, entry, report, manifest


@pytest.mark.parametrize(
    ("retries", "lost", "sleeps"),
    [(None, 0, [5.0]), (0, _REFUSED, [])],
    ids=["default", "opt-out"],
)
def test_a_sharded_member_recovers_refused_shards_unless_it_opts_out(
    tmp_path, monkeypatch, retries, lost, sleeps
):
    runner, seen_sleeps, entry, report, manifest = _one_unit_per_shard_set(
        tmp_path, monkeypatch, retries=retries
    )

    lost_count = sum(
        bool(c["diagnostics"]) and c["diagnostics"][0]["code"] == "lost_shard"
        for c in report["corners"]
    )
    assert lost_count == lost
    assert report["errored"] == lost
    assert report["passed"] == 3 - lost
    assert sum(shard["last_state"] == "done" for shard in entry["shards"]) == 3 - lost
    assert seen_sleeps == sleeps
    assert len(runner.argvs_matching("launch")) == 5 - lost
    # The set's own re-submit stays off: the member ran once either way.
    assert [member["attempts"] for member in manifest["requests"]] == [1]
