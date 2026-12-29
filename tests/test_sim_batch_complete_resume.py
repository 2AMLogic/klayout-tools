"""Issue #8379: a sharded ``batch`` run that completes leaves a completion
record, so ``--resume`` against the same ``-o`` re-reports it locally and
submits nothing -- instead of re-billing every unit. Driven end to end through
``run_sim`` / ``run_sim_set`` against the intercepted batch transport, with
the issue's own shape: 30 Monte Carlo samples, 5 units per job, one job in
flight."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_complete, sim_batch_shards, sim_set
from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
    _write_body,
    uploaded_request_of,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

MISMATCH = "resume_fingerprint_mismatch"


class _Fleet:
    """The intercepted transport: every uploaded shard gets a report whose
    corners echo their sample index and drawn seed. ``fail_status`` makes
    every corner fail its measurement; ``lose`` names upload ordinals whose
    outputs are gone (a ``lost_shard``)."""

    def __init__(self, monkeypatch):
        self.runner = _FakeRunner()
        self.runner.default = fake_completed(_status("done"))
        _install_fake_batch_transport(monkeypatch, runner=self.runner)
        self.transport = sb._run_subprocess
        self.uploads: list[list[tuple[int, int]]] = []
        self.lose: set[int] = set()
        self.fail_status = False
        self.offline = False
        monkeypatch.setattr(sb, "_run_subprocess", self)

    def __call__(self, argv, timeout_s):
        if self.offline:  # old job objects are gone; nothing answers
            return fake_completed("", returncode=1, stderr="NoSuchKey: expired")
        payload = uploaded_request_of(argv)
        if payload is not None:
            document, job = payload
            points = sim._corner_points_from_wire(document["_explicit_points"])
            self.uploads.append(
                [(p.sample_index, p.mc_seed["rndseed"]) for p in points]
            )
            report = json.loads(_sim_report([p.corner_id for p in points]))
            for corner, point in zip(report["corners"], points, strict=True):
                status = "fail" if self.fail_status else "pass"
                corner.update(
                    status=status,
                    monte_carlo={
                        "sample_index": point.sample_index,
                        "seed": point.mc_seed["rndseed"],
                    },
                    measurements=[
                        dict(name="vout", value=1.0, margin=None, status=status)
                    ],
                )
            self.runner.outputs_by_job[job] = (
                {}
                if len(self.uploads) in self.lose
                else {"report.json": json.dumps(report)}
            )
        return self.transport(argv, timeout_s)

    def launches(self) -> int:
        return len(_launches(self.runner))


def _mc_request(tmp_path, name="req", seed=42, n=30, host_default=False):
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        monte_carlo={"n": n, "seed": seed, "vary": "process"},
        measurements=[{"name": "vout", "expr": "v(out)", "reduce": "max"}],
    )
    request["batch"].update(max_units_per_job=5, max_concurrent_jobs=1)
    if host_default:
        del request["backend"]
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(request))
    return str(path)


def _seeds(report):
    return [
        (c["monte_carlo"]["sample_index"], c["monte_carlo"]["seed"])
        for c in report["corners"]
    ]


def _job_ids(report):
    remote = report["environment"].get("remote") or {}
    return [e.get("job_id") for e in remote.get("fleet") or []] + (
        [remote["job_id"]] if remote.get("job_id") else []
    )


def _complete_run(
    tmp_path,
    monkeypatch,
    *,
    fail=False,
    prepare=None,
    host_default=False,
    resume=True,
):
    fleet = _Fleet(monkeypatch)
    fleet.fail_status = fail
    path = _mc_request(tmp_path, host_default=host_default)
    if prepare is not None:
        prepare()  # after the request writes body.spice
    if host_default:
        monkeypatch.setenv(sim.BACKEND_ENV, "batch")

        def no_local_sweep(*args, **kwargs):
            raise AssertionError("the local backend must not be reached")

        monkeypatch.setitem(sim._BACKENDS, "local", no_local_sweep)
    artifacts = tmp_path / "artifacts"
    first = sim.run_sim(path, artifacts_dir=str(artifacts), resume=resume)
    assert len(fleet.uploads) == 6
    return fleet, path, artifacts, first


@pytest.mark.parametrize("fail", [False, True], ids=["pass", "fail"])
def test_completed_run_is_rereported_offline_with_nothing_submitted(
    tmp_path, monkeypatch, capsys, fail
):
    fleet, path, artifacts, first = _complete_run(tmp_path, monkeypatch, fail=fail)
    assert first["status"] == ("fail" if fail else "pass")
    assert not (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    assert not (artifacts / "checkpoint.json").exists()
    record = json.loads((artifacts / sim_batch_complete.COMPLETE_FILENAME).read_text())
    assert len(record["corners"]) == 30
    launches = fleet.launches()
    fleet.uploads.clear()
    fleet.offline = True  # the old job objects are no longer available

    second = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

    assert fleet.uploads == [] and fleet.launches() == launches
    assert second["status"] == first["status"]
    assert second["environment"]["resume"]["resumed_corners"] == 30
    assert _job_ids(second) == _job_ids(first) and len(_job_ids(first)) == 6
    assert _seeds(second) == _seeds(first)
    assert "reused all 30 unit(s) of a completed run" in capsys.readouterr().err
    # Still re-reportable on the next pass.
    assert (artifacts / sim_batch_complete.COMPLETE_FILENAME).exists()


@pytest.mark.parametrize("first_resume", [False, True], ids=["fresh", "resumable"])
def test_completed_run_is_rereported_under_a_batch_host_default(
    tmp_path, monkeypatch, capsys, first_resume
):
    """Issue #8915: with only `$KLT_SIM_BACKEND=batch` selecting the backend,
    the completion record keeps the resume on `batch` -- the finished run is
    re-reported with nothing submitted, never re-run on the submitting host.
    The first run goes to the fleet whether or not it carries `--resume`: a
    first run with nothing to resume is a fresh dispatch (issue #8949), so a
    sweep can opt in up front and still be re-reported from the record."""
    fleet, path, artifacts, first = _complete_run(
        tmp_path, monkeypatch, host_default=True, resume=first_resume
    )
    launches = fleet.launches()
    fleet.uploads.clear()
    fleet.offline = True

    second = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

    assert second["environment"]["backend"] == {
        "resolved": "batch",
        "source": "env",
        "requested": "batch",
    }
    assert fleet.uploads == [] and fleet.launches() == launches
    assert second["status"] == first["status"] == "pass"
    assert second["environment"]["resume"]["resumed_corners"] == 30
    assert _seeds(second) == _seeds(first)
    assert "reused all 30 unit(s) of a completed run" in capsys.readouterr().err


@pytest.mark.parametrize("first_resume", [False, True], ids=["fresh", "resumable"])
def test_a_run_with_nothing_retained_names_its_own_request(
    tmp_path, monkeypatch, first_resume
):
    """The record names the request that produced every corner (issue #11034):
    a sharded run with no earlier map or checkpoint to reuse vouches for its
    own request, whether or not it was invoked with ``--resume``. Only a
    retained blocking map's reused corners leave the digest out."""
    _, path, artifacts, _ = _complete_run(tmp_path, monkeypatch, resume=first_resume)

    record = json.loads((artifacts / sim_batch_complete.COMPLETE_FILENAME).read_text())

    with open(path) as handle:
        request = json.load(handle)
    assert record["request_sha256"] == sim_batch_shards.resume_request_sha256(request)


def test_changed_seed_is_refused_before_any_submit(tmp_path, monkeypatch):
    fleet, path, artifacts, first = _complete_run(tmp_path, monkeypatch)
    record = artifacts / sim_batch_complete.COMPLETE_FILENAME
    before = record.read_bytes()
    request = json.loads(open(path).read())
    request["monte_carlo"]["seed"] = 43
    open(path, "w").write(json.dumps(request))
    fleet.uploads.clear()
    launches = fleet.launches()

    with pytest.raises(SimError) as exc:
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

    # Refused before any write. Which check sees the seed first is not this
    # test's to pin: the fingerprint once #8390 keys the drawn seeds in,
    # the units digest before that.
    assert exc.value.code == MISMATCH
    assert record.read_bytes() == before
    assert fleet.uploads == [] and fleet.launches() == launches
    # Dropping --resume runs the new seed fresh and replaces the record.
    fresh = sim.run_sim(path, artifacts_dir=str(artifacts))
    assert len(fleet.uploads) == 6
    assert set(_seeds(fresh)).isdisjoint(_seeds(first))
    fleet.uploads.clear()
    again = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert fleet.uploads == [] and _seeds(again) == _seeds(fresh)


def test_changed_request_is_refused(tmp_path, monkeypatch):
    fleet, path, artifacts, _ = _complete_run(tmp_path, monkeypatch)
    request = json.loads(open(path).read())
    request["analysis"]["args"] = "1n 2u"
    open(path, "w").write(json.dumps(request))
    fleet.uploads.clear()
    with pytest.raises(SimError) as exc:
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert exc.value.code == MISMATCH and "different request" in str(exc.value)
    assert fleet.uploads == []


def _nest_includes(tmp_path, ohms=1000):
    """body.spice -> inc_a.spice -> inc_b.spice; only inc_b holds the value,
    so the request, the top netlist and the immediate include stay unchanged
    when it is edited."""

    def set_ohms(value):
        body = tmp_path / "body.spice"
        if '.include "inc_a.spice"' not in body.read_text():
            body.write_text(body.read_text() + '\n.include "inc_a.spice"\n')
            (tmp_path / "inc_a.spice").write_text('.include "inc_b.spice"\n')
        (tmp_path / "inc_b.spice").write_text(f"Rnest nest_a nest_b {value}\n")

    return set_ohms


@pytest.mark.parametrize("fail", [False, True], ids=["pass", "fail"])
def test_transitive_include_edit_is_refused_and_unchanged_reused(
    tmp_path, monkeypatch, fail
):
    set_ohms = _nest_includes(tmp_path)
    fleet, path, artifacts, first = _complete_run(
        tmp_path, monkeypatch, fail=fail, prepare=lambda: set_ohms(1000)
    )
    fleet.uploads.clear()
    launches = fleet.launches()

    set_ohms(3000)  # only the second-level include changes
    with pytest.raises(SimError) as exc:
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert exc.value.code == MISMATCH and "netlist" in str(exc.value)
    assert fleet.uploads == [] and fleet.launches() == launches

    set_ohms(1000)  # restored: the original record is reusable again
    fleet.offline = True
    again = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert fleet.uploads == [] and fleet.launches() == launches
    assert again["status"] == first["status"]


@pytest.mark.parametrize("stored", ["absent", "null"])
def test_record_without_netlist_identity_is_refused(tmp_path, monkeypatch, stored):
    fleet, path, artifacts, _ = _complete_run(tmp_path, monkeypatch)
    record = artifacts / sim_batch_complete.COMPLETE_FILENAME
    document = json.loads(record.read_text())
    if stored == "absent":
        del document["netlist_sha256"]
    else:
        document["netlist_sha256"] = None
    record.write_text(json.dumps(document))
    fleet.uploads.clear()
    with pytest.raises(SimError) as exc:
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert exc.value.code == MISMATCH and "netlist identity" in str(exc.value)
    assert fleet.uploads == []


def test_unresolvable_include_closure_refuses_reuse(tmp_path, monkeypatch):
    set_ohms = _nest_includes(tmp_path)
    fleet, path, artifacts, _ = _complete_run(
        tmp_path, monkeypatch, prepare=lambda: set_ohms(1000)
    )
    (tmp_path / "inc_b.spice").unlink()  # the closure can no longer be resolved
    fleet.uploads.clear()
    with pytest.raises(SimError) as exc:
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert exc.value.code == MISMATCH and fleet.uploads == []


def _host_resolved_include(tmp_path, runner_only="/runner/only/pdks"):
    """Include a file under the request's ``models.pdk_root`` -- a root the
    *executing* host resolves, so staging leaves the directive verbatim and
    the closure records it unhashed (``sha256: null``): only the worker
    holds that file's bytes."""

    def stage():
        body = tmp_path / "body.spice"
        body.write_text(
            body.read_text() + f'\n.include "{runner_only}/qualification.inc"\n'
        )
        request = json.loads((tmp_path / "req.json").read_text())
        request["models"]["pdk_root"] = runner_only
        (tmp_path / "req.json").write_text(json.dumps(request))

    return stage


def test_unhashed_include_closure_refuses_reuse(tmp_path, monkeypatch):
    """A file only the executing host holds cannot be hashed here, so its
    descriptor reads the same whatever that file holds: the record is
    written (the fresh run executes) but refused on reuse, like an
    unresolvable closure, rather than trusted on an identity that cannot
    see an edit to it."""
    fleet, path, artifacts, first = _complete_run(
        tmp_path, monkeypatch, prepare=_host_resolved_include(tmp_path)
    )
    assert first["status"] == "pass"
    closure = first["environment"]["netlist_closure"]
    assert any(entry["sha256"] is None for entry in closure)
    record = artifacts / sim_batch_complete.COMPLETE_FILENAME
    assert json.loads(record.read_text())["netlist_sha256"] is None
    before = record.read_bytes()
    fleet.uploads.clear()
    launches = fleet.launches()

    with pytest.raises(SimError) as exc:
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert exc.value.code == MISMATCH and "fully hashed" in str(exc.value)
    assert record.read_bytes() == before
    assert fleet.uploads == [] and fleet.launches() == launches


def test_run_without_resume_discards_the_record_before_dispatch(tmp_path, monkeypatch):
    fleet, path, artifacts, _ = _complete_run(tmp_path, monkeypatch)
    record = artifacts / sim_batch_complete.COMPLETE_FILENAME
    fleet.uploads.clear()
    fleet.lose = {6}  # the fresh run is interrupted: its last shard is lost
    partial = sim.run_sim(path, artifacts_dir=str(artifacts))
    assert len(fleet.uploads) == 6 and partial["status"] == "error"
    assert not record.exists()  # never re-reports the superseded run
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    fleet.uploads.clear()
    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert [len(u) for u in fleet.uploads] == [5]  # only the lost shard
    assert resumed["status"] == "pass" and record.exists()


def test_dry_run_and_unreadable_record(tmp_path, monkeypatch):
    fleet, path, artifacts, _ = _complete_run(tmp_path, monkeypatch)
    record = artifacts / sim_batch_complete.COMPLETE_FILENAME
    before = record.read_text()
    sim.run_sim(path, artifacts_dir=str(artifacts), dry_run=True)
    assert record.read_text() == before
    record.write_text("{not json")
    fleet.uploads.clear()
    with pytest.raises(SimError) as exc:
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert exc.value.code == MISMATCH and "unreadable" in str(exc.value)
    assert fleet.uploads == []


def test_interrupted_between_record_and_map_removal(tmp_path, monkeypatch):
    """Ordering: the record is durable before the map goes. A client killed
    in between leaves both; ``--resume`` takes the record and never probes."""
    fleet = _Fleet(monkeypatch)
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"

    def killed(_artifacts_dir):
        raise KeyboardInterrupt

    monkeypatch.setattr(sb, "_remove_shard_manifest", killed)
    with pytest.raises(KeyboardInterrupt):
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    monkeypatch.undo()
    fleet = _Fleet(monkeypatch)
    fleet.offline = True
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    assert (artifacts / sim_batch_complete.COMPLETE_FILENAME).exists()
    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert resumed["status"] == "pass" and fleet.uploads == []
    assert resumed["environment"]["resume"]["resumed_corners"] == 30
    assert not (artifacts / sb.BATCH_SHARDS_FILENAME).exists()


def test_record_write_failure_keeps_the_map(tmp_path, monkeypatch, capsys):
    """No record means no completion claim: the map stays for the harvest
    instead of leaving nothing (today's re-bill)."""
    _Fleet(monkeypatch)
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    real_replace = sim_batch_complete.os.replace

    def refuse(src, dst):
        if dst.endswith(sim_batch_complete.COMPLETE_FILENAME):
            raise OSError("disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(sim_batch_complete.os, "replace", refuse)
    report = sim.run_sim(path, artifacts_dir=str(artifacts))
    assert report["status"] == "pass"
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    assert not (artifacts / sim_batch_complete.COMPLETE_FILENAME).exists()
    assert not list(artifacts.glob("batch-complete.json.tmp.*"))
    assert "could not write completion record" in capsys.readouterr().err


def test_batch_set_resume_submits_only_incomplete_members(tmp_path, monkeypatch):
    fleet = _Fleet(monkeypatch)
    paths = [_mc_request(tmp_path, name=f"m{i}", seed=42 + i, n=10) for i in range(2)]
    outdir = tmp_path / "out"
    fleet.lose = {4}  # member 1's second (last) shard is lost on pass 1

    def run_set():
        return sim_set.run_sim_set(
            paths, outdir=str(outdir), max_in_flight=1, resume=True
        )

    first = run_set()
    assert [r["status"] for r in first["requests"]] == ["pass", "error"]
    assert len(fleet.uploads) == 4
    fleet.uploads.clear()

    second = run_set()
    assert [r["status"] for r in second["requests"]] == ["pass", "pass"]
    # Member 0 is re-reported from its record (#8379) and keeps the job ids of
    # the run that produced its units (#9356); nothing was submitted for it.
    assert second["requests"][0]["job_ids"] == first["requests"][0]["job_ids"]
    assert len(second["requests"][1]["job_ids"]) == 1
    assert [len(u) for u in fleet.uploads] == [5]  # member 1's lost shard only
    fleet.uploads.clear()

    third = run_set()
    assert [r["status"] for r in third["requests"]] == ["pass", "pass"]
    assert [r["job_ids"] for r in third["requests"]] == [
        r["job_ids"] for r in second["requests"]
    ]
    assert all(r["job_ids"] for r in third["requests"])
    assert fleet.uploads == []
    for entry in third["requests"]:
        report = json.loads(open(entry["report"]).read())
        assert report["environment"]["resume"]["resumed_corners"] == 10
