"""Sibling ``klt sim`` requests in one directory share the default artifacts
directory (issue #11323).

Every request without ``-o`` keeps its artifacts in ``<request dir>/.klt/sim``,
and a run owns that directory for its whole lifetime (issue #2770). A second
``--submit-only`` from the same directory is therefore refused with
``outdir_locked`` while the first still owns it, through a capacity wait
included. The default stays where it is -- ``--resume`` and ``--attach`` find
a run's checkpoint, receipt and shard map there -- so the refusal names the
remedy: a distinct ``-o`` per request. The owner is a real second process
(``test_output_lock.Holder``) and the batch transport is the fake from
``test_sim_batch``; nothing here reaches ``aws``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import test_sim_decks as deck_suite
from klayout_tools import output_lock, sim, sim_batch, sim_outdir
from klayout_tools.cli import main
from klayout_tools.output_lock import OutputDirLockedError
from test_output_lock import (
    _PNR_REQUEST,
    Holder,
    _deck_request_path,
    _lock_registry,  # noqa: F401  (autouse pytest fixture)
)
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
)
from test_sim_commands import _approvals
from test_sim_commands import _request as _commands_request
from test_sim_decks_batch_split import _MultiFleet
from test_sim_decks_batch_split import _request as _split_deck_request
from test_sta_output_lock import _in_session

pytestmark = pytest.mark.skipif(
    output_lock.fcntl is None, reason="output-directory locking needs fcntl.flock"
)

_ADVICE = sim_outdir.SHARED_DEFAULT_HINT
_PLAIN = "wait for it to finish and retry"


@pytest.fixture
def holder_factory():
    """A real second process owning a directory until released; every
    holder still alive is killed on teardown."""
    holders: list[Holder] = []

    def make(path: Path) -> Holder:
        holders.append(Holder(path))
        return holders[-1]

    yield make
    for held in holders:
        if held.proc.poll() is None:
            held.kill()


def _sibling(tmp_path: Path, monkeypatch, runner: _FakeRunner, stem: str) -> Path:
    """``<stem>.json``: a one-corner batch request beside its netlist body."""
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = tmp_path / f"{stem}.json"
    path.write_text(json.dumps(_batch_request(tmp_path)))
    return path


def _refusal(fn) -> OutputDirLockedError:
    with pytest.raises(OutputDirLockedError) as info:
        fn()
    return info.value


def _reported(capsys, command: str, fmt: str) -> str:
    """The one error line of a refused ``klt <command>`` invocation."""
    captured = capsys.readouterr()
    assert captured.out == ""
    if fmt == "json":
        error = json.loads(captured.err)["error"]
        assert error["code"] == "outdir_locked" and error["command"] == command
        return error["message"]
    prefix = f"klt {command}: "
    assert captured.err.startswith(prefix) and captured.err.count("\n") == 1
    return captured.err.removeprefix(prefix).rstrip("\n")


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_submit_only_on_the_shared_default_is_refused_with_the_remedy(
    tmp_path, monkeypatch, holder_factory, capsys, fmt
):
    """The report: two sibling requests, neither with ``-o``; the second
    submit is refused while the first owns ``<dir>/.klt/sim``."""
    runner = _FakeRunner()
    path = _sibling(tmp_path, monkeypatch, runner, "b")
    shared = tmp_path / ".klt" / "sim"
    holder = holder_factory(shared)

    code = main(
        ["sim", str(path), "--backend", "batch", "--submit-only", "--format", fmt]
    )

    assert code == 1
    message = _reported(capsys, "sim", fmt)
    assert message.endswith(f"; {_PLAIN}, or {_ADVICE}")
    assert f"'{os.path.realpath(shared)}'" in message
    assert str(holder.proc.pid) in message
    # Refused before the first S3 write, and nothing was created under the root.
    assert runner.calls == [] and not (tmp_path / ".klt").exists()


def test_library_submit_only_refusal_carries_the_remedy(
    tmp_path, monkeypatch, holder_factory
):
    runner = _FakeRunner()
    path = _sibling(tmp_path, monkeypatch, runner, "b")
    holder_factory(tmp_path / ".klt" / "sim")

    err = _refusal(lambda: sim.run_sim(str(path), submit_only=True))

    assert err.code == "outdir_locked" and err.relation == "same"
    assert err.hint == _ADVICE and str(err).endswith(f", or {_ADVICE}")
    assert runner.calls == []


def test_a_distinct_outdir_per_request_submits_and_records_apart(
    tmp_path, monkeypatch, holder_factory
):
    """The remedy works: a sibling on its own ``-o`` is submitted while the
    default is owned, and each request keeps its own ``batch-receipt.json``."""
    runner = _FakeRunner()
    first = _sibling(tmp_path, monkeypatch, runner, "a")
    second = _sibling(tmp_path, monkeypatch, runner, "b")
    holder = holder_factory(tmp_path / ".klt" / "sim")

    submitted = sim.run_sim(
        str(second), submit_only=True, artifacts_dir=str(tmp_path / "out" / "b")
    )

    assert submitted["status"] == "submitted"
    receipt_b = tmp_path / "out" / "b" / "batch-receipt.json"
    assert json.loads(receipt_b.read_text())["job_id"] == submitted["job_id"]
    assert runner.argvs_matching("launch")
    assert not (tmp_path / ".klt").exists()

    holder.release()
    other = sim.run_sim(
        str(first), submit_only=True, artifacts_dir=str(tmp_path / "out" / "a")
    )
    receipt_a = tmp_path / "out" / "a" / "batch-receipt.json"
    assert json.loads(receipt_a.read_text())["job_id"] == other["job_id"]
    assert other["job_id"] != submitted["job_id"]


def test_a_chosen_outdir_keeps_the_plain_refusal(tmp_path, monkeypatch, holder_factory):
    runner = _FakeRunner()
    path = _sibling(tmp_path, monkeypatch, runner, "b")
    chosen = tmp_path / "chosen"
    holder_factory(chosen)

    err = _refusal(
        lambda: sim.run_sim(str(path), submit_only=True, artifacts_dir=str(chosen))
    )

    assert err.hint is None and str(err).endswith(f"; {_PLAIN}")
    assert _ADVICE not in str(err) and runner.calls == []


@pytest.mark.parametrize("owner", ["ancestor", "descendant"])
def test_an_ancestor_or_descendant_owner_gets_no_outdir_advice(
    tmp_path, monkeypatch, holder_factory, owner
):
    """The advice explains the directory itself being shared. A run owning a
    directory around or under it is contending in another way, so the
    message stays the plain one."""
    runner = _FakeRunner()
    path = _sibling(tmp_path, monkeypatch, runner, "b")
    held = tmp_path if owner == "ancestor" else tmp_path / ".klt" / "sim" / "a"
    held.mkdir(parents=True, exist_ok=True)
    holder_factory(held)

    err = _refusal(lambda: sim.run_sim(str(path), submit_only=True))

    assert err.relation == owner and err.hint is None
    assert str(err).endswith(f"; {_PLAIN}") and runner.calls == []


def test_a_refused_plot_dir_names_no_outdir_remedy(
    tmp_path, monkeypatch, holder_factory
):
    """Longer than the artifacts root, so that root is owned first and the
    refusal is the plot directory's own."""
    runner = _FakeRunner()
    path = _sibling(tmp_path, monkeypatch, runner, "b")
    plots = tmp_path / "waveform-plots"
    holder_factory(plots)

    err = _refusal(lambda: sim.run_sim(str(path), plot_dir=str(plots)))

    assert err.directory == os.path.realpath(plots) and err.hint is None
    assert str(err).endswith(f"; {_PLAIN}") and runner.calls == []


def test_a_deck_list_on_the_shared_default_is_refused_with_the_remedy(
    tmp_path, holder_factory
):
    request = _deck_request_path(tmp_path)
    holder_factory(tmp_path / ".klt" / "sim")

    err = _refusal(lambda: sim.run_sim(str(request)))

    assert str(err).endswith(f"; {_PLAIN}, or {_ADVICE}")


def test_a_command_list_on_the_shared_default_is_refused_with_the_remedy(
    tmp_path, holder_factory
):
    request = _commands_request(tmp_path)
    approvals = _approvals(tmp_path)
    holder_factory(tmp_path / ".klt" / "sim")

    err = _refusal(
        lambda: sim.run_sim(request, backend="local", command_approvals=approvals)
    )

    assert str(err).endswith(f"; {_PLAIN}, or {sim_outdir.COMMANDS_HINT}")
    assert "--attach" not in str(err) and not (tmp_path / ".klt").exists()
    with pytest.raises(sim.SimError, match="--attach does not apply"):
        sim.run_sim(request, backend="local", attach_job_id="job")


@pytest.mark.parametrize("max_units", [2, 5], ids=["split", "unsplit"])
def test_a_deck_submit_on_the_shared_default_is_refused_with_the_remedy(
    tmp_path, monkeypatch, holder_factory, capsys, max_units
):
    """A deck ``--submit-only`` takes its lock in the submit itself, whether
    or not ``--max-units-per-job`` splits the five decks."""
    calls = deck_suite.TestBatchAsync.install(monkeypatch, _MultiFleet())
    path = deck_suite.write_request(tmp_path, _split_deck_request(tmp_path))
    holder_factory(tmp_path / ".klt" / "sim")
    argv = ["sim", str(path), "--backend", "batch", "--submit-only"]
    argv += ["--max-units-per-job", str(max_units), "--format", "json"]

    assert main(argv) == 1
    message = _reported(capsys, "sim", "json")

    assert message.endswith(f"; {_PLAIN}, or {_ADVICE}")
    assert calls == [] and not (tmp_path / ".klt").exists()


def test_a_deck_submit_on_a_chosen_outdir_keeps_the_plain_refusal(
    tmp_path, monkeypatch, holder_factory
):
    calls = deck_suite.TestBatchAsync.install(monkeypatch, _MultiFleet())
    path = deck_suite.write_request(tmp_path, _split_deck_request(tmp_path))
    holder_factory(tmp_path / "chosen")

    err = _refusal(
        lambda: sim.run_sim(
            str(path),
            backend="batch",
            submit_only=True,
            artifacts_dir=str(tmp_path / "chosen"),
        )
    )

    assert err.hint is None and str(err).endswith(f"; {_PLAIN}") and calls == []


@pytest.mark.parametrize("map_dir", [".klt/sim", ".klt/sim/member", "out/a"])
def test_a_deck_attach_is_only_told_to_wait(
    tmp_path, monkeypatch, holder_factory, map_dir
):
    """An attach collects work already submitted. A map kept in or under the
    shared default stays owned whatever ``-o`` says, so none is offered."""
    calls = deck_suite.TestBatchAsync.install(monkeypatch, _MultiFleet())
    path = deck_suite.write_request(tmp_path, _split_deck_request(tmp_path))
    holder_factory(tmp_path / ".klt" / "sim")
    manifest = tmp_path / map_dir / sim_batch.BATCH_SHARDS_FILENAME
    attach = {"backend": "batch", "attach_job_id": str(manifest)}

    err = _refusal(lambda: sim.run_sim(str(path), **attach))

    assert err.hint is None and str(err).endswith(f"; {_PLAIN}")
    if map_dir == ".klt/sim/member":
        # Why: moving -o leaves the map's own directory under the owner.
        moved = str(tmp_path / "out" / "b")
        again = _refusal(lambda: sim.run_sim(str(path), artifacts_dir=moved, **attach))
        assert again.relation == "ancestor" and again.hint is None
    assert calls == []


@pytest.mark.parametrize(
    "form", ["--resume", "options.resume", "job id attach", "shard map attach"]
)
def test_continuing_a_corner_job_is_only_told_to_wait(
    tmp_path, monkeypatch, holder_factory, form
):
    """A new ``-o`` has no checkpoint, receipt or shard map, so a resume
    there would launch the submitted work a second time."""
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    corners = {"supply_v": {"vdd": [1.8]}, "temperature_c": [-40, 125]}
    request = _batch_request(tmp_path, corners=corners)
    path = tmp_path / "b.json"
    path.write_text(json.dumps(request))
    sim.run_sim(str(path), backend="batch", submit_only=True, hosts=2)
    shard_map = tmp_path / ".klt" / "sim" / sim_batch.BATCH_SHARDS_FILENAME
    assert shard_map.is_file()
    submitted = len(runner.calls)
    holder_factory(tmp_path / ".klt" / "sim")

    again: dict = {"backend": "batch"}
    if form == "--resume":
        again |= {"resume": True, "hosts": 2}
    elif form == "options.resume":
        request.setdefault("options", {})["resume"] = True
        path.write_text(json.dumps(request))
        again |= {"hosts": 2}
    else:
        again["attach_job_id"] = "job" if form == "job id attach" else str(shard_map)
    err = _refusal(lambda: sim.run_sim(str(path), **again))

    assert err.relation == "same" and err.hint is None
    assert str(err).endswith(f"; {_PLAIN}") and len(runner.calls) == submitted


@pytest.mark.parametrize("form", ["--resume", "options.resume"])
def test_resuming_a_deck_list_is_only_told_to_wait(
    tmp_path, monkeypatch, holder_factory, form
):
    calls = deck_suite.TestBatchAsync.install(monkeypatch, _MultiFleet())
    request = _split_deck_request(tmp_path)
    if form == "options.resume":
        request.setdefault("options", {})["resume"] = True
    path = deck_suite.write_request(tmp_path, request)
    holder_factory(tmp_path / ".klt" / "sim")
    flag = True if form == "--resume" else None

    err = _refusal(lambda: sim.run_sim(str(path), backend="batch", resume=flag))

    assert err.hint is None and str(err).endswith(f"; {_PLAIN}") and calls == []


def test_rerunning_a_split_deck_submit_is_told_to_wait_and_a_sibling_is_not(
    tmp_path, monkeypatch, holder_factory
):
    """A rerun finishes the plan in the map beside the default; another
    request finding that map is still new work."""
    calls = deck_suite.TestBatchAsync.install(monkeypatch, _MultiFleet())
    request = _split_deck_request(tmp_path)
    path = deck_suite.write_request(tmp_path, request)
    submit = {"backend": "batch", "submit_only": True, "max_units_per_job": 2}
    sim.run_sim(str(path), **submit)
    submitted = len(calls)
    holder_factory(tmp_path / ".klt" / "sim")

    err = _refusal(lambda: sim.run_sim(str(path), **submit))
    assert err.hint is None and str(err).endswith(f"; {_PLAIN}")

    sibling = tmp_path / "sibling.json"
    sibling.write_text(json.dumps(request | {"decks": request["decks"][:-1]}))
    err = _refusal(lambda: sim.run_sim(str(sibling), **submit))
    assert err.hint == _ADVICE and len(calls) == submitted


def test_a_deck_submit_beside_an_unreadable_map_is_told_to_wait(
    tmp_path, monkeypatch, holder_factory
):
    """It may be this request's own plan, so no second submit is suggested."""
    calls = deck_suite.TestBatchAsync.install(monkeypatch, _MultiFleet())
    path = deck_suite.write_request(tmp_path, _split_deck_request(tmp_path))
    shared = tmp_path / ".klt" / "sim"
    shared.mkdir(parents=True)
    (shared / sim_batch.BATCH_SHARDS_FILENAME).write_text("{")
    holder_factory(shared)

    err = _refusal(lambda: sim.run_sim(str(path), backend="batch", submit_only=True))

    assert err.hint is None and calls == []


@pytest.mark.parametrize("plots", [".klt/sim/plots", "waveform-plots"])
def test_a_plot_run_is_told_to_move_its_plot_dir_too(
    tmp_path, monkeypatch, holder_factory, plots
):
    runner = _FakeRunner()
    path = _sibling(tmp_path, monkeypatch, runner, "b")
    holder_factory(tmp_path / ".klt" / "sim")

    err = _refusal(lambda: sim.run_sim(str(path), plot_dir=str(tmp_path / plots)))

    assert err.hint == _ADVICE + sim_outdir.PLOT_CLAUSE
    assert str(err).endswith(f"; {_PLAIN}, or {err.hint}") and runner.calls == []


def test_a_new_outdir_alone_does_not_free_a_plot_dir_inside_the_default(
    tmp_path, monkeypatch, holder_factory
):
    """Why the plot clause exists."""
    runner = _FakeRunner()
    path = _sibling(tmp_path, monkeypatch, runner, "b")
    holder_factory(tmp_path / ".klt" / "sim")

    err = _refusal(
        lambda: sim.run_sim(
            str(path),
            artifacts_dir=str(tmp_path / "out" / "b"),
            plot_dir=str(tmp_path / ".klt" / "sim" / "plots"),
        )
    )

    assert err.relation == "ancestor" and err.hint is None and runner.calls == []


def test_a_lock_taken_without_a_hint_is_unchanged(tmp_path, holder_factory):
    """What ``pex``, ``sta`` and ``place-and-route`` take: no hint, so the
    message is the one every command refused before."""
    root = tmp_path / "out"
    holder_factory(root)

    with pytest.raises(OutputDirLockedError) as info:
        with output_lock.hold_output_dir(root):
            pytest.fail("must not be acquired")

    assert info.value.hint is None
    assert str(info.value).endswith(f"; {_PLAIN}")


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_pex_refusal_names_no_sim_outdir_advice(tmp_path, holder_factory, capsys, fmt):
    holder = holder_factory(tmp_path / "work")
    assert (
        main(
            [
                "pex",
                str(tmp_path / "cell.gds"),
                "--deck",
                "sky130",
                "--outdir",
                str(tmp_path / "work"),
                "--format",
                fmt,
            ]
        )
        == 1
    )
    message = _reported(capsys, "pex", fmt)
    assert message.endswith(f"; {_PLAIN}") and _ADVICE not in message
    assert str(holder.proc.pid) in message


@pytest.mark.usefixtures("real_build_identity_git")
def test_sta_refusal_names_no_sim_outdir_advice(tmp_path, monkeypatch, capsys):
    with _in_session(tmp_path, monkeypatch, hold="script") as (_held, variant, _s):
        assert main(["sta", variant, "--format", "json"]) == 1
    message = _reported(capsys, "sta", "json")
    assert message.endswith(f"; {_PLAIN}") and _ADVICE not in message


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_place_and_route_refusal_names_no_sim_outdir_advice(
    tmp_path, holder_factory, capsys, fmt
):
    request = tmp_path / "req.json"
    request.write_text(_PNR_REQUEST)
    holder_factory(tmp_path / ".klt" / "place-and-route")
    assert main(["place-and-route", str(request), "--format", fmt]) == 1
    message = _reported(capsys, "place-and-route", fmt)
    assert message.endswith(f"; {_PLAIN}") and _ADVICE not in message
