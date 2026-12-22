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

Hermetic like ``tests/test_sim_commands.py``: the Spot transport is that
suite's fake command runner, and ``fake.submissions()`` stays empty on every
refusal.
"""

from __future__ import annotations

import errno
from unittest.mock import patch

import pytest

from klayout_tools import sim_batch
from klayout_tools.sim import SimError, run_sim
from klayout_tools.sim_errors import ensure_outdir
from test_sim_commands import _approvals, _request, _unit_outputs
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
