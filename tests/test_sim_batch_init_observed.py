"""The worker's observed init on a collected corner-mode batch report (issue #11663).

``environment.ngspice_init`` keeps the client's ``source: "runner"`` label and
gains ``observed``: the workers' ``{source, lines, sha256}`` when every job of
the run reported the same one, else ``null``. A job that read no init file on
a request that declared none warns once on stderr. The worker observations
travel the same fake transport as issue #6045
(``test_sim_batch_spiceinit.py``); no test here touches AWS or S3.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_spiceinit as init
from test_sim import _write_body, _write_request
from test_sim_batch import (
    FAKE_BUCKET,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
    _sim_report,
    _status,
    fake_completed,
    uploaded_request_of,
)
from test_sim_spiceinit import _sha

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

RUNNER = {"source": "runner", "lines": None, "sha256": None}
NONE = {"source": "none", "lines": None, "sha256": None}
HOME = {"source": "home", "lines": None, "sha256": _sha("set wnflag=1\n")}
REQUEST = {
    "source": "request",
    "lines": ["set wnflag=1"],
    "sha256": _sha("set wnflag=1\n"),
}
PIN = {
    "source": "thread_pin",
    "lines": ["set num_threads=2"],
    "sha256": _sha("set num_threads=2\n"),
}
MALFORMED = {"source": "request", "lines": ["set wnflag=1"], "sha256": "truncated"}


def _single(block):
    return {"job_id": "klt-sim-one", "worker_environment": {"ngspice_init": block}}


def _fleet(*observations):
    return {"fleet": [_single(block) for block in observations]}


#: What ``--collect-partial`` leaves under ``remote`` for an uncollected shard.
_UNFINISHED = [{"index": 1, "job_id": "klt-sim-uncollected", "state": "running"}]


# ``observed``: the common observation, or nothing.


@pytest.mark.parametrize(
    "remote,expected",
    [
        (None, None),
        ({}, None),
        (_fleet(NONE), NONE),
        (_fleet(REQUEST), REQUEST),
        ({"job_id": "klt-sim-one", "worker_environment": {}}, None),
        (_single(None), None),
        (_single(MALFORMED), None),
        (_single("/home/private/.spiceinit"), None),
        ({"fleet": []}, None),
        # No job record (``job_records`` is empty): nothing was observed.
        ({"fleet": [], **_single(NONE)}, None),
        ({"worker_environment": {"ngspice_init": NONE}}, None),
        (_fleet(NONE, NONE, NONE), NONE),
        (_fleet(NONE, HOME), None),
        (_fleet(NONE, None), None),
        (_fleet(NONE, MALFORMED), None),
        ({"fleet": [_single(NONE), "junk"]}, None),
        (_fleet(NONE, NONE) | {"unfinished_shards": _UNFINISHED}, None),
        ({"fleet": [], "unfinished_shards": _UNFINISHED, **_single(NONE)}, None),
    ],
)
def test_observed_is_the_common_observation_or_nothing(remote, expected):
    assert init.observed_init(remote) == expected


def test_observed_block_is_bounded_again_not_copied():
    remote = _single(
        {
            **HOME,
            "lines": ["private home content"],
            "path": "/home/private/.spiceinit",
        }
    )
    assert init.observed_init(remote) == HOME


def test_unobserved_jobs_borrow_no_client_home(tmp_path, monkeypatch):
    (tmp_path / ".spiceinit").write_text("set wnflag=1\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert init.observed_init({"worker_environment": {}}) is None
    assert init.observed_init(_fleet(HOME, None)) is None


# The warning: any job on a collected ngspice batch run that read no init file.


@pytest.mark.parametrize(
    "remote",
    [
        _single(NONE),
        _fleet(HOME, NONE),
        _fleet(NONE, None),
        _fleet(NONE) | {"unfinished_shards": _UNFINISHED},
    ],
    ids=["single", "one-of-fleet", "beside-unobserved", "beside-uncollected"],
)
def test_warning_text_when_any_job_read_no_init(remote):
    message = init.batch_none_warning("batch", "ngspice", (), remote)
    assert message is not None
    assert message.count("klt: warning:") == 1
    assert message.startswith("klt: warning: ")
    assert "options.ngspice_init" in message
    assert "/" not in message


@pytest.mark.parametrize(
    "backend,engine,declared,remote",
    [
        ("batch", "ngspice", ("set wnflag=1",), _single(NONE)),
        ("batch", "ngspice", (), None),
        ("batch", "ngspice", (), {"worker_environment": {}}),
        ("batch", "ngspice", (), _single(MALFORMED)),
        ("batch", "xyce", (), _single(NONE)),
        ("local", "ngspice", (), _single(NONE)),
        ("local-parallel", "ngspice", (), _single(NONE)),
        ("remote", "ngspice", (), _single(NONE)),
        ("batch", "ngspice", (), _single(HOME)),
        ("batch", "ngspice", (), _single(PIN)),
        ("batch", "ngspice", (), _fleet(HOME, PIN)),
        ("batch", "ngspice", (), {"fleet": [], **_single(NONE)}),
        ("batch", "ngspice", (), {"worker_environment": {"ngspice_init": NONE}}),
    ],
    ids=[
        "lines-declared",
        "unobserved",
        "legacy",
        "malformed",
        "xyce",
        "local",
        "local-parallel",
        "ssh",
        "home",
        "thread-pin",
        "fleet-without-none",
        "empty-fleet",
        "no-job-id",
    ],
)
def test_silent_outside_the_condition(backend, engine, declared, remote):
    assert init.batch_none_warning(backend, engine, declared, remote) is None


def test_observe_batch_init_changes_only_the_batch_runner_block(capsys):
    def observe(backend, engine, block, remote):
        run = SimpleNamespace(engine=engine, ngspice_init_lines=())
        return init.observe_batch_init(block, run, backend, remote, {}, None)

    assert observe("batch", "ngspice", RUNNER, _single(NONE)) == {
        **RUNNER,
        "observed": NONE,
    }
    assert capsys.readouterr().err.count("klt: warning:") == 1
    # A disagreeing fleet surfaces nothing, and still warns once for its member.
    assert observe("batch", "ngspice", RUNNER, _fleet(NONE, HOME)) == {
        **RUNNER,
        "observed": None,
    }
    assert capsys.readouterr().err.count("klt: warning:") == 1
    # No `none` anywhere is silent; other backends and Xyce keep the block.
    assert observe("batch", "ngspice", RUNNER, _fleet(HOME, PIN)) == {
        **RUNNER,
        "observed": None,
    }
    assert observe("remote", "ngspice", RUNNER, _single(NONE)) == RUNNER
    assert observe("batch", "xyce", None, _single(NONE)) is None
    assert "klt: warning:" not in capsys.readouterr().err


# Through ``sim.run_sim`` on the fake batch transport.


def _request(tmp_path, *, options=None, hosts=1):
    _write_body(tmp_path)
    (tmp_path / "models.lib").write_text(".lib tt\n.endl tt\n")
    return _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "models": {"lib": "models.lib"},
            "backend": "batch",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "corners": {
                "process": ["tt"],
                "supply_v": {"vdd": [1.8]},
                "temperature_c": list(range(hosts)),
            },
            "options": options or {},
            "batch": {
                "bucket": FAKE_BUCKET,
                "provision_script_path": str(_provision_script(tmp_path)),
                "poll_interval_s": 0.0,
            },
        },
    )


def _single_job(tmp_path, monkeypatch, worker_report):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": worker_report}
    _install_fake_batch_transport(monkeypatch, runner=runner)


def _fleet_run(tmp_path, monkeypatch, observations, *, options=None):
    """A sharded run whose shard ``i`` reports ``observations[i]``: a block,
    ``None`` for a legacy worker that records none."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    def transport(argv, timeout_s):
        upload = uploaded_request_of(argv)
        if upload is not None:
            document, job_id = upload
            points = document.get("_explicit_points")
            index = int(points[0]["temperature_c"]) if points else 0
            block = observations[index]
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(
                    corner_ids=(f"tt_1.800_{index}",),
                    **({"ngspice_init": block} if block is not None else {}),
                )
            }
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    request = _request(tmp_path, options=options, hosts=len(observations))
    return sim.run_sim(str(request), hosts=len(observations))


@pytest.mark.parametrize("block", [NONE, HOME, REQUEST, PIN])
def test_single_job_exposes_the_worker_observation(tmp_path, monkeypatch, block):
    _single_job(tmp_path, monkeypatch, _sim_report(ngspice_init=block))
    report = sim.run_sim(str(_request(tmp_path)))
    env = report["environment"]
    assert env["ngspice_init"] == {**RUNNER, "observed": block}
    assert env["remote"]["worker_environment"]["ngspice_init"] == block


@pytest.mark.parametrize(
    "worker_report",
    [
        _sim_report(),
        _sim_report(ngspice_init=None),
        _sim_report(ngspice_init=MALFORMED),
        _sim_report(ngspice_init={"source": "/home/private/.spiceinit"}),
        _sim_report(ngspice_init=[NONE]),
    ],
    ids=["legacy", "null", "malformed", "path-source", "list"],
)
def test_unobserved_worker_surfaces_nothing_and_borrows_no_client_value(
    tmp_path, monkeypatch, worker_report
):
    home = tmp_path / "client-home-xyz"
    home.mkdir()
    (home / ".spiceinit").write_text("set wnflag=0\n")
    monkeypatch.setenv("HOME", str(home))
    _single_job(tmp_path, monkeypatch, worker_report)
    report = sim.run_sim(str(_request(tmp_path)))
    assert report["environment"]["ngspice_init"] == {**RUNNER, "observed": None}


def test_unobserved_worker_borrows_no_request_lines(tmp_path, monkeypatch):
    lines = ["set wnflag=1"]
    _single_job(tmp_path, monkeypatch, _sim_report())
    report = sim.run_sim(str(_request(tmp_path, options={"ngspice_init": lines})))
    assert report["environment"]["ngspice_init"] == {**RUNNER, "observed": None}


@pytest.mark.parametrize(
    "observations,expected",
    [
        ([NONE, NONE], NONE),
        ([NONE, HOME], None),
        ([HOME, None], None),
        ([NONE, MALFORMED], None),
    ],
    ids=["agree", "differ", "one-unobserved", "one-malformed"],
)
def test_fleet_surfaces_only_what_every_member_reported(
    tmp_path, monkeypatch, observations, expected
):
    report = _fleet_run(tmp_path, monkeypatch, observations)
    assert report["environment"]["ngspice_init"] == {**RUNNER, "observed": expected}
    reported = [
        entry["worker_environment"]["ngspice_init"]
        for entry in report["environment"]["remote"]["fleet"]
    ]
    assert [block is not None for block in reported] == [
        block in (NONE, HOME) for block in observations
    ]


def _warning_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if "klt: warning:" in line]


def test_none_worker_warns_once_without_the_home_path(tmp_path, monkeypatch, capsys):
    home = tmp_path / "client-home-xyz"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _single_job(tmp_path, monkeypatch, _sim_report(ngspice_init=NONE))
    report = sim.run_sim(str(_request(tmp_path)))
    captured = capsys.readouterr()
    assert captured.out == ""
    (warning,) = _warning_lines(captured.err)
    assert warning.startswith("klt: warning: ")
    assert "options.ngspice_init" in warning
    assert str(home) not in captured.err and "client-home-xyz" not in captured.err
    assert report["environment"]["ngspice_init"] == {**RUNNER, "observed": NONE}


def test_fleet_with_one_none_member_warns_once(tmp_path, monkeypatch, capsys):
    _fleet_run(tmp_path, monkeypatch, [HOME, NONE])
    assert len(_warning_lines(capsys.readouterr().err)) == 1


@pytest.mark.parametrize(
    "options,block",
    [
        ({"ngspice_init": ["set wnflag=1"]}, REQUEST),
        ({}, None),
        ({}, MALFORMED),
        ({}, PIN),
        ({}, HOME),
    ],
    ids=["lines-declared", "unobserved", "malformed", "thread-pin", "home"],
)
def test_no_warning_outside_the_condition(
    tmp_path, monkeypatch, capsys, options, block
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {
        "report.json": _sim_report(
            **({"ngspice_init": block} if block is not None else {})
        )
    }
    _install_fake_batch_transport(monkeypatch, runner=runner)
    sim.run_sim(str(_request(tmp_path, options=options)))
    assert _warning_lines(capsys.readouterr().err) == []


def test_cli_warning_leaves_stdout_and_exit_code_unchanged(
    tmp_path, monkeypatch, capsys
):
    from klayout_tools.cli import main

    outcomes = {}
    for name, block in (("none", NONE), ("home", HOME)):
        workdir = tmp_path / name
        workdir.mkdir()
        runner = _FakeRunner()
        runner.default = fake_completed(_status("done"))
        runner.outputs = {"report.json": _sim_report(ngspice_init=block)}
        _install_fake_batch_transport(monkeypatch, runner=runner)
        code = main(["sim", str(_request(workdir)), "--format", "json"])
        captured = capsys.readouterr()
        report = json.loads(captured.out)  # stdout is one parseable document
        outcomes[name] = (
            code,
            report["status"],
            [corner["status"] for corner in report["corners"]],
            len(_warning_lines(captured.err)),
        )
    assert outcomes["none"][:3] == outcomes["home"][:3]
    assert outcomes["none"][3] == 1 and outcomes["home"][3] == 0
