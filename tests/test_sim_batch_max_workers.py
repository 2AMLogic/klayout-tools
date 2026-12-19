"""``max_workers`` reaches the staged ``batch`` job (issue #8348, Part A).

Each test starts at a public entry point -- ``run_sim``, ``--submit-only``,
the sharded submit, and the ``klt sim --batch-set`` CLI -- and inspects
what is actually serialized: the uploaded ``request.json`` and the
generated worker command. Nothing reaches ``aws``/S3 (the fake transport
from ``test_sim_batch.py``) and no engine runs.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)

PHYSICAL_CORES_SUFFIX = '${EDA_PHYSICAL_CORES:+--max-workers "$EDA_PHYSICAL_CORES"}'


@pytest.fixture
def staged(monkeypatch):
    """Run the fake fleet; collect every serialized worker request and every
    generated worker command, in submit order."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    seen: dict[str, list] = {"requests": [], "cmds": []}

    def _capture(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            seen["requests"].append(captured[0])
        return runner(argv, timeout_s)

    build = sb._build_batch_job_spec

    def _spec(*args, **kwargs):
        spec = build(*args, **kwargs)
        seen["cmds"].append(spec.cmd)
        return spec

    monkeypatch.setattr(sb, "_run_subprocess", _capture)
    monkeypatch.setattr(sb, "_build_batch_job_spec", _spec)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    return seen


def _request_path(tmp_path, **options):
    _write_body(tmp_path)
    request = _batch_request(tmp_path, **({"options": options} if options else {}))
    return _write_request(tmp_path, request)


def _assert_capped(seen, width):
    assert seen["requests"], "no request.json was uploaded"
    for document in seen["requests"]:
        assert document["options"]["max_workers"] == width
    assert seen["cmds"]
    for cmd in seen["cmds"]:
        assert PHYSICAL_CORES_SUFFIX not in cmd


def test_request_option_reaches_staged_request(tmp_path, staged):
    sim.run_sim(str(_request_path(tmp_path, max_workers=5)))
    _assert_capped(staged, 5)


def test_argument_reaches_staged_request(tmp_path, staged):
    sim.run_sim(str(_request_path(tmp_path)), max_workers=5)
    _assert_capped(staged, 5)


def test_argument_wins_over_request_option(tmp_path, staged):
    sim.run_sim(str(_request_path(tmp_path, max_workers=8)), max_workers=5)
    _assert_capped(staged, 5)


def test_submit_only_reaches_staged_request(tmp_path, staged):
    result = sim.run_sim(str(_request_path(tmp_path)), submit_only=True, max_workers=5)
    assert result["status"] == "submitted"
    _assert_capped(staged, 5)


def test_sharded_submit_reaches_every_shard(tmp_path, staged):
    _write_body(tmp_path)
    request = _batch_request(tmp_path, corners={"temperature_c": [0, 1, 2, 3]})
    sim.run_sim(
        str(_write_request(tmp_path, request)),
        submit_only=True,
        max_units_per_job=2,
        max_workers=5,
        artifacts_dir=str(tmp_path / "artifacts"),
    )
    assert len(staged["requests"]) == 2
    _assert_capped(staged, 5)


def test_unset_stays_unset(tmp_path, staged):
    sim.run_sim(str(_request_path(tmp_path)))
    assert staged["requests"] and staged["cmds"]
    assert all("max_workers" not in d["options"] for d in staged["requests"])
    assert all(PHYSICAL_CORES_SUFFIX in cmd for cmd in staged["cmds"])


def test_local_request_is_not_folded():
    request = {"options": {"timeout_s": 5}}
    from klayout_tools.sim_request_overrides import with_forwarded_max_workers

    assert with_forwarded_max_workers(request, "local-parallel", 5) is request
    assert with_forwarded_max_workers(request, "remote", 5) is request
    assert with_forwarded_max_workers(request, "batch", None) is request
    folded = with_forwarded_max_workers(request, "batch", 5)
    assert folded["options"] == {"timeout_s": 5, "max_workers": 5}
    assert request == {"options": {"timeout_s": 5}}  # never mutated


def test_batch_set_member_serializes_the_cap(tmp_path, staged, monkeypatch):
    """The set forwards ``--max-workers`` to its member *and* the member's
    serialized request carries it (the loss was after the hand-off)."""
    from klayout_tools import sim_set
    from klayout_tools.cli import main

    handed: list = []
    real_run = sim_set.run_sim_set.__kwdefaults__["run"]

    def _run(path, **kwargs):
        handed.append(kwargs.get("max_workers"))
        return real_run(path, **kwargs)

    monkeypatch.setattr(
        sim_set.run_sim_set,
        "__kwdefaults__",
        {**sim_set.run_sim_set.__kwdefaults__, "run": _run},
    )
    path = _request_path(tmp_path)
    # The fake report grades nothing (`not_checked`), so the exit code says
    # nothing here; what was serialized does.
    main(["sim", "--batch-set", str(path), "--max-workers", "5", "--format", "json"])
    assert handed == [5]
    _assert_capped(staged, 5)


def test_mem_per_worker_mb_is_staged_unevaluated(tmp_path, staged):
    """Part B: the memory option travels to the worker as given (the worker
    reads its own memory); the job command keeps the physical-core default."""
    sim.run_sim(str(_request_path(tmp_path, mem_per_worker_mb=4616)))
    assert [d["options"]["mem_per_worker_mb"] for d in staged["requests"]] == [4616]
    assert all(PHYSICAL_CORES_SUFFIX in cmd for cmd in staged["cmds"])
