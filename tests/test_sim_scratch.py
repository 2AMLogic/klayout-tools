"""A command-list batch job's collected outputs are left where they were
collected when they can be moved nowhere else (issue #10402).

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
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from klayout_tools.sim import SimError, run_sim
from klayout_tools.sim_errors import OutputsLeftInPlace
from klayout_tools.sim_scratch import scratch_directory
from test_sim_commands import _approvals, _request
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run
from test_sim_commands_install_copy import REMOVED, after_collection, outputs
from test_sim_commands_install_copy import locked_dirs as locked_dirs
from test_sim_commands_install_copy import temporary as temporary
from test_sim_commands_install_copy import unprivileged as unprivileged
from test_sim_commands_outdir import run_cli
from test_sim_commands_outdir_batch import assert_ran_once_and_kept, block, cli_message


class TestScratchDirectory:
    def test_it_is_removed_on_the_way_out(self, temporary):
        with scratch_directory("klt-test-") as scratch:
            assert Path(scratch).parent == temporary
            (Path(scratch) / "inputs.tar.gz").write_text("inputs\n", encoding="utf-8")

        assert list(temporary.iterdir()) == []

    @pytest.mark.parametrize(
        "leaving",
        [SimError("refused"), OSError("failed"), KeyboardInterrupt()],
        ids=["another-refusal", "an-os-error", "an-interrupt"],
    )
    def test_any_other_error_removes_it_as_well(self, temporary, leaving):
        with pytest.raises(type(leaving)), scratch_directory("klt-test-") as scratch:
            (Path(scratch) / "collected").mkdir()
            raise leaving

        assert list(temporary.iterdir()) == []

    def test_outputs_left_in_place_keep_it(self, temporary):
        with (
            pytest.raises(OutputsLeftInPlace, match="left"),
            scratch_directory("klt-test-") as scratch,
        ):
            (Path(scratch) / "collected").mkdir()
            raise OutputsLeftInPlace("left", code="kept")

        assert [path.name for path in Path(scratch).iterdir()] == ["collected"]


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

    def test_a_tree_kept_beside_the_unit_leaves_no_scratch_directory(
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
