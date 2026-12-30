"""Issue #11251: a shard-map attach that recovers an interrupted submit.

Only a shard that still needs its launch is held to the published runner
version, feature, engine and PDK checks, and it is probed again after the
pointer read those checks make. A gated run with staged model inputs is not
launched either (issue #11965).

Offline only -- the fake S3 transport and the published-runner fixtures of
``test_sim_batch``; no fleet is reached.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_pdk
from klayout_tools import sim_batch as sb
from test_sim_batch import _image, _launches, _unlaunch
from test_sim_batch_async import _launch_dies_on
from test_sim_batch_attach_runner_gate import RUNNER, SKEWED, _publish
from test_sim_batch_resume_attach_map import HOSTS, UNITS, _fleet

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _interrupted_submit(tmp_path, monkeypatch, *, gate=None, **request):
    world = _fleet(tmp_path, monkeypatch, **request)
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    _launch_dies_on(monkeypatch, nth=HOSTS)
    with pytest.raises(sim.SimError, match="killed during launch"):
        world.run(submit_only=True, **(gate or {}))
    shards = world.read_map()["shards"]
    assert [s["state"] for s in shards] == ["launched"] * (HOSTS - 1) + ["submitted"]
    return world, shards[-1]["job_id"]


def _never_launched(world, job_id):
    """No ``status.json`` for the probe, nor for the one after the runner
    check."""
    for _ in range(2):
        world.runner.queue(
            f"{job_id}/status.json", fake_completed(returncode=1, stderr="NoSuchKey")
        )


@pytest.mark.parametrize(
    ("image", "code", "reason"),
    [
        (_image(klt_version=SKEWED), sb.BATCH_RUNNER_MISMATCH_CODE, "major.minor"),
        (
            _image(klt_version=RUNNER, ngspice_version="47"),
            sim.ENGINE_VERSION_UNMET_CODE,
            "ngspice 47",
        ),
        (_image(klt_version=RUNNER, pdk_variants=["sky130B"]), None, "sky130A"),
    ],
    ids=["version", "engine-pin", "pdk-variant"],
)
def test_attach_refuses_recovery_launch_under_enforce(
    tmp_path, monkeypatch, image, code, reason
):
    world, job_id = _interrupted_submit(tmp_path, monkeypatch, engine_version="46")
    _never_launched(world, job_id)
    reads = _publish(tmp_path, monkeypatch, image)
    launches = _launches(world.runner)

    with pytest.raises(sim.SimError) as exc:
        world.run(attach_job_id=str(world.map_path))

    assert exc.value.code == code
    assert reason in str(exc.value)
    assert "no recovery instance was launched" in str(exc.value)
    assert "not submitted" not in str(exc.value)
    assert len(reads) == 1
    assert _launches(world.runner) == launches
    assert len(world.submitted) == HOSTS
    assert world.read_map()["shards"][-1]["state"] == "submitted"


@pytest.mark.parametrize("compatible", [False, True], ids=["refused", "launched"])
def test_recovery_shards_share_one_runner_check(tmp_path, monkeypatch, compatible):
    world, job_id = _interrupted_submit(tmp_path, monkeypatch)
    # Model a second submitted shard still waiting for its first launch.
    other = _unlaunch(world.map_path, 0, "submitted")
    for job in (job_id, other):
        _never_launched(world, job)
    image = _image(klt_version=RUNNER if compatible else SKEWED)
    reads = _publish(tmp_path, monkeypatch, image)
    launches = _launches(world.runner)

    if compatible:
        report = world.run(attach_job_id=str(world.map_path))
        assert [c["status"] for c in report["corners"]] == ["pass"] * UNITS
        assert len(_launches(world.runner)) == len(launches) + 2
    else:
        with pytest.raises(sim.SimError) as exc:
            world.run(attach_job_id=str(world.map_path))
        assert exc.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
        assert _launches(world.runner) == launches
    assert len(reads) == 1
    assert len(world.submitted) == HOSTS


def _finish_during_pointer_read(monkeypatch, unpublished, finishing):
    """Serve no ``status.json`` for the ``unpublished`` jobs. Those also in
    ``finishing`` publish theirs while the pointer is being read, as a job
    another client launched would; any other does once this client launches
    it."""
    unpublished = set(unpublished)
    transport = sb._run_subprocess
    read = sb.sim_batch_image.read_batch_runner_pointer

    def run(argv, timeout_s):
        if argv[1:3] == ["launch", "--job"]:
            unpublished.discard(argv[3])
        joined = " ".join(argv)
        if joined.endswith("status.json -") and any(j in joined for j in unpublished):
            return fake_completed(returncode=1, stderr="NoSuchKey")
        return transport(argv, timeout_s)

    def read_pointer(*args, **kwargs):
        result = read(*args, **kwargs)
        unpublished.difference_update(finishing)
        return result

    monkeypatch.setattr(sb, "_run_subprocess", run)
    monkeypatch.setattr(sb.sim_batch_image, "read_batch_runner_pointer", read_pointer)


@pytest.mark.parametrize("published", [RUNNER, SKEWED], ids=["compatible", "skewed"])
def test_a_shard_that_finishes_during_the_runner_check_is_only_collected(
    tmp_path, monkeypatch, published
):
    """The pointer read outdates the shard's status probe: the shard is
    probed again, so it is neither launched a second time nor refused."""
    world, job_id = _interrupted_submit(tmp_path, monkeypatch)
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=published))
    launches = _launches(world.runner)
    _finish_during_pointer_read(monkeypatch, [job_id], [job_id])

    report = world.run(attach_job_id=str(world.map_path))

    assert [c["status"] for c in report["corners"]] == ["pass"] * UNITS
    assert len(reads) == 1
    assert _launches(world.runner) == launches
    assert len(world.submitted) == HOSTS


@pytest.mark.parametrize("published", [RUNNER, SKEWED], ids=["compatible", "skewed"])
def test_the_runner_check_still_governs_a_sibling_that_needs_its_launch(
    tmp_path, monkeypatch, published
):
    """One submitted shard finishes during the shared read and the other does
    not: only the second is launched, or refused."""
    world, job_id = _interrupted_submit(tmp_path, monkeypatch)
    finished = _unlaunch(world.map_path, 0, "submitted")
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=published))
    launches = len(_launches(world.runner))
    _finish_during_pointer_read(monkeypatch, [job_id, finished], [finished])

    if published == RUNNER:
        report = world.run(attach_job_id=str(world.map_path))
        assert [c["status"] for c in report["corners"]] == ["pass"] * UNITS
        assert [a[3] for a in _launches(world.runner)[launches:]] == [job_id]
    else:
        with pytest.raises(sim.SimError) as exc:
            world.run(attach_job_id=str(world.map_path))
        assert exc.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
        assert len(_launches(world.runner)) == launches
    assert len(reads) == 1


@pytest.mark.parametrize("mode", ["status-present", "allocation-confirmed", "partial"])
def test_attach_skips_gates_when_submitted_shard_needs_no_launch(
    tmp_path, monkeypatch, mode
):
    world, job_id = _interrupted_submit(tmp_path, monkeypatch)
    if mode == "allocation-confirmed":
        document = world.read_map()
        document["shards"][-1]["allocation_confirmed"] = True
        world.map_path.write_text(json.dumps(document))
        world.runner.queue(
            f"{job_id}/status.json", fake_completed(returncode=1, stderr="NoSuchKey")
        )
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))
    launches = _launches(world.runner)

    report = world.run(
        attach_job_id=str(world.map_path), collect_partial=mode == "partial"
    )

    if mode == "partial":
        assert report["environment"]["remote"]["unfinished_shards"] == [
            {"index": HOSTS - 1, "job_id": job_id, "state": "unlaunched"}
        ]
    else:
        assert [c["status"] for c in report["corners"]] == ["pass"] * UNITS
    assert reads == []
    assert _launches(world.runner) == launches


@pytest.mark.parametrize("via_flag", [False, True], ids=["option", "flag"])
def test_attach_does_not_launch_a_gated_shard_with_staged_models(
    tmp_path, monkeypatch, via_flag
):
    """Every unit of that launch could only grade ``models_staged``. Such a
    map was written by a client before issue #11965, so the refusal is lifted
    for the submit alone."""
    options = {"stage_model_inputs": True}
    gate = {}
    if via_flag:
        gate["require_pdk_match"] = True
    else:
        options["require_pdk_match"] = True
    with monkeypatch.context() as older_client:
        older_client.setattr(
            sim_batch_pdk, "_refuse_staged_model_inputs", lambda _: None
        )
        world, job_id = _interrupted_submit(
            tmp_path, monkeypatch, gate=gate, options=options
        )
    _never_launched(world, job_id)
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    launches = _launches(world.runner)

    with pytest.raises(sim.SimError) as exc:
        world.run(attach_job_id=str(world.map_path), **gate)

    assert "cannot be combined with options.stage_model_inputs" in str(exc.value)
    assert "no recovery instance was launched" in str(exc.value)
    assert reads == []
    assert _launches(world.runner) == launches
    assert len(world.submitted) == HOSTS
    entry = world.read_map()["shards"][-1]
    assert (entry["job_id"], entry["state"]) == (job_id, "submitted")

    partial = world.run(attach_job_id=str(world.map_path), collect_partial=True, **gate)

    assert partial["environment"]["remote"]["unfinished_shards"] == [
        {"index": HOSTS - 1, "job_id": job_id, "state": "unlaunched"}
    ]
    assert _launches(world.runner) == launches


@pytest.mark.parametrize(
    "options",
    [{"stage_model_inputs": True}, {"require_pdk_match": True}],
    ids=["staged-ungated", "gated-unstaged"],
)
def test_attach_still_launches_a_shard_with_only_one_of_the_two_options(
    tmp_path, monkeypatch, options
):
    world, job_id = _interrupted_submit(tmp_path, monkeypatch, options=options)
    _never_launched(world, job_id)
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    launches = len(_launches(world.runner))

    world.run(attach_job_id=str(world.map_path))

    assert [a[3] for a in _launches(world.runner)[launches:]] == [job_id]
