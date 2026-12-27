"""A command-list batch job's collected outputs are left where they were
collected when they can be moved nowhere else (issue #10402), and outlive
an interrupt once they are collected (issue #10566).

A refused or failed install keeps the collected tree beside the unit, in
``--outdir``. Where that directory cannot be made, the tree used to be moved
to a new temporary directory -- and one full disk under ``--outdir`` and the
temporary directory refuses both. The second refusal was a traceback, and
the scratch directory was then removed with the only complete copy in it.

The tree is now left in the scratch directory, which needs nothing from the
filesystem, and that directory is not removed.

Both refusals here are real: ``--outdir`` cannot take the kept tree's name,
and the temporary directory is read-only, so a ``mkdtemp`` in it fails as it
does on a full disk. No exception is injected.

``TestScratchDirectory`` is the directory itself, each way out of it. The
interrupt tests collect a job's outputs through it, then raise
``KeyboardInterrupt`` where a real one lands: around the move that keeps
them, and in the transport that collects them. The run-level cases are in
``tests/test_sim_commands_interrupt.py``.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from klayout_tools import sim_batch
from klayout_tools.sim import SimError, run_sim
from klayout_tools.sim_errors import OutputsLeftInPlace
from klayout_tools.sim_scratch import ScratchDirectory
from test_sim_commands import _approvals, _request
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run
from test_sim_commands_install_copy import REMOVED, after_collection, outputs
from test_sim_commands_install_copy import locked_dirs as locked_dirs
from test_sim_commands_install_copy import temporary as temporary
from test_sim_commands_install_copy import unprivileged as unprivileged
from test_sim_commands_interrupt import kept_line, raise_interrupt
from test_sim_commands_outdir import run_cli
from test_sim_commands_outdir_batch import assert_ran_once_and_kept, block, cli_message


def make_tree(config, job_id, tree: str) -> None:
    """What a transport that collected one output does to ``tree``."""
    Path(tree, "units").mkdir(parents=True)
    (Path(tree) / "units" / "out.txt").write_text("made\n", encoding="utf-8")


class TestScratchDirectory:
    def test_it_is_removed_on_the_way_out(self, temporary):
        with ScratchDirectory("klt-test-") as scratch:
            assert Path(scratch).parent == temporary
            (Path(scratch) / "inputs.tar.gz").write_text("inputs\n", encoding="utf-8")

        assert list(temporary.iterdir()) == []

    @pytest.mark.parametrize(
        "leaving",
        [SimError("refused"), OSError("failed"), KeyboardInterrupt()],
        ids=["another-refusal", "an-os-error", "an-interrupt"],
    )
    def test_any_other_error_removes_it_as_well(self, temporary, leaving):
        """Nothing in it is a job's collected outputs -- the interrupt here
        comes before any were (issue #10566) -- so it is removed every time."""
        with pytest.raises(type(leaving)), ScratchDirectory("klt-test-") as scratch:
            (Path(scratch) / "collected").mkdir()
            raise leaving

        assert list(temporary.iterdir()) == []

    def test_outputs_left_in_place_keep_it(self, temporary):
        with (
            pytest.raises(OutputsLeftInPlace, match="left"),
            ScratchDirectory("klt-test-") as scratch,
        ):
            (Path(scratch) / "collected").mkdir()
            raise OutputsLeftInPlace("left", code="kept")

        assert [path.name for path in Path(scratch).iterdir()] == ["collected"]

    @pytest.fixture
    def outdir(self, tmp_path) -> Path:
        """Where the tests below would keep the outputs an interrupt finds."""
        path = tmp_path / "out"
        path.mkdir()
        return path

    @pytest.fixture
    def collected(self, monkeypatch) -> Callable[..., Path]:
        """``ScratchDirectory.collect_outputs`` over a transport that makes
        the tree it is given and nothing more; called with the scratch
        directory and ``outdir``, it returns the tree."""
        monkeypatch.setattr(sim_batch, "collect_outputs", make_tree)

        def collect(scratch: ScratchDirectory, outdir: Path) -> Path:
            return Path(
                scratch.collect_outputs(None, "klt-commands-fake", outdir=str(outdir))
            )

        return collect

    def test_an_interrupt_keeps_the_collected_outputs(
        self, temporary, capsys, outdir, collected
    ):
        """Once the job's outputs are in it (issue #10566), an interrupt
        moves them beside ``outdir``, says where on stderr, and the
        directory itself still goes."""
        with pytest.raises(KeyboardInterrupt), ScratchDirectory("klt-test-") as scratch:
            tree = collected(scratch, outdir)
            raise KeyboardInterrupt

        assert list(temporary.iterdir()) == []
        assert (outdir / tree.name).is_dir()
        assert kept_line(capsys.readouterr()) == outdir / tree.name

    def test_an_interrupt_after_the_outputs_left_names_where_they_are(
        self, temporary, capsys, outdir, collected
    ):
        """A refusal had already moved the outputs beside ``outdir`` when the
        interrupt came: they are neither moved again nor removed, the
        directory goes, and the line names the destination."""
        with pytest.raises(KeyboardInterrupt), ScratchDirectory("klt-test-") as scratch:
            tree = collected(scratch, outdir)
            os.rename(tree, outdir / tree.name)
            raise KeyboardInterrupt

        assert list(temporary.iterdir()) == []
        assert (outdir / tree.name).is_dir()
        assert kept_line(capsys.readouterr()) == outdir / tree.name

    def test_the_directory_stays_while_the_outputs_cannot_leave_it(
        self, temporary, capsys, outdir, collected
    ):
        """The name beside ``outdir`` is taken: the outputs stay where they
        were collected, and so does the directory that holds them."""
        (outdir / ".klt-collected-klt-commands-fake").mkdir()
        with pytest.raises(KeyboardInterrupt), ScratchDirectory("klt-test-") as scratch:
            tree = collected(scratch, outdir)
            raise KeyboardInterrupt

        assert [path.name for path in temporary.iterdir()] == [Path(scratch).name]
        assert tree.is_dir()
        assert kept_line(capsys.readouterr()) == tree

    def test_a_second_interrupt_while_the_outputs_are_moved_loses_nothing(
        self, temporary, capsys, monkeypatch, outdir, collected
    ):
        """The move itself is interrupted: the outputs are still where they
        were collected, that directory is kept, and the line says so."""
        monkeypatch.setattr(os, "rename", raise_interrupt)
        with pytest.raises(KeyboardInterrupt), ScratchDirectory("klt-test-") as scratch:
            tree = collected(scratch, outdir)
            raise KeyboardInterrupt

        assert list(outdir.iterdir()) == []
        assert [path.name for path in temporary.iterdir()] == [Path(scratch).name]
        assert tree.is_dir()
        assert kept_line(capsys.readouterr()) == tree

    def test_an_interrupt_that_stops_the_collection_keeps_nothing(
        self, temporary, capsys, monkeypatch, outdir
    ):
        """The transport is interrupted: the tree it started is not the
        job's outputs, nothing is said, and the directory goes."""

        def collect_partly(config, job_id, tree):
            Path(tree, "units").mkdir(parents=True)
            raise KeyboardInterrupt

        monkeypatch.setattr(sim_batch, "collect_outputs", collect_partly)
        with pytest.raises(KeyboardInterrupt), ScratchDirectory("klt-test-") as scratch:
            scratch.collect_outputs(None, "klt-commands-fake", outdir=str(outdir))
            raise AssertionError("the collection was not interrupted")

        assert list(temporary.iterdir()) == []
        captured = capsys.readouterr()
        assert captured.out == captured.err == ""


@pytest.fixture
def nowhere_to_keep(
    tmp_path, monkeypatch, temporary, unprivileged, locked_dirs
) -> Callable[[Callable[[Path], None]], list[Path]]:
    """Arrange that, once the job's outputs are collected, neither place the
    tree could be moved to can be created: ``refuse_outdir(tree)`` makes
    ``--outdir`` refuse the kept tree's name, and the temporary directory
    becomes read-only. Returns a list that receives where the tree was
    collected."""

    def arrange(refuse_outdir: Callable[[Path], None]) -> list[Path]:
        collected: list[Path] = []

        def refuse_both(tree: Path) -> None:
            collected.append(tree)
            refuse_outdir(tree)
            temporary.chmod(0o555)
            locked_dirs.append(temporary)

        after_collection(monkeypatch, refuse_both)
        return collected

    return arrange


def assert_left_in_place(fake, message: str, outdir: Path, collected: list[Path]):
    """A new temporary directory really is refused, and the whole tree is
    readable exactly where it was collected, in a scratch directory that was
    not removed."""
    with pytest.raises(PermissionError):
        tempfile.mkdtemp(prefix="klt-collected-")
    kept = assert_ran_once_and_kept(fake, message, outdir / "u1")
    assert [kept] == collected
    assert kept.parent.name.startswith("klt-sim-commands-")
    assert kept.parent.parent == Path(tempfile.gettempdir())
    assert (kept / "units/u1/wave.raw").stat().st_size == len("wave\n")
    assert "incomplete" not in message.split("; the batch job had already run")[1]


class TestCollectedTreeIsLeftWhereItWasCollected:
    """Neither ``--outdir`` nor the temporary directory can take a new
    directory. The run still ends in the refusal, never a traceback, and the
    tree is whole where the message says."""

    def run(self, tmp_path: Path, outdir: Path) -> SimError:
        with pytest.raises(SimError) as caught:
            run_sim(
                _request(tmp_path),
                backend="batch",
                command_approvals=_approvals(tmp_path),
                artifacts_dir=str(outdir),
            )
        assert caught.value.code is None
        return caught.value

    def test_after_a_refused_unit_directory(
        self, tmp_path, fake, no_local_run, nowhere_to_keep, locked_dirs
    ):
        """``--outdir`` stopped being writable while the job ran: the unit
        directory is refused, and so is the kept tree's name beside it."""
        outdir = tmp_path / "out"
        outdir.mkdir()

        def lock_outdir(tree: Path) -> None:
            outdir.chmod(0o555)
            locked_dirs.append(outdir)

        collected = nowhere_to_keep(lock_outdir)
        fake.outputs = outputs()

        message = str(self.run(tmp_path, outdir))

        assert message.startswith(
            f"cannot create output directory {str(outdir / 'u1')!r}: "
        )
        assert_left_in_place(fake, message, outdir, collected)
        assert list(outdir.iterdir()) == []

    def test_after_a_copy_that_failed(
        self, tmp_path, fake, no_local_run, nowhere_to_keep
    ):
        """The unit directory is accepted and the copy into it stops short,
        as on a full disk. The cut-short directory is removed, and what
        already has the kept tree's name in ``--outdir`` is left alone."""
        outdir = tmp_path / "out"
        outdir.mkdir()

        def cut_short_and_take_the_name(tree: Path) -> None:
            (tree / "units/u1/wave.raw").chmod(0)
            block(outdir / tree.name, "regular-file")

        collected = nowhere_to_keep(cut_short_and_take_the_name)
        fake.outputs = outputs()

        message = str(self.run(tmp_path, outdir))

        assert message.startswith(
            f"cannot copy collected outputs into {str(outdir / 'u1')!r}: "
        )
        assert REMOVED in message
        assert_left_in_place(fake, message, outdir, collected)
        assert [path.name for path in outdir.iterdir()] == [collected[0].name]
        assert (outdir / collected[0].name).read_text("utf-8") == "in the way\n"

    def test_a_tree_kept_beside_the_unit_leaves_no_ScratchDirectory(
        self, tmp_path, fake, no_local_run, monkeypatch, temporary
    ):
        """Only a tree that is still in the scratch directory keeps it."""
        outdir = tmp_path / "out"
        outdir.mkdir()
        after_collection(monkeypatch, lambda tree: block(outdir / "u1", "regular-file"))
        fake.outputs = outputs()

        message = str(self.run(tmp_path, outdir))

        kept = assert_ran_once_and_kept(fake, message, outdir / "u1")
        assert kept.parent == outdir
        assert list(temporary.iterdir()) == []

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_the_cli_exits_1_with_the_envelope_and_no_traceback(
        self, tmp_path, capsys, fake, no_local_run, nowhere_to_keep, locked_dirs, fmt
    ):
        outdir = tmp_path / "out"
        outdir.mkdir()

        def lock_outdir(tree: Path) -> None:
            outdir.chmod(0o555)
            locked_dirs.append(outdir)

        collected = nowhere_to_keep(lock_outdir)
        fake.outputs = outputs()

        exit_code = run_cli(
            _request(tmp_path), _approvals(tmp_path), str(outdir), fmt, backend="batch"
        )

        assert exit_code == 1
        message = cli_message(capsys.readouterr(), fmt)
        assert "cannot create output directory " in message
        assert_left_in_place(fake, message, outdir, collected)
