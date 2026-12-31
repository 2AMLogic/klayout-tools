"""Issue #12336: the gates in front of a deck reducer -- operator approval,
runner capability and request shape.

The fixtures and the fake fleet, which runs the generated job command under
``bash``, are :mod:`test_sim_decks_reduce`'s. No test calls ``aws``, touches
S3 or makes a network call.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import sim, sim_set
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from test_sim_decks import (
    _FakeFleet,
    _publish_runner,
    install_fake_batch,
    run_local,
    write_request,
)
from test_sim_decks_reduce import (
    _DONE,
    _approve,
    _request,
    _setup,  # noqa: F401 - the autouse fixture applies to this module too
    _submit,
    _unit,
)

_FEATURE = "decks[].reduce"


# --------------------------------------------------------------------------- #
# Approval
# --------------------------------------------------------------------------- #


def _refused(tmp_path, monkeypatch, request, backend="batch", **kwargs) -> SimError:
    fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    write_request(tmp_path, request)
    with pytest.raises(SimError) as raised:
        sim.run_sim(
            str(tmp_path / "request.json"),
            backend=backend,
            artifacts_dir=str(tmp_path / "out"),
            **kwargs,
        )
    assert fleet.spec is None
    assert not (tmp_path / "out" / "a").exists()
    return raised.value


@pytest.mark.parametrize("backend", ["batch", "local", "local-parallel"])
def test_a_reducer_without_approvals_is_refused(tmp_path, monkeypatch, backend):
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok"))
    error = _refused(tmp_path, monkeypatch, request, backend)
    assert error.code == "command_approvals_missing"


@pytest.mark.parametrize(
    ("argv", "bound"),
    [
        (["python3", "reduce.py", "other"], None),
        (["python3", "reduce.py", "ok"], {"reduce.py": "sha256:" + "0" * 64}),
        (["python3", "reduce.py", "ok"], {}),
        (["python3", "reduce.py", "ok"], {"extra.spice": "extra.spice"}),
    ],
    ids=["other-arguments", "other-bytes", "nothing-bound", "reducer-unbound"],
)
def test_an_approval_that_does_not_cover_the_reducer_is_refused(
    tmp_path, monkeypatch, argv, bound
):
    unit = _unit(tmp_path, "a", 300, "ok")
    unit["reduce"]["argv"] = argv
    unit["inputs"].append("extra.spice")
    request = _request(tmp_path, unit)  # writes extra.spice
    if bound and "extra.spice" in bound:
        data = (tmp_path / "extra.spice").read_bytes()
        bound = {"extra.spice": "sha256:" + hashlib.sha256(data).hexdigest()}
    approvals = _approve(tmp_path, "ok", bound=bound)

    error = _refused(tmp_path, monkeypatch, request, command_approvals=approvals)

    assert error.code == "command_not_approved"
    assert "'a'" in str(error)


@pytest.mark.parametrize(
    "argv",
    [
        ["python3", "written_by_the_deck.py"],
        ["python3", "-c", "pass"],
        ["python3", "-m", "reduce"],
        ["python3", "-I"],
        ["python3"],
    ],
    ids=["unstaged", "inline", "module", "options-only", "bare"],
)
def test_an_approval_that_pins_data_alone_approves_no_reducer(
    tmp_path, monkeypatch, argv
):
    unit = _unit(tmp_path, "a", 300, "ok")
    unit["reduce"]["argv"] = argv
    unit["inputs"].append("extra.spice")
    request = _request(tmp_path, unit)  # writes extra.spice
    digest = hashlib.sha256((tmp_path / "extra.spice").read_bytes()).hexdigest()
    entry = {
        "id": "data-only",
        "interpreter": "python3",
        "allowed_arguments": [argv[1:]],
        "bound_inputs": {"extra.spice": f"sha256:{digest}"},
    }
    approvals = tmp_path / "approvals.json"
    approvals.write_text(
        json.dumps({"schema_version": 1, "approvals": [entry]}), encoding="utf-8"
    )

    error = _refused(tmp_path, monkeypatch, request, command_approvals=str(approvals))

    assert error.code == "command_not_approved"


def test_interpreter_options_may_precede_the_approved_reducer(tmp_path):
    unit = _unit(tmp_path, "a", 300, "ok")
    unit["reduce"]["argv"] = ["python3", "-I", "./reduce.py", "ok"]
    request = _request(tmp_path, unit, backend="local")
    approvals = _approve(tmp_path, "ok")
    document = json.loads(Path(approvals).read_text())
    document["approvals"][0]["allowed_arguments"] = [["-I", "./reduce.py", "ok"]]
    Path(approvals).write_text(json.dumps(document), encoding="utf-8")
    write_request(tmp_path, request)

    report = sim.run_sim(
        str(tmp_path / "request.json"),
        artifacts_dir=str(tmp_path / "out"),
        command_approvals=approvals,
    )

    assert report["status"] == "pass", report["units"]


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_batch_set_preflight_applies_the_reducer_gate(tmp_path, monkeypatch, dry_run):
    path = str(
        write_request(tmp_path, _request(tmp_path, _unit(tmp_path, "a", 300, "ok")))
    )
    fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))

    with pytest.raises(SimError, match="command_approvals_missing") as raised:
        sim_set.run_sim_set([path], dry_run=dry_run, outdir=str(tmp_path / "set"))
    assert raised.value.code == "batch_set_preflight_failed"
    assert fleet.spec is None

    if dry_run:  # the same set passes once the environment approves it
        monkeypatch.setenv("KLT_SIM_COMMAND_APPROVALS", _approve(tmp_path, "ok"))
        report = sim_set.run_sim_set([path], dry_run=True)
        assert [r["status"] for r in report["requests"]] == ["dry_run"]


def test_batch_set_refuses_the_approvals_flag_it_would_drop(tmp_path, capsys):
    code = main(
        [
            "sim",
            "--batch-set",
            str(tmp_path / "a.json"),
            str(tmp_path / "b.json"),
            "--command-approvals",
            str(tmp_path / "approvals.json"),
            "--format",
            "json",
        ]
    )

    assert code != 0
    captured = capsys.readouterr()
    assert "cannot be combined with --command-approvals" in (
        captured.out + captured.err
    )


def test_remote_backend_and_stray_approvals_are_refused(tmp_path, monkeypatch):
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok"))
    approvals = _approve(tmp_path, "ok")
    request["remote"] = {}
    error = _refused(
        tmp_path, monkeypatch, request, "remote", command_approvals=approvals
    )
    assert "not 'remote'" in str(error)

    del request["remote"], request["decks"][0]["reduce"]
    error = _refused(tmp_path, monkeypatch, request, command_approvals=approvals)
    assert "--command-approvals" in str(error)


def test_every_job_of_a_split_submit_ships_the_approval(tmp_path, monkeypatch):
    request = _request(
        tmp_path, _unit(tmp_path, "a", 300, "ok"), _unit(tmp_path, "b", 700, "ok")
    )
    request["batch"]["max_units_per_job"] = 1
    write_request(tmp_path, request)
    fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))

    sim.run_sim(
        str(tmp_path / "request.json"),
        backend="batch",
        submit_only=True,
        artifacts_dir=str(tmp_path / "out"),
        command_approvals=_approve(tmp_path, "ok"),
    )

    assert len(fleet.specs) == 2
    for spec in fleet.specs.values():
        assert "--command-approvals" in spec.cmd
        assert "reducer-approvals.json" in {item.name for item in spec.inputs}


# --------------------------------------------------------------------------- #
# Runner capability
# --------------------------------------------------------------------------- #

#: A runner of the client's own version that ignores ``reduce``: its dry run
#: accepts the probe, and any real run would leave a marker.
_OLD_KLT = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "klt {version}"; exit 0; fi
for arg in "$@"; do
    if [ "$arg" = "--dry-run" ]; then echo '{{"status": "valid"}}'; exit 0; fi
done
if [ "$1 $2" = "sim --help" ]; then exit 0; fi
: > "{marker}"
"""


@pytest.mark.parametrize("check", ["enforce", "warn"])
def test_a_runner_without_the_capability_fails_clearly(tmp_path, monkeypatch, check):
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok"))
    request["batch"]["runner_version_check"] = check
    marker = tmp_path / "ran-without-reduction"
    klt = _OLD_KLT.format(version=sb._provenance.klt_version(), marker=marker)

    fleet, report = _submit(
        tmp_path,
        monkeypatch,
        request,
        klt=klt,
        command_approvals=_approve(tmp_path, "ok"),
    )

    assert fleet.returncode == 87, fleet.stderr
    assert not marker.exists()
    diagnostic = report["units"][0]["diagnostics"][0]
    assert diagnostic["runner_code"] == "batch_runner_feature_unsupported"
    assert _FEATURE in diagnostic["message"]
    assert report["status"] == "error"


def test_a_published_runner_predating_the_feature_is_refused_before_submit(
    tmp_path, monkeypatch
):
    _publish_runner(monkeypatch, "0.10.16")
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: "0.10.17")
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok"))
    request["batch"]["runner_version_check"] = "warn"

    error = _refused(
        tmp_path, monkeypatch, request, command_approvals=_approve(tmp_path, "ok")
    )

    assert error.code == "batch_runner_feature_unsupported"
    assert _FEATURE in str(error)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"reduce": {"argv": []}}, "argv must be a non-empty list"),
        ({"reduce": {"argv": "python3 reduce.py"}}, "argv must be a non-empty list"),
        ({"reduce": {"argv": ["x"], "shell": True}}, "must be an object with 'argv'"),
        ({"reduce": {"argv": ["x"], "timeout_s": 0}}, "positive number of seconds"),
        ({"outputs": []}, "needs at least one entry in the deck's 'outputs'"),
        ({"outputs": ["reducer_stdout.bin"]}, "reserved for the reducer's stream"),
    ],
)
def test_malformed_reducers_are_refused(tmp_path, change, message):
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok") | change)
    request["backend"] = "local"
    with pytest.raises(SimError, match=message):
        run_local(tmp_path, request)
