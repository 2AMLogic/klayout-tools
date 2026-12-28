"""A sharded ``batch`` run whose deck has an include the worker reads for
itself can attach its shard map again (issue #11581).

Such an include is keyed under a fresh nonce per run, and that key is part
of the resume fingerprint, so a map -- which stores the fingerprint alone --
matched no later run, not even of an unchanged deck. The map now records
the closure key it was keyed with; ``--attach <shard map>`` re-keys the later
run under it and, when only the nonces differ, collects the shards and
reports the entries as unverified (as ``--attach <job id>`` does for one
job, #11346). Anything this host can read still refuses; ``--resume``, which
reuses what the map records, refuses too, naming the entries and the
collects that reach the paid-for shards; a map written before the key was
recorded is kept and its refusal names the per-shard route; and a bare
``--attach <shard job id>`` with no map in ``-o`` names the supported form.
Each ``run_sim`` call captures its own netlist snapshot, so two calls key
the deck afresh exactly as two processes would. Offline throughout: the fake
transport stands in for the fleet.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shard_map as sbm
from klayout_tools import sim_batch_shard_nonce as nonce
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_netlist import BatchNetlist
from test_sim_batch import (
    _batch_request,
    _corner_points,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_shard_attach import _lost, _states

#: A root only the worker has, so the client can never hash the include.
WORKER_PDK = "/runner/only/pdks"
TARGET = f"{WORKER_PDK}/r.inc"
REFUSED = sb.BATCH_SHARD_MANIFEST_CODE
CORNERS = [f"default/novdd/{temp}C" for temp in range(4)]
UNVERIFIED = [{"target": TARGET, "unhashed_reason": "pdk_root"}]


def _fleet(monkeypatch):
    """A fake fleet answering each shard with a report naming the corner ids
    that shard was sent (``_split_runner``, for this deck's id spelling)."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    def _capture(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            points = sim._corner_points_from_wire(document["_explicit_points"])
            runner.outputs_by_job[job_id] = {"report.json": _sim_report(points=points)}
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _capture)
    return runner


def _deck(
    tmp_path, monkeypatch, *, wait: bool = False
) -> tuple[object, Path, str, str]:
    """A four-corner ``batch`` request over the fake fleet, ``--submit-only
    --hosts 2`` (with ``--wait-for-capacity`` when ``wait``) into ``out``.
    Its deck reads one include the worker has and this host does not.
    Returns the runner, the request path, ``out`` and the map's path."""
    runner = _fleet(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    (tmp_path / "local.inc").write_text("C1 out 0 1n\n")
    (tmp_path / "body.spice").write_text(
        _write_body(tmp_path).read_text()
        + f'.include "local.inc"\n.include "{TARGET}"\n'
    )
    request = _batch_request(
        tmp_path,
        models={"pdk": "sky130A", "pdk_root": WORKER_PDK},
        corners={"temperature_c": [0, 1, 2, 3]},
    )
    path = _write_request(tmp_path, request)
    out = str(tmp_path / "artifacts")
    payload = sim.run_sim(
        str(path),
        submit_only=True,
        hosts=2,
        artifacts_dir=out,
        capacity_wait_s=600 if wait else None,
    )
    return runner, path, out, payload["manifest_path"]


def _map(path: str) -> dict:
    return json.loads(Path(path).read_text())


def _jobs(path: str) -> list[str]:
    return [shard["job_id"] for shard in _map(path)["shards"]]


def _refusal(call) -> SimError:
    with pytest.raises(SimError) as error:
        call()
    return error.value


# --------------------------------------------------------------------------- #
# The fingerprint itself: a per-run nonce, and a recorded key to re-key under.
# --------------------------------------------------------------------------- #


def test_two_runs_of_a_worker_read_deck_never_fingerprint_alike(tmp_path):
    """The cause (issue #11581): ``resume_fingerprint`` keys the worker-read
    include under a fresh nonce per capture, so two runs of one deck differ;
    re-keyed under the first run's recorded key, the second hashes the same."""
    netlist = tmp_path / "body.spice"
    netlist.write_text(f'* tb\nV1 vdd 0 1\n.include "{TARGET}"\n')
    request = {"netlist": "body.spice", "models": {"pdk_root": WORKER_PDK}}
    inputs = {
        "netlist_path": str(netlist),
        "models_lib": None,
        "analysis": {},
        "measurements_spec": [],
        "corner_points": [],
        "timeout_s": 1.0,
        "engine": "ngspice",
        "pdk_requirement": None,
    }
    runs = [
        sim.resume_fingerprint(
            request, inputs, snapshot=BatchNetlist.capture(request, str(netlist))
        )
        for _ in range(2)
    ]
    first, later = runs
    assert [set(e) for e in first.closure] == [{"host_resolved", "reason", "nonce"}]
    assert first.closure[0]["nonce"] != later.closure[0]["nonce"]
    assert first() != later()
    assert later.under(later.requirement, first.closure) == first()
    assert nonce.tolerance(
        {"fingerprint": first(), sbm.CLOSURE_KEY: first.closure}, later
    ) == (UNVERIFIED[0],)
    # Nothing recorded (a map written before #11581), or an opaque digest
    # instead of the run: no way to tell, so nothing is tolerated.
    assert nonce.tolerance({"fingerprint": first()}, later) == ()
    assert (
        nonce.tolerance({"fingerprint": first(), sbm.CLOSURE_KEY: first.closure}, None)
        == ()
    )


def test_tolerance_refuses_everything_this_host_can_read(tmp_path):
    """Only the nonces are let through: another netlist, another hashed
    include, another set of worker-read targets, analysis, measurements or
    corners all keep the map from matching."""
    netlist = tmp_path / "body.spice"
    netlist.write_text(f'* tb\nV1 vdd 0 1\n.include "local.inc"\n.include "{TARGET}"\n')
    (tmp_path / "local.inc").write_text("C1 out 0 1n\n")
    request = {"netlist": "body.spice", "models": {"pdk_root": WORKER_PDK}}

    def run(**changes):
        snapshot = BatchNetlist.capture(request, str(netlist))
        return sim.resume_fingerprint(
            request, {**_inputs(netlist), **changes}, snapshot=snapshot
        )

    first = run()
    document = {"fingerprint": first(), sbm.CLOSURE_KEY: first.closure}
    assert nonce.tolerance(document, run()) == (UNVERIFIED[0],)
    assert nonce.tolerance(document, run(analysis={"kind": "op"})) == ()
    assert nonce.tolerance(document, run(measurements_spec=[{"name": "v"}])) == ()
    assert nonce.tolerance(document, run(corner_points=_corner_points(3))) == ()
    with (tmp_path / "local.inc").open("a") as handle:
        handle.write("R9 out 0 1k\n")
    edited_include = run()
    assert nonce.tolerance(document, edited_include) == ()
    # The keys now differ in something readable, so the nonces are no
    # longer even the candidate cause.
    assert nonce.candidates(document, edited_include) == ()
    (tmp_path / "local.inc").write_text("C1 out 0 1n\n")
    netlist.write_text(
        f'* tb\nV1 vdd 0 1\n.include "local.inc"\n.include "{WORKER_PDK}/s.inc"\n'
    )
    assert nonce.tolerance(document, run()) == ()
    assert nonce.candidates(document, run()) == ()


def _inputs(netlist: Path) -> dict:
    return {
        "netlist_path": str(netlist),
        "models_lib": None,
        "analysis": {},
        "measurements_spec": [],
        "corner_points": _corner_points(2),
        "timeout_s": 1.0,
        "engine": "ngspice",
        "pdk_requirement": None,
    }


def test_mark_unverified_shapes():
    fleet = {"fleet": [None, {"job_id": "a"}, {"job_id": "b"}]}
    assert nonce.mark_unverified(fleet, ()) is fleet
    assert nonce.mark_unverified(None, (UNVERIFIED[0],)) is None
    assert nonce.mark_unverified(fleet, (UNVERIFIED[0],)) == {
        "fleet": [
            None,
            {"job_id": "a", "netlist_closure_unverified": UNVERIFIED},
            {"job_id": "b", "netlist_closure_unverified": UNVERIFIED},
        ]
    }
    assert nonce.mark_unverified({"job_id": "a"}, (UNVERIFIED[0],)) == {
        "job_id": "a",
        "netlist_closure_unverified": UNVERIFIED,
    }


# --------------------------------------------------------------------------- #
# --attach <shard map>
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("wait", [False, True], ids=["plain", "wait-for-capacity"])
@pytest.mark.parametrize("partial", [False, True], ids=["attach", "collect-partial"])
def test_attach_map_collects_the_shards_of_another_runs_map(
    tmp_path, monkeypatch, capsys, wait, partial
):
    """The map was written by another run of this deck, which keyed the
    worker-read include afresh. ``--attach <shard map>`` collects the
    finished shards (without launching anything) and every collected shard
    reports the entry as unverified -- never as verified by the receipt."""
    runner, path, out, manifest = _deck(tmp_path, monkeypatch, wait=wait)
    jobs = _jobs(manifest)
    assert _map(manifest)[sbm.CLOSURE_KEY][-1]["host_resolved"] == TARGET
    if partial:
        _states(monkeypatch, {jobs[1]: "running"})
    runner.calls.clear()

    report = sim.run_sim(
        str(path), attach_job_id=manifest, artifacts_dir=out, collect_partial=partial
    )

    collected = CORNERS[:2] if partial else CORNERS
    assert [
        c["corner_id"] for c in report["corners"] if c["status"] == "pass"
    ] == collected
    assert len(_lost(report["corners"])) == (2 if partial else 0)
    assert runner.argvs_matching("launch") == []
    fleet = report["environment"]["remote"]["fleet"]
    done = [
        job for job in fleet if isinstance(job, dict) and job.get("job_id") == jobs[0]
    ]
    assert done and done[0]["netlist_closure_unverified"] == UNVERIFIED
    for job in fleet:
        if isinstance(job, dict) and job.get("job_id") in jobs:
            assert job.get("netlist_closure_verified_by") != "receipt"
    assert (
        "only the nonces keyed on its worker-resolved include(s) differ"
        in capsys.readouterr().err
    )


def test_a_plain_attach_after_a_partial_one_finishes_the_rest(tmp_path, monkeypatch):
    runner, path, out, manifest = _deck(tmp_path, monkeypatch)
    jobs = _jobs(manifest)
    states = _states(monkeypatch, {jobs[1]: "running"})

    partial = sim.run_sim(
        str(path), attach_job_id=manifest, artifacts_dir=out, collect_partial=True
    )
    assert len(_lost(partial["corners"])) == 2
    states.clear()
    report = sim.run_sim(str(path), attach_job_id=manifest, artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == CORNERS
    assert {
        job["netlist_closure_unverified"][0]["target"]
        for job in report["environment"]["remote"]["fleet"]
    } == {TARGET}


def test_attach_map_copied_into_another_directory_collects(tmp_path, monkeypatch):
    """The reporter's form: the map alone, under its fixed basename, in an
    otherwise empty ``-o``."""
    _, path, out, manifest = _deck(tmp_path, monkeypatch)
    other = tmp_path / "other"
    other.mkdir()
    copied = str(other / sb.BATCH_SHARDS_FILENAME)
    Path(copied).write_text(Path(manifest).read_text())

    report = sim.run_sim(str(path), attach_job_id=copied, artifacts_dir=str(other))

    assert [c["corner_id"] for c in report["corners"]] == CORNERS


@pytest.mark.parametrize(
    "edited",
    ["body.spice", "local.inc", "target", "analysis", "measurements", "corners"],
)
def test_attach_map_still_refuses_a_change_this_host_can_read(
    tmp_path, monkeypatch, edited
):
    """Only the nonces are tolerated. Anything readable that differs refuses
    before any collection, and the map is kept."""
    runner, path, out, manifest = _deck(tmp_path, monkeypatch)
    before = Path(manifest).read_bytes()
    request = json.loads(path.read_text())
    if edited == "body.spice":
        (tmp_path / "body.spice").write_text(
            _write_body(tmp_path).read_text().replace("1k", "2k")
            + f'.include "local.inc"\n.include "{TARGET}"\n'
        )
    elif edited == "local.inc":
        (tmp_path / "local.inc").write_text("C1 out 0 2n\n")
    elif edited == "target":
        (tmp_path / "body.spice").write_text(
            _write_body(tmp_path).read_text()
            + f'.include "local.inc"\n.include "{WORKER_PDK}/s.inc"\n'
        )
    elif edited == "analysis":
        request["analysis"] = {"kind": "op"}
    elif edited == "measurements":
        request["measurements"] = [
            {"name": "vout", "spice": ".meas dc vout find v(out)"}
        ]
    else:
        request["corners"] = {"temperature_c": [0, 1, 2, 3, 4]}
    path.write_text(json.dumps(request))
    runner.calls.clear()

    error = _refusal(
        lambda: sim.run_sim(str(path), attach_job_id=manifest, artifacts_dir=out)
    )

    assert error.code == REFUSED
    assert runner.calls == []
    assert Path(manifest).read_bytes() == before
    message = str(error)
    if edited == "body.spice":
        # The key matches in everything readable, so the nonces are named --
        # and something else is said to differ too.
        assert "does not match this run's fingerprint" in message
        assert "something else differs too" in message
        assert f"'{TARGET}' (pdk_root)" in message
    elif edited in ("local.inc", "target"):
        # A hashed include, or the set of worker-read targets, is part of the
        # key itself: an edit, plain and simple, and the nonces are not blamed.
        assert "was written for a different request" in message
        assert TARGET not in message
    else:
        assert "submitted from a different request" in message


# --------------------------------------------------------------------------- #
# --resume
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "old_map", [False, True], ids=["map with key", "map before the key"]
)
def test_resume_refuses_naming_the_entries_and_the_collects(
    tmp_path, monkeypatch, old_map
):
    """``--resume`` reuses what the map records and cannot vouch for those
    inputs, so it refuses: naming the entry, the map-attach that collects
    the finished shards and the per-shard route -- never deletion alone --
    and it collects and launches nothing."""
    runner, path, out, manifest = _deck(tmp_path, monkeypatch)
    jobs = _jobs(manifest)
    if old_map:
        document = _map(manifest)
        del document[sbm.CLOSURE_KEY]
        Path(manifest).write_text(json.dumps(document))
    before = Path(manifest).read_bytes()
    runner.calls.clear()

    error = _refusal(lambda: sim.run_sim(str(path), resume=True, artifacts_dir=out))

    message = str(error)
    assert error.code == REFUSED
    assert f"'{TARGET}' (pdk_root)" in message
    assert f"`--attach {manifest} --collect-partial`" in message
    assert "`--attach <job id>` with the same -o" in message
    assert f"shard job ids: {', '.join(jobs)}" in message
    assert "delete it or drop --resume" not in message
    assert "the map is kept and nothing was collected" in message
    assert runner.calls == []
    assert Path(manifest).read_bytes() == before


# --------------------------------------------------------------------------- #
# A map written before the key was recorded; a bare --attach <shard job id>.
# --------------------------------------------------------------------------- #


def test_attach_refuses_a_map_without_the_key_naming_the_per_shard_route(
    tmp_path, monkeypatch, capsys
):
    """A map with only the nonce-bearing fingerprint cannot be compared, so
    it is kept and nothing is collected; the refusal names the entry and the
    per-shard route with the same ``-o``, which then does collect."""
    runner, path, out, manifest = _deck(tmp_path, monkeypatch)
    jobs = _jobs(manifest)
    document = _map(manifest)
    del document[sbm.CLOSURE_KEY]
    Path(manifest).write_text(json.dumps(document))
    runner.calls.clear()

    error = _refusal(
        lambda: sim.run_sim(str(path), attach_job_id=manifest, artifacts_dir=out)
    )

    message = str(error)
    assert error.code == REFUSED
    assert "does not match this run's fingerprint" in message
    assert "this map records no include-closure key" in message
    assert f"'{TARGET}' (pdk_root)" in message
    assert (
        "run the same request with the same -o directory and `--attach <job id>`"
        in message
    )
    assert f"shard job ids: {', '.join(jobs)}" in message
    assert "delete" not in message
    assert runner.calls == []

    report = sim.run_sim(str(path), attach_job_id=jobs[0], artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == CORNERS[:2]


def test_attach_shard_job_id_without_the_map_names_the_supported_form(
    tmp_path, monkeypatch
):
    """``--attach <shard job id>`` under a fresh ``-o`` finds no map to
    narrow the request, so one shard's report covers only its own units;
    the refusal names the supported form instead of a bare count."""
    runner, path, out, manifest = _deck(tmp_path, monkeypatch)
    jobs = _jobs(manifest)
    other = str(tmp_path / "other")

    error = _refusal(
        lambda: sim.run_sim(str(path), attach_job_id=jobs[0], artifacts_dir=other)
    )

    message = str(error)
    assert error.code == "batch_report_invalid"
    assert (
        "has no result for 2 of 4 requested corner(s), first 'default/novdd/2C'"
        in message
    )
    assert f"no {sb.BATCH_SHARDS_FILENAME} in {other} lists job {jobs[0]}" in message
    assert "pass the -o directory of the submitting run" in message
    # The supported form collects the shard alone and leaves the map.
    report = sim.run_sim(str(path), attach_job_id=jobs[0], artifacts_dir=out)
    assert [c["corner_id"] for c in report["corners"]] == CORNERS[:2]
    assert report["environment"]["remote"]["shard"] == {
        "unit_start": 0,
        "unit_count": 2,
        "request_unit_count": 4,
    }
    assert _jobs(manifest) == jobs
