"""Issue #10544: a runner-resolved `.include` carries the runner's own digest,
so an off-host report can say which include bytes the runner read.

The executing host records `runner_sha256` beside the `sha256: null` of a
directive it resolved itself (`test_sim_include_digest_host.py`). These tests
cover the batch client's half --

* the lift into `environment.remote.runner_netlist_closure`,
* the join onto the top-level closure, only when every shard agrees --

and the things that must not move: `sha256` stays `null`, the submitting host
never supplies the digest, an unknown digest never fails a run, and
`klt sim --check` reads a report with the key exactly as one without it.
"""

from __future__ import annotations

import json

import pytest

from helpers.sim_include_digest import (
    _SHA_A,
    _SHA_B,
    _TARGET,
    _include_body,
    _sha,
    _target,
)
from helpers.sim_include_digest import pdk as pdk
from helpers.sim_report_check import _edit_report, _worker_stamped, _write
from helpers.sim_report_check import tree as tree
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_features as sbf
from klayout_tools import sim_include_digest as sid
from klayout_tools.cli import main
from klayout_tools.cli.sim_cmd import _exit_code_for
from klayout_tools.sim_batch_receipt import (
    COLLECTED_NETLIST_MISMATCH,
    check_collected_netlist,
    runner_netlist_closure,
)
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_report_check import check_sim_report
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_request,
    uploaded_request_of,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


# --- the lift: runner_netlist_closure[].runner_sha256 ------------------------


def _inner(*entries, **environment):
    """A collected inner report whose `environment.netlist_closure` is `entries`."""
    return {"environment": {"netlist_closure": list(entries), **environment}}


def test_lift_carries_the_runner_s_digest_beside_a_null_sha256():
    lifted = runner_netlist_closure(
        _inner({"sha256": _SHA_A}, _target(runner_sha256=_SHA_B.upper()))
    )
    assert lifted == [{"sha256": _SHA_A}, _target(runner_sha256=_SHA_B)]


@pytest.mark.parametrize(
    "entry",
    [
        _target(),  # a runner that predates the key
        _target(runner_sha256=None),
        _target(runner_sha256="not-a-sha256"),
        _target(runner_sha256=["a" * 64]),
    ],
    ids=["older-runner", "null", "malformed", "wrong-type"],
)
def test_lift_is_null_when_the_runner_reports_no_usable_digest(entry):
    assert runner_netlist_closure(_inner(entry)) == [_target(runner_sha256=None)]


def test_lift_never_promotes_the_digest_into_sha256():
    """`sha256` is what the staged-input comparison collects. A runner that
    wrote a digest there for a directive must not have it compared."""
    lifted = runner_netlist_closure(
        _inner(_target(sha256=_SHA_A, runner_sha256=_SHA_B))
    )
    assert lifted == [_target(runner_sha256=_SHA_B)]


def test_lift_drops_the_digest_of_a_target_that_bounding_changed():
    """A shortened or sanitised target no longer names the directive the
    runner hashed."""
    long_target = "$PDK_ROOT/" + "a" * 300
    lifted = runner_netlist_closure(
        _inner(
            _target(long_target, runner_sha256=_SHA_A),
            _target("$PDK_ROOT/a\x00.spice", runner_sha256=_SHA_A),
            _target(None, runner_sha256=_SHA_A),
        )
    )
    assert lifted == [
        _target(long_target[:300], runner_sha256=None),
        _target("$PDK_ROOT/a?.spice", runner_sha256=None),
        _target(None, runner_sha256=None),
    ]


@pytest.mark.parametrize("runner_sha256", [_SHA_B, None], ids=["digest", "older"])
def test_collected_report_with_the_digest_raises_no_netlist_mismatch(runner_sha256):
    """The digest is not a staged input, so it takes no part in the closure
    comparison: the same report verifies, by the worker, with or without it."""
    entry = _target() if runner_sha256 is None else _target(runner_sha256=_SHA_B)
    report = _inner({"sha256": _SHA_A}, entry, netlist_sha256=_SHA_A)

    evidence = check_collected_netlist("job-1", report, lambda: (_SHA_A, []))

    assert evidence == {
        "runner_netlist_closure": [
            {"sha256": _SHA_A},
            _target(runner_sha256=runner_sha256),
        ],
        "netlist_closure_verified_by": "worker",
    }


def test_collected_report_still_refuses_a_changed_staged_input():
    report = _inner(
        {"sha256": _SHA_A}, _target(runner_sha256=_SHA_B), netlist_sha256=_SHA_A
    )
    with pytest.raises(SimError) as excinfo:
        check_collected_netlist("job-1", report, lambda: (_SHA_B, []))
    assert excinfo.value.code == COLLECTED_NETLIST_MISMATCH


# --- the join: environment.netlist_closure[].runner_sha256 -------------------


def _job(*digests, target=_TARGET):
    """One job's `environment.remote` block reporting `digests` for `target`."""
    return {
        "runner_netlist_closure": [
            {"sha256": _SHA_A},
            *(_target(target, runner_sha256=digest) for digest in digests),
        ]
    }


def _join(remote, *, backend="batch", entries=None):
    entries = [{"sha256": _SHA_A}, _target()] if entries is None else entries
    sid.attach_runner_include_digests(
        {"netlist_closure": entries, "remote": remote}, backend
    )
    return [entry.get("runner_sha256") for entry in entries if "target" in entry]


def test_join_gives_a_single_job_s_digest_to_the_entry():
    entries = [{"path": "top.spice", "scope": "repo", "sha256": _SHA_A}, _target()]

    assert _join(_job(_SHA_B), entries=entries) == [_SHA_B]

    # Additive: the hashed entry gains nothing and the directive entry keeps
    # the `null`/reason its three readers key off.
    assert entries == [
        {"path": "top.spice", "scope": "repo", "sha256": _SHA_A},
        _target(runner_sha256=_SHA_B),
    ]


def test_join_reports_null_rather_than_guessing_a_digest():
    # A runner that predates the key, and one that could not read the file.
    assert _join({"runner_netlist_closure": [_target()]}) == [None]
    assert _join(_job(None)) == [None]
    # No closure lifted at all (error envelope, failed job), or no remote.
    assert _join({"runner_netlist_closure": None}) == [None]
    assert _join({}) == [None]
    assert _join(None) == [None]
    # The runner reported a digest for some *other* target.
    assert _join(_job(_SHA_B, target="$PDK_ROOT/other.spice")) == [None]
    # A stored block whose value is not a digest.
    assert _join(_job("not-a-sha256")) == [None]
    assert _join(_job(["a" * 64])) == [None]


def test_join_is_by_target_string_and_needs_every_occurrence_to_agree():
    """A deck may name one target from several files. One runner expands each
    to the same file, so differing digests mean it changed under the job."""
    twice = [_target(), _target()]
    assert _join(_job(_SHA_B, _SHA_B), entries=twice) == [_SHA_B, _SHA_B]
    assert _join(_job(_SHA_B, _SHA_A), entries=[_target()]) == [None]
    assert _join(_job(_SHA_B, None), entries=[_target()]) == [None]


def test_join_uses_fleet_consensus_and_nulls_on_disagreement():
    """A sharded run reports per member. Every shard ran the same deck, so
    they must agree; a disagreeing, lost or field-less shard is unknown."""

    def run(members):
        return _join({"fleet": members})

    assert run([_job(_SHA_B), _job(_SHA_B)]) == [_SHA_B]
    assert run([_job(_SHA_B), _job(_SHA_A)]) == [None]
    assert run([_job(_SHA_B), _job(None)]) == [None]
    assert run([_job(_SHA_B), {"runner_netlist_closure": [_target()]}]) == [None]
    assert run([_job(_SHA_B), {"runner_netlist_closure": None}]) == [None]
    assert run([_job(_SHA_B), {}]) == [None]
    assert run([_job(_SHA_B), None]) == [None]
    assert run([]) == [None]


def test_join_decides_each_entry_on_its_own():
    """One include the shards disagree on does not blank the others."""
    other = "$PDK_ROOT/variant/models/other.spice"

    def member(design_digest):
        return {
            "runner_netlist_closure": [
                _target(runner_sha256=design_digest),
                _target(other, runner_sha256=_SHA_A),
            ]
        }

    entries = [_target(), _target(other)]
    assert _join({"fleet": [member(_SHA_A), member(_SHA_B)]}, entries=entries) == [
        None,
        _SHA_A,
    ]


@pytest.mark.parametrize("backend", ["remote", "local", "local-parallel"])
def test_join_is_a_no_op_off_the_batch_backend(backend):
    """SSH `remote` lifts no runner closure, and a local run's digest is the
    one this host computed: neither is overwritten from `environment.remote`."""
    entries = [_target(runner_sha256=_SHA_A)]
    assert _join(_job(_SHA_B), backend=backend, entries=entries) == [_SHA_A]


def test_join_passes_over_malformed_closure_values():
    environment = {"netlist_closure_error": "boom", "remote": _job(_SHA_B)}
    sid.attach_runner_include_digests(environment, "batch")
    assert environment == {"netlist_closure_error": "boom", "remote": _job(_SHA_B)}

    entries = ["not-a-dict", _target(7), _target()]
    assert _join(_job(_SHA_B), entries=entries) == [None, _SHA_B]
    assert entries[0] == "not-a-dict"


def test_finalize_batch_remote_performs_the_join():
    """`sim.apply_engine_host` calls one finaliser, so the join must come out
    of it beside the OSDI digests (#5562) and the roll-ups (#5522)."""
    entries = [_target()]
    environment = {"netlist_closure": entries, "remote": _job(_SHA_B)}

    sbf.finalize_batch_remote(environment, "batch")

    assert entries == [_target(runner_sha256=_SHA_B)]


# --- klt sim --check reads the report exactly as before ----------------------


@pytest.mark.parametrize(
    ("worker", "expected"),
    [
        ({"worker_environment": _worker_stamped()}, ("match", "intact", 0)),
        (None, ("drifted", "indeterminate", 3)),
    ],
    ids=["accepted-on-worker-stamp", "no-stamp"],
)
def test_check_is_unchanged_by_the_digest(tree, worker, expected, capsys):
    """`--check` rests such an include on the PDK stamp and does not compare
    the recorded digest: status, diagnosis and exit code match the same
    report without the key."""
    tmp, top, inc = tree
    results = []
    for extra in ({}, {"runner_sha256": _SHA_B}, {"runner_sha256": None}):
        report = _write(
            tmp, top, inc, netlist_identity=None, netlist_identity_error="boom"
        )
        _edit_report(
            report,
            lambda env, extra=extra: (
                env["netlist_closure"].append(_target("$PDK_ROOT/x.lib", **extra)),
                env.update({} if worker is None else {"remote": worker}),
            ),
        )
        result = check_sim_report(report)
        exit_code = main(["sim", "--check", report, "--format", "json"])
        capsys.readouterr()
        results.append((result, exit_code))

    (plain, plain_exit), *with_key = results
    assert (plain["status"], plain["diagnosis"], plain_exit) == expected
    for result, exit_code in with_key:
        assert result == plain
        assert exit_code == plain_exit


# --- end to end: a batch run through the fake fleet ---------------------------


def _batch_report(pdk, tmp_path, monkeypatch, runner_entry, **run_kwargs):
    """A batch run of a deck with one `$PDK_ROOT` include, whose every job's
    runner reports `runner_entry` for it."""
    tmp_path.mkdir(exist_ok=True)
    deck_sha = _include_body(tmp_path)
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.default = fake_completed(_status("done"))

    def runner_report(corner_ids):
        return _sim_report(
            corner_ids,
            netlist_sha256=deck_sha,
            netlist_closure=[
                {"path": "netlist.cir", "scope": "external", "sha256": deck_sha},
                runner_entry,
            ],
        )

    def register_shard_report(argv, timeout_s):
        uploaded = uploaded_request_of(argv)
        if uploaded is not None:
            request, job_id = uploaded
            if "_explicit_points" in request:
                points = sim._corner_points_from_wire(request["_explicit_points"])
            else:
                points = sim.expand_corners(request["corners"], [])
            runner.outputs_by_job[job_id] = {
                "report.json": runner_report([point.corner_id for point in points])
            }
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", register_shard_report)
    (tmp_path / "models.lib").write_text(".lib tt\n.endl tt\n")
    request = _batch_request(
        tmp_path,
        models={"lib": "models.lib"},
        corners={
            "process": ["tt"],
            "supply_v": {"vdd": [1.8]},
            "temperature_c": [27, 85],
        },
    )
    path = _write_request(tmp_path, request)
    return sim.run_sim(
        str(path), artifacts_dir=str(tmp_path / "artifacts"), **run_kwargs
    )


@pytest.mark.parametrize("hosts", [1, 2], ids=["single-job", "sharded"])
def test_batch_report_carries_the_runner_s_digest_not_the_submitter_s(
    pdk, tmp_path, monkeypatch, hosts
):
    """The submitter has a file at the same `$PDK_ROOT` path with other bytes.
    The report records the runner's digest per job and at the top level, and
    never this host's."""
    _, design = pdk
    client_digest = _sha(design.read_bytes())
    assert client_digest != _SHA_B

    report = _batch_report(
        pdk, tmp_path, monkeypatch, _target(runner_sha256=_SHA_B), hosts=hosts
    )

    environment = report["environment"]
    assert environment["netlist_closure"][1] == _target(runner_sha256=_SHA_B)
    remote = environment["remote"]
    jobs = remote["fleet"] if hosts == 2 else [remote]
    assert len(jobs) == hosts
    for job in jobs:
        assert job["runner_netlist_closure"][1] == _target(runner_sha256=_SHA_B)
        assert job["netlist_closure_verified_by"] == "worker"
    assert client_digest not in json.dumps(report)


def test_batch_report_from_an_older_runner_is_null_and_otherwise_unchanged(
    pdk, tmp_path, monkeypatch
):
    """A runner that reports no digest yields `null`; the run's status, exit
    code and diagnostics are those of a runner that reports one."""
    with_digest = _batch_report(
        pdk, tmp_path / "new", monkeypatch, _target(runner_sha256=_SHA_B)
    )
    older = _batch_report(pdk, tmp_path / "old", monkeypatch, _target())

    assert older["environment"]["netlist_closure"][1] == _target(runner_sha256=None)
    remote = older["environment"]["remote"]
    assert remote["runner_netlist_closure"][1] == _target(runner_sha256=None)
    assert remote["netlist_closure_verified_by"] == "worker"
    for key in ("status", "passed", "failed", "errored", "diagnostics"):
        assert older.get(key) == with_digest.get(key)
    # The fixture grades no measurement, so both runs are `not_checked`.
    assert older["status"] == "not_checked"
    assert _exit_code_for(older, False) == _exit_code_for(with_digest, False)
    assert [corner["status"] for corner in older["corners"]] == ["pass", "pass"]
    assert [corner["diagnostics"] for corner in older["corners"]] == [[], []]
