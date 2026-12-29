"""The run-level worker build of a split batch deck-list run (issue #11629).

A merged split `remote` has no run-level capture, so
`apply_deck_engine_build` reads each shard's own `environment.remote` and
reports a banner or digest for the run only when every shard reports the
same one. The single-job cases, and the capture and report helpers these
reuse, are in `test_sim_decks_engine_build`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_worker_engine_build import apply_deck_engine_build
from test_sim_decks import write_request
from test_sim_decks_batch_split import (
    _install,
    _MultiFleet,
    _request,
    _run,
    _staged_ids,
)
from test_sim_decks_engine_build import (
    _ABSENT,
    _ABSENT_BUILD,
    _UNSAID,
    _WORKER_BANNER,
    _capture,
    _engine_build,
)

# --------------------------------------------------------------------------- #
# `apply_deck_engine_build` directly
# --------------------------------------------------------------------------- #


def _block(digest=_ABSENT, banner=_WORKER_BANNER, capture="ok"):
    simulator = {"version_banner": banner, "version_probe": "ok"}
    if digest is not _ABSENT:
        simulator["binary_sha256"] = digest
    return {"worker_environment": {"capture": capture, "simulator": simulator}}


def _split(*blocks) -> dict:
    return {
        "provider": "aws-batch-fleet",
        "split": True,
        "shard_count": len(blocks),
        "shards": [{"index": n, "remote": block} for n, block in enumerate(blocks)],
    }


@pytest.mark.parametrize(
    "remote", [None, {}, "nonsense", [], {"shards": []}, {"shards": ["x", None]}]
)
def test_without_a_usable_capture_the_build_is_absent(remote):
    environment = {"remote": remote}
    apply_deck_engine_build(environment)
    assert environment == {"remote": remote, "engine_build": _ABSENT_BUILD}


def test_a_malformed_capture_counts_as_no_evidence():
    environment = {"remote": _block(capture="malformed")}
    apply_deck_engine_build(environment)
    assert environment["engine_build"] == _ABSENT_BUILD


def test_a_shard_that_ran_nothing_blocks_the_run_level_build():
    """A held-back or failed shard observed nothing, so the run cannot say
    every shard ran one build -- while the shard that did run keeps its own."""
    environment = {"remote": _split(_block("a" * 64), {"worker_environment": None})}
    apply_deck_engine_build(environment)
    assert environment["engine_build"] == {
        "version_banner": None,
        "binary_sha256": None,
        "probe": "disagreement",
        "reason": "the sharded members did not report the same banner",
        **_UNSAID,
    }
    shards = environment["remote"]["shards"]
    assert _shard_digest(shards[0]) == "a" * 64
    assert shards[1]["remote"]["worker_environment"] is None


# --------------------------------------------------------------------------- #
# A split run
# --------------------------------------------------------------------------- #


class _ShardCapturingFleet(_MultiFleet):
    """`_MultiFleet`, plus the worker capture of each shard -- chosen by the
    shard's first deck id -- written beside its collected report, as the
    job's own preflight leaves it. `None` writes no capture at all."""

    def __init__(self, captures: dict[str, dict | None]):
        super().__init__()
        self.captures = captures

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        capture = self.captures[_staged_ids(self.specs[job_id])[0]]
        if capture is not None:
            (Path(local_dir) / sb.BATCH_WORKER_ENVIRONMENT_FILENAME).write_text(
                json.dumps(capture), encoding="utf-8"
            )


def _run_split(tmp_path, monkeypatch, captures):
    """A four-deck list in two shards under the given per-first-deck captures."""
    fleet = _ShardCapturingFleet(captures)
    _install(monkeypatch, fleet)
    request = _request(tmp_path, count=4)
    report = _run(tmp_path, request, max_units_per_job=2)
    shards = report["environment"]["remote"]["shards"]
    assert report["environment"]["remote"]["shard_count"] == 2
    assert [s["state"] for s in shards] == ["collected", "collected"]
    return request, report, shards


def _shard_digest(shard) -> str | None:
    simulator = shard["remote"]["worker_environment"]["simulator"]
    return simulator.get("binary_sha256")


def test_split_run_agrees_on_one_digest_and_keeps_it_beside_each_shard(
    tmp_path, monkeypatch
):
    """Blocking collection and `--attach <shard map>` read the same run-level
    digest, reported only because both shards observed the same one."""
    request, report, shards = _run_split(
        tmp_path, monkeypatch, {"d0": _capture("a" * 64), "d2": _capture("A" * 64)}
    )
    assert _engine_build(report) == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": "a" * 64,
        "probe": "ok",
        "reason": None,
        **_UNSAID,
    }
    assert [_shard_digest(s) for s in shards] == ["a" * 64, "a" * 64]
    assert "client_engine_build" not in report["environment"]

    map_path = str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
    path = write_request(tmp_path, request)
    attached = sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        attach_job_id=map_path,
        max_units_per_job=2,
    )
    assert attached["status"] == "pass"
    assert _engine_build(attached) == _engine_build(report)
    assert [_shard_digest(s) for s in attached["environment"]["remote"]["shards"]] == [
        "a" * 64,
        "a" * 64,
    ]


def test_split_run_with_different_digests_under_one_banner_reports_disagreement(
    tmp_path, monkeypatch
):
    """The case a banner cannot see: two builds of one version ran the two
    shards. The run says so; each shard still names its own binary."""
    _, report, shards = _run_split(
        tmp_path, monkeypatch, {"d0": _capture("a" * 64), "d2": _capture("b" * 64)}
    )
    assert _engine_build(report) == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": None,
        "probe": "disagreement",
        "reason": "the sharded members reported different binary digests",
        **_UNSAID,
    }
    assert [_shard_digest(s) for s in shards] == ["a" * 64, "b" * 64]
    assert report["status"] == "pass"


def test_split_run_with_one_shard_missing_its_hash_has_no_run_level_digest(
    tmp_path, monkeypatch
):
    """One shard's runner image predates the capture: its banner agrees, so
    the banner is reported, but the run claims no digest it cannot back."""
    _, report, shards = _run_split(
        tmp_path, monkeypatch, {"d0": _capture("a" * 64), "d2": _capture()}
    )
    assert _engine_build(report) == {
        "version_banner": _WORKER_BANNER,
        "binary_sha256": None,
        "probe": "ok",
        "reason": None,
        **_UNSAID,
    }
    assert _shard_digest(shards[0]) == "a" * 64
    assert "binary_sha256" not in shards[1]["remote"]["worker_environment"]["simulator"]


def test_split_run_with_a_failed_shard_reports_no_run_level_digest(
    tmp_path, monkeypatch
):
    """A shard that never launched observed nothing, so the run-level build
    is withheld even though the shard that ran reports a digest."""
    fleet = _ShardCapturingFleet({"d0": _capture("a" * 64), "d2": _capture("a" * 64)})
    _install(monkeypatch, fleet)
    real_submit = fleet.submit

    def submit(config, job_id, spec, **kw):
        if _staged_ids(spec) == ["d0", "d1"]:
            raise sb.BatchError("boom", code="batch_submit_failed")
        real_submit(config, job_id, spec, **kw)

    monkeypatch.setattr(sb, "submit_job", submit)
    report = _run(tmp_path, _request(tmp_path, count=4), max_units_per_job=2)
    shards = report["environment"]["remote"]["shards"]
    assert [s["state"] for s in shards] == ["failed", "collected"]
    assert _engine_build(report) == {
        "version_banner": None,
        "binary_sha256": None,
        "probe": "disagreement",
        "reason": "the sharded members did not report the same banner",
        **_UNSAID,
    }
    assert shards[0]["remote"]["worker_environment"] is None
    assert _shard_digest(shards[1]) == "a" * 64
