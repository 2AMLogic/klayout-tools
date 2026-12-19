"""Issue #9040: a corner ``--submit-only`` payload carries the pre-launch
``warn`` request-feature diagnostic as a top-level ``diagnostics[]`` -- the
entry a corner dry-run report and a deck-list ``--submit-only`` payload
already carry (#2901, #9032) -- whether it is one job or sharded.

Lives beside ``tests/test_sim_batch_async.py`` rather than inside it: that
module sits at its file-size ratchet ceiling. Every test injects the fake
command runner from ``test_sim_batch.py``; nothing here reaches ``aws`` or S3.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools.sim import SimError
from test_sim_batch import (
    _batch_request,
    _corner_points,
    _FakeRunner,
    _image,
    _install_fake_batch_transport,
    _pin_client_version,
    _publish_manifest,
    _split_runner,
    _write_body,
    _write_request,
)

#: A test-local registry row, so the tests depend on no released feature and
#: its request rules: it is keyed on the netlist's name, which no released or
#: planned row detects on. The release that first ships it, the image that
#: predates it, and a client that has it (same minor, so the version gate
#: stays out of the way).
PROBE = "submit_only_probe"
PROBE_NETLIST = "probe.spice"
PROBE_RELEASE = (0, 9, 1)
IMAGE = "0.9.0"
CLIENT = "0.9.2"

#: The keys of a one-job and of a sharded payload when there is nothing to
#: report: the shape every existing caller read before #9040.
ONE_JOB_KEYS = {
    "schema_version",
    "status",
    "job_id",
    "bucket",
    "region",
    "jobs_prefix",
    "job_uri",
    "launched_at",
    "request_sha256",
    "unit_count",
    "job_ceiling",
}
SHARDED_KEYS = ONE_JOB_KEYS - {"job_id", "job_uri"} | {
    "sharded",
    "shards",
    "manifest_path",
}

#: (published runner version, does the request use the probe, check mode):
#: every way a submit has nothing to report.
_QUIET = [
    pytest.param(IMAGE, False, "warn", id="warn-request-uses-no-feature"),
    pytest.param(IMAGE, False, None, id="enforce-request-uses-no-feature"),
    pytest.param(CLIENT, True, "warn", id="warn-image-ships-it"),
    pytest.param(None, True, "warn", id="warn-image-unknown"),
]


def _uses_probe(request: dict) -> bool:
    return str(request.get("netlist", "")).endswith(PROBE_NETLIST)


def _publish(monkeypatch, tmp_path, runner_version):
    """The probe row under one published runner image, and a client that has
    the probe; ``runner_version`` ``None`` is an image of unknown version."""
    monkeypatch.setitem(
        sb._RUNNER_REQUEST_FEATURES, PROBE, (PROBE_RELEASE, _uses_probe)
    )
    _publish_manifest(tmp_path, monkeypatch, [_image(klt_version=runner_version)])
    _pin_client_version(monkeypatch, CLIENT)


def _predating(monkeypatch, tmp_path):
    """An image that predates the probe: the pre-launch ``warn`` finding."""
    _publish(monkeypatch, tmp_path, IMAGE)


def _request(tmp_path, *, uses_probe: bool, check: str | None = "warn") -> dict:
    """A batch request naming a netlist that uses the probe or one that does
    not; ``check`` ``None`` leaves the default ``runner_version_check``."""
    request = _batch_request(
        tmp_path,
        netlist=PROBE_NETLIST if uses_probe else "body.spice",
        corners={"temperature_c": [-40, 0, 27, 125]},
    )
    if check is not None:
        request["batch"]["runner_version_check"] = check
    return request


def _submit_one_job(tmp_path, monkeypatch, request) -> tuple[dict, _FakeRunner]:
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    for name in ("body.spice", PROBE_NETLIST):
        _write_body(tmp_path, name)
    path = _write_request(tmp_path, request)
    return sim.run_sim(str(path), submit_only=True), runner


def _submit_shards(tmp_path, monkeypatch, request) -> tuple[dict, _FakeRunner]:
    """``--hosts 3``: the ``hosts > 1`` payload from ``_submit_sharded``."""
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    payload = sba.submit_only(
        request=request,
        corner_points=_corner_points(10),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=120.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        shard_fingerprint="fp-async",
        hosts=3,
    )
    return payload, runner


def _assert_prelaunch_entry(diagnostic: dict) -> None:
    """The entry a corner dry-run reports, field for field."""
    assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
    assert diagnostic["severity"] == "warning"
    assert diagnostic["source"] == "manifest"
    assert diagnostic["features"] == [PROBE]
    assert diagnostic["runner_klt_version"] == IMAGE
    assert diagnostic["client_klt_version"] == CLIENT
    assert PROBE in diagnostic["message"]


def test_submit_only_payload_carries_the_prelaunch_diagnostic(tmp_path, monkeypatch):
    _predating(monkeypatch, tmp_path)

    payload, runner = _submit_one_job(
        tmp_path, monkeypatch, _request(tmp_path, uses_probe=True)
    )

    assert payload["status"] == "submitted"
    assert payload["job_id"].startswith("klt-sim-")
    _assert_prelaunch_entry(payload["diagnostics"][0])
    # Still a submit and nothing else: one launch, no poll, no collect.
    assert len(runner.argvs_matching("launch")) == 1
    assert runner.argvs_matching("status.json") == []
    assert runner.argvs_matching("outputs/") == []


def test_submit_only_entry_is_the_corner_dry_run_entry(tmp_path, monkeypatch):
    """The same request dried out reports the same entry, field for field."""
    _predating(monkeypatch, tmp_path)
    request = _request(tmp_path, uses_probe=True)
    _write_body(tmp_path, PROBE_NETLIST)
    path = _write_request(tmp_path, request)
    dry_run = sim.run_sim(str(path), dry_run=True)

    payload, _ = _submit_one_job(tmp_path, monkeypatch, request)

    assert payload["diagnostics"] == dry_run["diagnostics"]


@pytest.mark.parametrize(("runner_version", "uses_probe", "check"), _QUIET)
def test_submit_only_payload_is_unchanged_without_a_finding(
    tmp_path, monkeypatch, runner_version, uses_probe, check
):
    _publish(monkeypatch, tmp_path, runner_version)

    payload, runner = _submit_one_job(
        tmp_path, monkeypatch, _request(tmp_path, uses_probe=uses_probe, check=check)
    )

    assert payload["status"] == "submitted"
    assert set(payload) == ONE_JOB_KEYS
    assert len(runner.argvs_matching("launch")) == 1


def test_submit_only_still_refuses_under_enforce(tmp_path, monkeypatch):
    """``enforce`` is unchanged: a published image that predates the feature
    refuses the submit before any S3 write."""
    _predating(monkeypatch, tmp_path)

    with pytest.raises(SimError) as raised:
        _submit_one_job(
            tmp_path, monkeypatch, _request(tmp_path, uses_probe=True, check=None)
        )

    assert raised.value.code == sb.BATCH_RUNNER_FEATURE_CODE
    assert PROBE in str(raised.value)


def test_sharded_submit_only_payload_carries_the_prelaunch_diagnostic(
    tmp_path, monkeypatch
):
    """The ``hosts > 1`` payload reports the same entry: one resolve covers
    every shard, so the finding is stated once, on the payload."""
    _predating(monkeypatch, tmp_path)

    payload, runner = _submit_shards(
        tmp_path, monkeypatch, _request(tmp_path, uses_probe=True)
    )

    assert payload["sharded"] is True
    assert len(payload["shards"]) == 3
    _assert_prelaunch_entry(payload["diagnostics"][0])
    assert len(runner.argvs_matching("launch", "--apply")) == 3


@pytest.mark.parametrize(("runner_version", "uses_probe", "check"), _QUIET)
def test_sharded_submit_only_payload_is_unchanged_without_a_finding(
    tmp_path, monkeypatch, runner_version, uses_probe, check
):
    _publish(monkeypatch, tmp_path, runner_version)

    payload, runner = _submit_shards(
        tmp_path, monkeypatch, _request(tmp_path, uses_probe=uses_probe, check=check)
    )

    assert payload["sharded"] is True
    assert len(payload["shards"]) == 3
    assert set(payload) == SHARDED_KEYS
    assert len(runner.argvs_matching("launch", "--apply")) == 3
