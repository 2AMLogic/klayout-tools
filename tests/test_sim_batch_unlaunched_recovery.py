"""An incomplete sharded ``batch`` run names the command that finishes it
(issue #12042).

``--resume`` refuses the shard map of a deck the worker partly reads for
itself: a worker-read ``.include`` (#11581) or a worker-resolved ``.lib``
(#10632). A plain ``--attach <shard map>`` finishes such a run, so the first
incomplete report and its stderr hint say that, not ``--resume``. Offline:
the fake fleet refuses the second shard's launch for capacity until the test
lets capacity return.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_unrun_signal as unrun_signal
from klayout_tools.sim import SimError
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_shard_attach import _lost

INCLUDE = "$PDK_ROOT/r.inc"
#: A root only the worker has, so the client can never read the library.
WORKER_PDK = "/runner/only/pdks"
LIBRARY = f"{WORKER_PDK}/models.lib.spice"
WORKER_INCLUDE = f'.include "{INCLUDE}"\n'
WORKER_LIBRARY = f'.lib "{LIBRARY}" tt\n'
VERIFIABLE = '.include "local.inc"\n'
CORNERS = [f"default/novdd/{temp}C" for temp in range(4)]
ATTACH = "attach_shard_map"


class _Fleet:
    """Every job answers ``done`` with its own units, except the shard holding
    the 2C corner: while ``refusing``, its launch is refused for capacity and
    it has no ``status.json``."""

    def __init__(self, monkeypatch):
        self.runner = _FakeRunner()
        self.runner.default = fake_completed(_status("done"))
        self.refusing: bool | int = True
        self.held: str | None = None
        self.launched: set[str] = set()
        self.uploads: list[str] = []
        self.attempts: list[str] = []  # job ids of every launch, refused or not
        _install_fake_batch_transport(monkeypatch, runner=self.runner)
        monkeypatch.setattr(sb, "_run_subprocess", self)
        monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)

    def __call__(self, argv, timeout_s):
        joined = " ".join(argv)
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            temps = [int(p["temperature_c"]) for p in document["_explicit_points"]]
            self.uploads.append(job_id)
            self.held = job_id if 2 in temps else self.held
            ids = tuple(f"default/novdd/{temp}C" for temp in temps)
            self.runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(corner_ids=ids)
            }
        if "launch --job" in joined and "--apply" in joined:
            job_id = argv[argv.index("--job") + 1]
            self.attempts.append(job_id)
            if job_id == self.held and self.refusing:
                if self.refusing is not True:  # a count of refusals left
                    self.refusing -= 1
                return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
            self.launched.add(job_id)
        if joined.endswith("status.json -") and self.held not in self.launched:
            if self.held and self.held in joined:
                return fake_completed(returncode=1, stderr="404")
        return self.runner(argv, timeout_s)

    def forget_calls(self) -> None:
        self.attempts.clear()
        self.uploads.clear()


def _incomplete_run(tmp_path, monkeypatch, directive: str):
    """A blocking four-corner run on two shards whose second shard was
    submitted and never launched. Returns the fleet, the request path, the
    output directory, the report and the shard map's path."""
    (tmp_path / ".git").mkdir()
    fleet = _Fleet(monkeypatch)
    (tmp_path / "local.inc").write_text("C1 out 0 1n\n")
    (tmp_path / "body.spice").write_text(_write_body(tmp_path).read_text() + directive)
    request = _batch_request(
        tmp_path,
        models={"pdk": "sky130A", "pdk_root": WORKER_PDK},
        corners={"temperature_c": [0, 1, 2, 3]},
    )
    request["batch"]["capacity_retries"] = 0
    path = _write_request(tmp_path, request)
    out = str(tmp_path / "artifacts")
    report = sim.run_sim(str(path), hosts=2, artifacts_dir=out)
    return fleet, path, out, report, str(Path(out) / sb.BATCH_SHARDS_FILENAME)


def _passed(report) -> list[str]:
    return [c["corner_id"] for c in report["corners"] if c["status"] == "pass"]


def _shard_states(manifest: str) -> list[str]:
    return [
        shard["state"] for shard in json.loads(Path(manifest).read_text())["shards"]
    ]


def _assert_incomplete(remote) -> None:
    assert remote["unrun_units"] == 2
    assert remote["resumable"] is True
    assert remote["shard_map"] == "artifacts/batch-shards.json"


def _assert_attach_advice(err: str, manifest: str) -> None:
    assert f"`--attach {manifest}` in place of --resume" in err
    assert "the same request and -o directory" in err
    assert "--resume cannot verify what the worker reads for itself" in err
    assert "--wait-for-capacity" in err
    assert f"`--attach {manifest} --collect-partial` only collects" in err
    assert "rerun with --resume" not in err


@pytest.mark.parametrize(
    "directive, target",
    [(WORKER_INCLUDE, INCLUDE), (WORKER_LIBRARY, LIBRARY)],
    ids=["include", "lib"],
)
def test_refused_launch_of_a_worker_read_deck_advises_plain_attach(
    tmp_path, monkeypatch, capsys, directive, target
):
    """The report and stderr name plain attach; following that advice once
    capacity returns launches only the recorded unlaunched job and yields
    every corner."""
    fleet, path, out, report, manifest = _incomplete_run(
        tmp_path, monkeypatch, directive
    )

    remote = report["environment"]["remote"]
    assert remote["unlaunched_shards"] == 1
    assert remote["recovery_action"] == ATTACH
    _assert_incomplete(remote)
    assert _passed(report) == CORNERS[:2]
    assert _shard_states(manifest) == ["collected", "submitted"]
    err = capsys.readouterr().err
    assert "1 of 2 batch job(s) were submitted but never launched" in err
    assert target in err
    _assert_attach_advice(err, manifest)
    unlaunched = fleet.held
    fleet.forget_calls()
    fleet.refusing = False

    finished = sim.run_sim(str(path), attach_job_id=manifest, artifacts_dir=out)

    assert _passed(finished) == CORNERS
    assert fleet.attempts == [unlaunched]
    assert fleet.uploads == []
    remote = finished["environment"]["remote"]
    assert "recovery_action" not in remote
    assert "resumable" not in remote
    if directive == WORKER_INCLUDE:
        assert [job["netlist_closure_unverified"] for job in remote["fleet"]] == [
            [{"target": INCLUDE, "unhashed_reason": "env_var"}]
        ] * 2


@pytest.mark.parametrize(
    "directive", [WORKER_INCLUDE, WORKER_LIBRARY], ids=["include", "lib"]
)
def test_the_advised_route_is_needed_because_resume_refuses(
    tmp_path, monkeypatch, directive
):
    fleet, path, out, _, manifest = _incomplete_run(tmp_path, monkeypatch, directive)
    before = Path(manifest).read_bytes()
    fleet.forget_calls()
    fleet.refusing = False

    with pytest.raises(SimError) as error:
        sim.run_sim(str(path), resume=True, artifacts_dir=out)

    assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert fleet.attempts == []
    assert Path(manifest).read_bytes() == before


@pytest.mark.parametrize("partial", [True, False], ids=["collect-partial", "attach"])
@pytest.mark.parametrize(
    "directive", [WORKER_INCLUDE, WORKER_LIBRARY], ids=["include", "lib"]
)
def test_a_still_incomplete_attach_keeps_advising_attach(
    tmp_path, monkeypatch, capsys, directive, partial
):
    """``--collect-partial`` launches nothing, and a plain attach can be
    refused capacity again; neither sends the caller to ``--resume``."""
    fleet, path, out, _, manifest = _incomplete_run(tmp_path, monkeypatch, directive)
    capsys.readouterr()
    fleet.forget_calls()
    fleet.refusing = not partial

    report = sim.run_sim(
        str(path), attach_job_id=manifest, artifacts_dir=out, collect_partial=partial
    )

    assert _passed(report) == CORNERS[:2]
    assert len(_lost(report["corners"])) == 2
    assert set(fleet.attempts) == (set() if partial else {fleet.held})
    remote = report["environment"]["remote"]
    assert remote["recovery_action"] == ATTACH
    _assert_incomplete(remote)
    _assert_attach_advice(capsys.readouterr().err, manifest)


def test_the_advised_attach_waits_out_a_refusal_the_request_asks_for(
    tmp_path, monkeypatch
):
    """``--attach`` ignores ``--wait-for-capacity`` (issue #12097); the advice
    says the request's ``batch.capacity_wait_s`` still applies."""
    fleet, path, out, _, manifest = _incomplete_run(
        tmp_path, monkeypatch, WORKER_INCLUDE
    )
    fleet.forget_calls()
    fleet.refusing = 1
    ignored = sim.run_sim(
        str(path), attach_job_id=manifest, artifacts_dir=out, capacity_wait_s=600
    )
    assert "capacity_wait_ignored" in {d["code"] for d in ignored["diagnostics"]}
    assert fleet.attempts == [fleet.held]  # the flag bought no retry
    request = json.loads(path.read_text())
    request["batch"]["capacity_wait_s"] = 600
    path.write_text(json.dumps(request))
    fleet.forget_calls()
    fleet.refusing = 1

    finished = sim.run_sim(str(path), attach_job_id=manifest, artifacts_dir=out)

    assert _passed(finished) == CORNERS
    assert fleet.attempts == [fleet.held] * 2


def test_verifiable_inputs_still_advise_resume(tmp_path, monkeypatch, capsys):
    fleet, path, out, report, manifest = _incomplete_run(
        tmp_path, monkeypatch, VERIFIABLE
    )

    remote = report["environment"]["remote"]
    assert remote["unlaunched_shards"] == 1
    assert "recovery_action" not in remote
    _assert_incomplete(remote)
    err = capsys.readouterr().err
    assert "rerun with --resume and the same outdir to launch them" in err
    assert f"--attach {manifest}" not in err
    fleet.forget_calls()
    fleet.refusing = False

    finished = sim.run_sim(str(path), resume=True, artifacts_dir=out)

    assert _passed(finished) == CORNERS
    assert len(fleet.attempts) == 1


# --------------------------------------------------------------------------- #
# Lost and worker-skipped units, with no unlaunched shard.
# --------------------------------------------------------------------------- #


def _map_file(tmp_path, **recorded) -> str:
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    path.write_text(json.dumps(recorded))
    return str(path)


_RECORDED = {"netlist_closure": [{"host_resolved": INCLUDE, "reason": "env_var"}]}


def test_lost_units_of_a_worker_read_map_advise_attach(tmp_path, capsys):
    manifest = _map_file(tmp_path, **_RECORDED)

    environment = unrun_signal.apply_unrun_signal(
        {"job": "x"},
        2,
        str(tmp_path),
        None,
        worker_skips=["budget_exceeded"],
    )

    assert environment["recovery_action"] == ATTACH
    assert environment["unrun_units"] == 3
    err = capsys.readouterr().err
    assert "3 unit(s) never ran" in err
    assert f"`--attach {manifest}` in place of --resume" in err
    assert "never replaces a job" in err
    assert "options.wall_clock_budget_s" in err
    assert "rerun with --resume" not in err


def test_worker_skips_alone_get_no_attach_action(tmp_path):
    """Attaching collects the same skipped corners again."""
    _map_file(tmp_path, **_RECORDED)

    environment = unrun_signal.apply_unrun_signal(
        {"job": "x"}, 0, str(tmp_path), None, worker_skips=["orphaned"]
    )

    assert environment["unrun_units"] == 1
    assert "recovery_action" not in environment


@pytest.mark.parametrize(
    "text",
    ["not json", "[]", "{}", '{"netlist_closure": [{"sha256": "0"}]}'],
)
def test_a_map_recording_nothing_worker_read_keeps_the_resume_guidance(tmp_path, text):
    (tmp_path / sb.BATCH_SHARDS_FILENAME).write_text(text)

    assert unrun_signal.resume_refused_inputs(str(tmp_path / "batch-shards.json")) == ()
