"""``--backend batch`` checks the command-list output directory before the
job is submitted (issue #10311).

``tests/test_sim_commands_outdir.py`` made every directory creation a
``SimError`` (issue #10280), but on ``batch`` two of those refusals could
only come after the fleet job had run: an existing ``--outdir`` the user
cannot write into, and a unit path taken by a file or symbolic link, failed
at the failed-unit report or at the collected-tree install. The collected
outputs lived in a temporary directory, so the run the fleet was paid for
left nothing on this host, and a command list has no ``--resume`` or
``--attach`` to recover them. Both are now refused before anything is
uploaded, with the same envelope and nothing submitted.

Two refusals can still only come at the install, after the job has run: an
earlier run's unit directory that cannot be removed, and a unit path taken
while the job ran. The collected tree is then kept rather than deleted with
its temporary directory, and the error says where (issue #10402).

Hermetic like ``tests/test_sim_commands.py``: the Spot transport is that
suite's fake command runner, and ``fake.submissions()`` stays empty on every
refusal.
"""

from __future__ import annotations

import errno
import json
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from klayout_tools import sim_batch
from klayout_tools.sim import SimError, run_sim
from klayout_tools.sim_errors import ensure_outdir
from test_sim_commands import SCRIPT, _approvals, _request, _unit_outputs, _write
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run
from test_sim_commands_outdir import (
    assert_cli_refused,
    assert_left_alone,
    assert_refused_before_any_step,
    blocked_unit_path,
    probe_request,
    run_cli,
)
from test_sim_commands_outdir import readonly_outdir as readonly_outdir


class TestBatchOutdirPreflight:
    """Every destination the job's results are installed into is checked
    before the job is submitted."""

    def test_probe_removal_error_preserves_cause_and_names_probe(self, tmp_path):
        error = OSError(errno.EBUSY, "Device or resource busy")
        with patch("os.rmdir", side_effect=error), pytest.raises(SimError) as caught:
            ensure_outdir(str(tmp_path), for_units=["u1"])

        (probe,) = tmp_path.glob(".klt-probe-*")
        assert caught.value.__cause__ is error
        assert "could not remove" in str(caught.value)
        assert str(probe) in str(caught.value)

    def test_unwritable_outdir_is_refused_before_submission(
        self, tmp_path, fake, no_local_run, readonly_outdir
    ):
        """The existing directory passes the top-level check; a real
        creation inside it is what refuses the run, naming the directory."""
        request, approvals, sentinel = probe_request(tmp_path)

        with pytest.raises(SimError) as caught:
            run_sim(
                request,
                backend="batch",
                command_approvals=approvals,
                artifacts_dir=str(readonly_outdir),
            )

        assert str(caught.value).startswith("cannot create output directory ")
        assert str(readonly_outdir) in str(caught.value)
        assert "not writable" in str(caught.value)
        assert isinstance(caught.value.__cause__, PermissionError)
        assert not sentinel.exists()
        assert fake.submissions() == []
        assert fake.calls == []
        assert list(readonly_outdir.iterdir()) == []

    @pytest.mark.parametrize(
        "kind", ["regular-file", "dangling-symlink", "symlink-to-directory"]
    )
    def test_unit_path_taken_by_a_non_directory_is_refused_before_submission(
        self, tmp_path, fake, no_local_run, kind
    ):
        """The job would have succeeded; nothing is submitted all the same,
        and what took the path -- and what a link points at -- stays."""
        outdir, blocked = blocked_unit_path(tmp_path, kind)
        fake.outputs = _unit_outputs()
        request, approvals, sentinel = probe_request(tmp_path)

        with pytest.raises(SimError) as caught:
            run_sim(
                request,
                backend="batch",
                command_approvals=approvals,
                artifacts_dir=str(outdir),
            )

        assert_refused_before_any_step(caught, blocked, sentinel)
        assert "a file or symbolic link is in its place" in str(caught.value)
        assert fake.submissions() == []
        assert fake.calls == []
        assert_left_alone(blocked, kind)

    def test_a_blocked_later_unit_refuses_the_whole_request(
        self, tmp_path, fake, no_local_run
    ):
        """Every unit destination is checked, not only the first: a free
        first unit does not let the request reach the fleet."""
        outdir = tmp_path / "out"
        outdir.mkdir()
        blocked = outdir / "u2"
        blocked.write_text("in the way\n", encoding="utf-8")
        request, approvals, sentinel = probe_request(tmp_path, "u1", "u2")

        with pytest.raises(SimError) as caught:
            run_sim(
                request,
                backend="batch",
                command_approvals=approvals,
                artifacts_dir=str(outdir),
            )

        assert_refused_before_any_step(caught, blocked, sentinel)
        assert fake.submissions() == []
        assert [path.name for path in outdir.iterdir()] == ["u2"]

    @pytest.mark.parametrize("reused", [False, True], ids=["new-outdir", "earlier-run"])
    def test_a_run_that_can_be_installed_submits_and_installs(
        self, tmp_path, fake, no_local_run, reused
    ):
        """The check removes nothing it need not: a new ``--outdir``, and one
        holding an earlier run's unit directory beside an unrelated file,
        both take the job, install its results, and are left with nothing
        else."""
        outdir = tmp_path / "out"
        if reused:
            (outdir / "u1").mkdir(parents=True)
            (outdir / "u1" / "stale.txt").write_text("earlier run\n", encoding="utf-8")
            (outdir / "kept.txt").write_text("not a unit's\n", encoding="utf-8")
        fake.outputs = _unit_outputs()

        report = run_sim(
            _request(tmp_path),
            backend="batch",
            command_approvals=_approvals(tmp_path),
            artifacts_dir=str(outdir),
        )

        assert report["status"] == "pass"
        assert len(fake.submissions()) == 1
        assert (outdir / "u1" / "out.txt").read_text() == "made\n"
        installed = sorted(path.name for path in (outdir / "u1").iterdir())
        assert installed == ["exit_code.txt", "out.txt", "stderr.bin", "stdout.bin"]
        assert sorted(path.name for path in outdir.iterdir()) == (
            ["kept.txt", "u1"] if reused else ["u1"]
        )

    def test_a_unit_path_blocked_after_the_check_is_refused_at_the_install(
        self, tmp_path, fake, no_local_run, monkeypatch
    ):
        """The check is a snapshot taken before submission. A file that takes
        the unit path while the job runs is still refused when the collected
        tree is installed, by the same message, with the job already run."""
        outdir = tmp_path / "out"
        outdir.mkdir()
        blocked = outdir / "u1"
        collect = sim_batch.collect_outputs

        def collect_then_block(config, job_id, destination):
            collect(config, job_id, destination)
            blocked.write_text("in the way\n", encoding="utf-8")

        monkeypatch.setattr(sim_batch, "collect_outputs", collect_then_block)
        fake.outputs = _unit_outputs()
        request, approvals, sentinel = probe_request(tmp_path)

        with pytest.raises(SimError) as caught:
            run_sim(
                request,
                backend="batch",
                command_approvals=approvals,
                artifacts_dir=str(outdir),
            )

        assert_refused_before_any_step(caught, blocked, sentinel)
        assert len(fake.submissions()) == 1
        assert_left_alone(blocked, "regular-file")


class TestCliBatchOutdirPreflight:
    """The exit-``1`` envelope of a refusal made before the job is
    submitted: the path is named, and nothing was."""

    def test_probe_removal_denied_before_upload(self, tmp_path, capsys, fake):
        outdir = tmp_path / "out"
        request, approvals, sentinel = probe_request(tmp_path)
        with patch(
            "os.rmdir", side_effect=PermissionError(errno.EACCES, "Permission denied")
        ):
            assert (
                run_cli(request, approvals, str(outdir), "json", backend="batch") == 1
            )

        (probe,) = outdir.glob(".klt-probe-*")
        assert_cli_refused(capsys.readouterr(), probe, "json")
        assert fake.calls == []
        assert not sentinel.exists()

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_unwritable_outdir_is_refused_with_no_submission(
        self, tmp_path, capsys, fake, no_local_run, readonly_outdir, fmt
    ):
        request, approvals, sentinel = probe_request(tmp_path)

        assert (
            run_cli(request, approvals, str(readonly_outdir), fmt, backend="batch") == 1
        )

        assert_cli_refused(capsys.readouterr(), readonly_outdir, fmt)
        assert fake.submissions() == []
        assert not sentinel.exists()
        assert list(readonly_outdir.iterdir()) == []

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_unit_path_taken_by_a_file_is_refused_with_no_submission(
        self, tmp_path, capsys, fake, no_local_run, fmt
    ):
        """The file is named and still there afterwards."""
        outdir, blocked = blocked_unit_path(tmp_path, "regular-file")
        fake.outputs = _unit_outputs()
        request, approvals, sentinel = probe_request(tmp_path)

        assert run_cli(request, approvals, str(outdir), fmt, backend="batch") == 1

        assert_cli_refused(capsys.readouterr(), blocked, fmt)
        assert fake.submissions() == []
        assert not sentinel.exists()
        assert_left_alone(blocked, "regular-file")


# --------------------------------------------------------------------------- #
# A refusal at the install keeps the collected tree (issue #10402)
# --------------------------------------------------------------------------- #

KEPT = re.compile(r"its collected outputs were kept in '([^']+)'")


def kept_tree(message: str) -> Path:
    """Where a refusal says the job's collected outputs were kept."""
    found = KEPT.search(message)
    assert found, message
    return Path(found.group(1))


def assert_ran_once_and_kept(fake, message: str, blocked: Path) -> Path:
    """One job was submitted and launched, the refusal names ``blocked``,
    and the output the job made is readable where the refusal says the
    collected tree was kept. Returns that location."""
    assert len(fake.submissions()) == 1
    assert len([argv for argv in fake.calls if "launch" in argv]) == 1
    assert str(blocked) in message
    kept = kept_tree(message)
    assert (kept / "units" / "u1" / "out.txt").read_text(encoding="utf-8") == "made\n"
    return kept


@pytest.fixture
def unremovable_unit_dir(tmp_path: Path) -> Iterator[Path]:
    """``<tmp_path>/out/u1``: an earlier run's unit directory this test
    identity cannot remove, because a file sits in a mode-``0o555``
    subdirectory of it. Probed with a real creation there and skipped where
    that succeeds (root), as ``readonly_outdir`` is."""
    unit_dir = tmp_path / "out" / "u1"
    locked = unit_dir / "locked"
    locked.mkdir(parents=True)
    (locked / "stale.txt").write_text("earlier run\n", encoding="utf-8")
    locked.chmod(0o555)
    try:
        (locked / ".probe").touch()
    except PermissionError:
        pass
    else:
        locked.chmod(0o755)
        pytest.skip("this identity writes into a mode-0555 directory (root)")
    try:
        yield unit_dir
    finally:
        locked.chmod(0o755)


def after_collection(monkeypatch, then) -> None:
    """Call ``then()`` once the job's outputs are collected and before they
    are installed: what happens to ``--outdir`` while the job runs."""
    collect = sim_batch.collect_outputs

    def collect_then(config, job_id, destination):
        collect(config, job_id, destination)
        then()

    monkeypatch.setattr(sim_batch, "collect_outputs", collect_then)


def block(blocked: Path, kind: str) -> None:
    if kind == "regular-file":
        blocked.write_text("in the way\n", encoding="utf-8")
    else:
        blocked.symlink_to(blocked.parent / "absent")


def refused(tmp_path: Path, outdir: Path, request: str | None = None) -> SimError:
    with pytest.raises(SimError) as caught:
        run_sim(
            request or _request(tmp_path),
            backend="batch",
            command_approvals=_approvals(tmp_path),
            artifacts_dir=str(outdir),
        )
    assert str(caught.value).startswith("cannot create output directory ")
    assert caught.value.code is None
    return caught.value


class TestCollectedTreeOutlivesARefusedInstall:
    """The job has run and its outputs are on this host. A unit destination
    refused at the install no longer takes them with it."""

    def test_an_earlier_unit_directory_that_cannot_be_removed(
        self, tmp_path, fake, no_local_run, unremovable_unit_dir
    ):
        """The check before submission accepts the directory, because the
        install replaces one; the install cannot. The collected tree is
        moved into ``--outdir`` under the job's id, and what could not be
        removed stays."""
        outdir = unremovable_unit_dir.parent
        fake.outputs = _unit_outputs()

        error = refused(tmp_path, outdir)

        assert "an earlier directory could not be removed" in str(error)
        kept = assert_ran_once_and_kept(fake, str(error), unremovable_unit_dir)
        assert kept.parent == outdir
        assert kept.name.startswith(".klt-collected-klt-commands-")
        stale = unremovable_unit_dir / "locked" / "stale.txt"
        assert stale.read_text(encoding="utf-8") == "earlier run\n"
        assert not (unremovable_unit_dir / "out.txt").exists()

    @pytest.mark.parametrize("kind", ["regular-file", "dangling-symlink"])
    def test_a_unit_path_taken_while_the_job_ran(
        self, tmp_path, fake, no_local_run, monkeypatch, kind
    ):
        outdir = tmp_path / "out"
        outdir.mkdir()
        blocked = outdir / "u1"
        after_collection(monkeypatch, lambda: block(blocked, kind))
        fake.outputs = _unit_outputs()

        error = refused(tmp_path, outdir)

        assert "a file or symbolic link is in its place" in str(error)
        kept = assert_ran_once_and_kept(fake, str(error), blocked)
        assert sorted(path.name for path in outdir.iterdir()) == [kept.name, "u1"]
        assert_left_alone(blocked, kind)

    def test_a_later_blocked_unit_keeps_every_units_outputs(
        self, tmp_path, fake, no_local_run, monkeypatch
    ):
        """The install stops at the first refused unit. The kept tree is the
        whole collection, so it holds the units that were never installed
        as well as the one that already was."""
        outdir = tmp_path / "out"
        outdir.mkdir()
        blocked = outdir / "u2"
        after_collection(monkeypatch, lambda: block(blocked, "regular-file"))
        fake.outputs = _unit_outputs() | {
            name.replace("/u1/", "/u2/"): content
            for name, content in _unit_outputs(out="second\n").items()
        }
        unit = {"argv": ["sh", "-c", SCRIPT], "outputs": ["out.txt"]}
        request = _write(
            tmp_path / "req.json",
            {"commands": [{"id": "u1", **unit}, {"id": "u2", **unit}]},
        )

        error = refused(tmp_path, outdir, request)

        kept = assert_ran_once_and_kept(fake, str(error), blocked)
        assert (outdir / "u1" / "out.txt").read_text(encoding="utf-8") == "made\n"
        second = kept / "units" / "u2" / "out.txt"
        assert second.read_text(encoding="utf-8") == "second\n"

    def test_an_outdir_that_cannot_take_the_tree_leaves_it_in_a_temporary_directory(
        self, tmp_path, fake, no_local_run, monkeypatch, readonly_outdir
    ):
        """``--outdir`` stops being writable while the job runs, so neither
        the unit directory nor the kept tree can be created in it. The tree
        is kept in a temporary directory that nothing removes instead."""
        temporary = tmp_path / "tmp"
        temporary.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temporary))
        readonly_outdir.chmod(0o755)
        after_collection(monkeypatch, lambda: readonly_outdir.chmod(0o555))
        fake.outputs = _unit_outputs()

        error = refused(tmp_path, readonly_outdir)

        kept = assert_ran_once_and_kept(fake, str(error), readonly_outdir / "u1")
        assert temporary in kept.parents
        assert list(readonly_outdir.iterdir()) == []
        assert [path.name for path in temporary.iterdir()] == [kept.parent.name]


def cli_message(captured, fmt: str) -> str:
    """The one diagnostic of a refusal made after submission. Stderr opens
    with the ``klt: batch job <id> submitting to ...`` progress line, so the
    envelope is what follows it."""
    assert captured.out == ""
    assert "Traceback" not in captured.err
    progress, diagnostic = captured.err.split("\n", 1)
    assert progress.startswith("klt: batch job klt-commands-")
    if fmt == "text":
        assert diagnostic.startswith("klt sim: ")
        return diagnostic
    envelope = json.loads(diagnostic)
    assert envelope["schema_version"] == 1
    assert sorted(envelope["error"]) == ["command", "message"]
    assert envelope["error"]["command"] == "sim"
    return envelope["error"]["message"]


class TestCliCollectedTreeOutlivesARefusedInstall:
    """Exit ``1`` and the same envelope as before, whose message now also
    says where the collected outputs are; they are still there once the CLI
    has returned."""

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_an_earlier_unit_directory_that_cannot_be_removed(
        self, tmp_path, capsys, fake, no_local_run, unremovable_unit_dir, fmt
    ):
        outdir = unremovable_unit_dir.parent
        fake.outputs = _unit_outputs()

        exit_code = run_cli(
            _request(tmp_path), _approvals(tmp_path), str(outdir), fmt, backend="batch"
        )

        assert exit_code == 1
        message = cli_message(capsys.readouterr(), fmt)
        kept = assert_ran_once_and_kept(fake, message, unremovable_unit_dir)
        assert kept.parent == outdir

    @pytest.mark.parametrize("fmt", ["json", "text"])
    @pytest.mark.parametrize("kind", ["regular-file", "dangling-symlink"])
    def test_a_unit_path_taken_while_the_job_ran(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, kind, fmt
    ):
        outdir = tmp_path / "out"
        blocked = outdir / "u1"
        after_collection(monkeypatch, lambda: block(blocked, kind))
        fake.outputs = _unit_outputs()

        exit_code = run_cli(
            _request(tmp_path), _approvals(tmp_path), str(outdir), fmt, backend="batch"
        )

        assert exit_code == 1
        message = cli_message(capsys.readouterr(), fmt)
        kept = assert_ran_once_and_kept(fake, message, blocked)
        assert kept.parent == outdir
        assert_left_alone(blocked, kind)
