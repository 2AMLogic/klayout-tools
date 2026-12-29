"""A command-list batch job's collected outputs outlive Ctrl-C at the install
(issue #10566).

``tests/test_sim_commands_install_copy.py`` and ``tests/test_sim_scratch.py``
keep the collected tree when the install is refused or a copy fails. An
interrupt undid that: ``KeyboardInterrupt`` unwound the run and the scratch
directory went with it, outputs included -- after the fleet job had run, and
a command list has no ``--resume`` or ``--attach``. An interrupt while the
tree was being kept for a refusal left an empty ``.klt-collected-<job-id>/``
in ``--outdir``, and one during a unit's copy left a cut-short unit
directory that passed for the unit's outputs.

Now the scratch directory stands down once the job's outputs are collected:
the tree is kept as a refusal keeps it (beside ``--outdir``, or where it was
collected when ``--outdir`` cannot take it), one stderr line names where, the
cut-short unit directory is removed or named incomplete, and the interrupt
is not held back.

Hermetic like ``tests/test_sim_commands.py``: the Spot transport is that
suite's fake command runner. Each interrupt is raised where a real one lands:
in the transport call, inside ``shutil.copytree`` after it wrote part of a
directory, and before and after ``os.rename`` moved the tree. Only the
filesystem boundary is simulated, by failing renames into ``--outdir`` with
``EXDEV`` as the kernel does across filesystems.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest

from klayout_tools import sim_batch
from klayout_tools.sim import run_sim
from test_sim_commands import SCRIPT, _approvals, _request, _unit_outputs, _write
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run
from test_sim_commands_install_copy import after_collection, on_another_filesystem
from test_sim_commands_install_copy import locked_dirs as locked_dirs
from test_sim_commands_install_copy import temporary as temporary
from test_sim_commands_install_copy import unprivileged as unprivileged
from test_sim_commands_outdir import assert_left_alone, run_cli
from test_sim_commands_outdir_batch import block

KEPT_LINE = re.compile(
    r"^klt sim: interrupted; the batch job had already run, and its collected "
    r"outputs were kept in '(.+)'$",
    re.MULTILINE,
)


def raise_interrupt(*_args, **_kwargs) -> None:
    raise KeyboardInterrupt


def two_units(tmp_path: Path) -> str:
    """A request of two units, ``u1`` and ``u2``, installed in that order."""
    unit = {"argv": ["sh", "-c", SCRIPT], "outputs": ["out.txt"]}
    return _write(
        tmp_path / "req.json",
        {"commands": [{"id": "u1", **unit}, {"id": "u2", **unit}]},
    )


def two_units_outputs() -> dict[str, str]:
    return _unit_outputs() | {
        name.replace("/u1/", "/u2/"): content
        for name, content in _unit_outputs(out="second\n").items()
    }


def cut_short_the_unit_copy(
    monkeypatch,
    unit_dir: Path,
    wrote: Sequence[str] = ("stdout.bin",),
    *,
    locked: Path | None = None,
) -> None:
    """The copy of a unit's collected outputs into ``unit_dir`` writes
    ``wrote`` -- and leaves ``locked`` read-only -- then raises
    ``KeyboardInterrupt``. Every other copy is the real one."""
    real = shutil.copytree

    def copytree(src, dst, *args, **kwargs):
        if Path(dst) != unit_dir:
            return real(src, dst, *args, **kwargs)
        for name in wrote:
            target = unit_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(src) / name, target)
        if locked is not None:
            locked.chmod(0o555)
        raise KeyboardInterrupt

    monkeypatch.setattr(shutil, "copytree", copytree)


def interrupt_the_rename(monkeypatch, *, after: bool) -> None:
    """``os.rename`` of the collected tree raises ``KeyboardInterrupt`` the
    first time it is asked to, after moving the tree when ``after`` is set.
    Every other rename is the real one."""
    real = os.rename

    def rename(src, dst, **kwargs):
        if not Path(src).name.startswith(".klt-collected-"):
            return real(src, dst, **kwargs)
        monkeypatch.setattr(os, "rename", real)
        if after:
            real(src, dst, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "rename", rename)


def cut_short_the_kept_copy(monkeypatch, *, times: int) -> None:
    """The copy of the collected tree into ``--outdir`` -- the fallback a
    rename across filesystems takes -- writes one file and raises
    ``KeyboardInterrupt`` the first ``times`` times; then the real copy
    returns. Every other copy is the real one."""
    real = shutil.copytree
    left = times

    def copytree(src, dst, *args, **kwargs):
        nonlocal left
        if not Path(dst).name.startswith(".klt-collected-") or left == 0:
            return real(src, dst, *args, **kwargs)
        left -= 1
        (Path(dst) / "runner_identity.json").write_text("{", encoding="utf-8")
        raise KeyboardInterrupt

    monkeypatch.setattr(shutil, "copytree", copytree)


def kept_line(captured) -> Path:
    """The one line the interrupted run printed about the outputs, and where
    it says they are. Stdout is empty and nothing is a traceback."""
    assert captured.out == ""
    assert "Traceback" not in captured.err
    found = KEPT_LINE.findall(captured.err)
    assert len(found) == 1, captured.err
    return Path(found[0])


def assert_complete(kept: Path, outputs: dict[str, str]) -> None:
    """Every file the job published is in the kept tree, as it published it."""
    for name, content in outputs.items():
        assert (kept / name).read_text(encoding="utf-8") == content


def assert_whole(kept: Path, fake, outdir: Path) -> None:
    """The kept tree is in ``--outdir`` and whole, and the scratch directory
    it was collected into is gone."""
    assert kept.parent == outdir
    assert_complete(kept, fake.outputs)


def run_interrupted(request: str, approvals: str, outdir: Path) -> None:
    with pytest.raises(KeyboardInterrupt):
        run_sim(
            request,
            backend="batch",
            command_approvals=approvals,
            artifacts_dir=str(outdir),
        )


@pytest.fixture
def refused_install(tmp_path, monkeypatch) -> Path:
    """``<tmp_path>/out``: a file takes ``u1``'s path once the job's outputs
    are collected, so the install is refused and the tree kept."""
    outdir = tmp_path / "out"
    after_collection(monkeypatch, lambda tree: block(outdir / "u1", "regular-file"))
    return outdir


class TestAnInterruptBeforeTheOutputsAreCollected:
    """Nothing is on this host yet that the job was paid for: the scratch
    directory goes as before, and nothing is said about outputs."""

    @pytest.mark.parametrize("stage", ["submitted", "being-collected"])
    def test_the_scratch_directory_goes_and_nothing_is_said(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, temporary, stage
    ):
        """Half of the tree is in the scratch directory while it is being
        collected. It is not kept: half a tree is not the job's outputs."""

        def collect_partly(config, job_id, destination):
            Path(destination, "units").mkdir(parents=True)
            (Path(destination) / "units" / "u1.bin").write_text("half\n")
            raise KeyboardInterrupt

        stage_calls = {
            "submitted": (sim_batch, "submit_job", raise_interrupt),
            "being-collected": (sim_batch, "collect_outputs", collect_partly),
        }
        monkeypatch.setattr(*stage_calls[stage])
        outdir = tmp_path / "out"
        fake.outputs = _unit_outputs()

        run_interrupted(_request(tmp_path), _approvals(tmp_path), outdir)

        assert list(temporary.iterdir()) == []
        assert list(outdir.iterdir()) == []
        assert "interrupted" not in capsys.readouterr().err


class TestAnInterruptAtTheInstallKeepsTheOutputs:
    """The job has run and its outputs are on this host. From the end of the
    collection until the install has finished, an interrupt keeps them."""

    def test_as_soon_as_they_are_collected(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, temporary
    ):
        outdir = tmp_path / "out"
        monkeypatch.setattr(sim_batch, "read_runner_identity", raise_interrupt)
        fake.outputs = _unit_outputs()

        run_interrupted(_request(tmp_path), _approvals(tmp_path), outdir)

        kept = kept_line(capsys.readouterr())
        assert_whole(kept, fake, outdir)
        assert list(temporary.iterdir()) == []
        assert list(outdir.iterdir()) == [kept]

    def test_during_a_units_copy(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, temporary
    ):
        """``u1`` is installed when ``u2``'s copy is cut short. The tree is
        kept beside the units, ``u1`` stays, and the cut-short ``u2`` is
        removed rather than left to pass for the unit's outputs."""
        outdir = tmp_path / "out"
        cut_short_the_unit_copy(monkeypatch, outdir / "u2")
        fake.outputs = two_units_outputs()

        run_interrupted(two_units(tmp_path), _approvals(tmp_path), outdir)

        captured = capsys.readouterr()
        kept = kept_line(captured)
        assert_whole(kept, fake, outdir)
        assert (outdir / "u1" / "out.txt").read_text(encoding="utf-8") == "made\n"
        assert not (outdir / "u2").exists()
        assert sorted(path.name for path in outdir.iterdir()) == [kept.name, "u1"]
        assert list(temporary.iterdir()) == []
        assert "incomplete" not in captured.err

    def test_a_cut_short_directory_that_cannot_be_removed_is_named(
        self,
        tmp_path,
        capsys,
        fake,
        no_local_run,
        monkeypatch,
        temporary,
        unprivileged,
        locked_dirs,
    ):
        """What the copy wrote includes a file in a read-only directory, so
        the unit directory cannot be removed either. It stays, and a line
        says it is incomplete."""
        outdir = tmp_path / "out"
        locked = outdir / "u2" / "locked"
        locked_dirs.append(locked)
        cut_short_the_unit_copy(
            monkeypatch, outdir / "u2", ("stdout.bin", "locked/deep.txt"), locked=locked
        )
        fake.outputs = two_units_outputs() | {"units/u2/locked/deep.txt": "deep\n"}

        run_interrupted(two_units(tmp_path), _approvals(tmp_path), outdir)

        captured = capsys.readouterr()
        kept = kept_line(captured)
        assert (
            f"klt sim: interrupted; the directory {str(outdir / 'u2')!r} is incomplete "
            "and could not be removed"
        ) in captured.err.splitlines()
        assert_whole(kept, fake, outdir)
        assert (outdir / "u2" / "locked" / "deep.txt").is_file()
        assert not (outdir / "u2" / "stdout.bin").exists()
        assert (outdir / "u1" / "out.txt").read_text(encoding="utf-8") == "made\n"
        assert list(temporary.iterdir()) == []

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_the_cli_prints_the_line_and_still_ends_interrupted(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, temporary, fmt
    ):
        """An interrupt has no envelope, under either format: stdout stays
        empty, the line is on stderr, and the interrupt still leaves ``klt
        sim`` for the process to end as an interrupted one."""
        outdir = tmp_path / "out"
        cut_short_the_unit_copy(monkeypatch, outdir / "u2")
        fake.outputs = two_units_outputs()

        with pytest.raises(KeyboardInterrupt):
            run_cli(
                two_units(tmp_path),
                _approvals(tmp_path),
                str(outdir),
                fmt,
                backend="batch",
            )

        assert_whole(kept_line(capsys.readouterr()), fake, outdir)

    @pytest.mark.parametrize(
        "taken", ["symlink-to-directory", "regular-file", "dangling-symlink"]
    )
    def test_a_tree_that_outdir_cannot_take_stays_where_it_was_collected(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, temporary, taken
    ):
        """The kept tree's name beside ``--outdir`` is someone else's. The
        tree is left where it was collected, in a scratch directory that is
        not removed, the line names that, and the entry is as it was."""
        outdir = tmp_path / "out"
        link_target = tmp_path / "target"
        if taken == "symlink-to-directory":
            link_target.mkdir()
            (link_target / "kept.txt").write_text("kept\n", encoding="utf-8")

        def take_the_name(tree: Path) -> None:
            theirs = outdir / tree.name
            if taken == "symlink-to-directory":
                theirs.symlink_to(link_target)
            else:
                block(theirs, taken)

        after_collection(monkeypatch, take_the_name)
        cut_short_the_unit_copy(monkeypatch, outdir / "u2")
        fake.outputs = two_units_outputs()

        run_interrupted(two_units(tmp_path), _approvals(tmp_path), outdir)

        kept = kept_line(capsys.readouterr())
        assert kept.parent.parent == temporary
        assert kept.parent.name.startswith("klt-sim-commands-")
        assert_complete(kept, fake.outputs)
        assert [path.name for path in temporary.iterdir()] == [kept.parent.name]
        assert_left_alone(outdir / kept.name, taken)
        assert sorted(path.name for path in outdir.iterdir()) == [kept.name, "u1"]


class TestAnInterruptWhileTheTreeIsKeptForARefusal:
    """A unit path taken while the job ran refuses the install, and the
    interrupt comes while the refusal keeps the tree. The tree ends up kept
    exactly once, where the line says, and no empty directory is left."""

    def test_before_the_rename_moved_the_tree(
        self,
        tmp_path,
        capsys,
        fake,
        no_local_run,
        monkeypatch,
        temporary,
        refused_install,
    ):
        """The name beside the units is claimed and the tree not yet in it.
        The claim is not left as an empty directory: it is released, and the
        tree is moved into it whole."""
        interrupt_the_rename(monkeypatch, after=False)
        fake.outputs = _unit_outputs()

        run_interrupted(_request(tmp_path), _approvals(tmp_path), refused_install)

        kept = kept_line(capsys.readouterr())
        assert_whole(kept, fake, refused_install)
        assert sorted(path.name for path in refused_install.iterdir()) == [
            kept.name,
            "u1",
        ]
        assert list(temporary.iterdir()) == []

    def test_after_the_rename_moved_the_tree(
        self,
        tmp_path,
        capsys,
        fake,
        no_local_run,
        monkeypatch,
        temporary,
        refused_install,
    ):
        """The tree is already at its destination: it is neither moved again
        nor removed, and the line names the destination."""
        interrupt_the_rename(monkeypatch, after=True)
        fake.outputs = _unit_outputs()

        run_interrupted(_request(tmp_path), _approvals(tmp_path), refused_install)

        kept = kept_line(capsys.readouterr())
        assert_whole(kept, fake, refused_install)
        assert sorted(path.name for path in refused_install.iterdir()) == [
            kept.name,
            "u1",
        ]
        assert list(temporary.iterdir()) == []

    def test_while_the_tree_is_copied_into_outdir(
        self,
        tmp_path,
        capsys,
        fake,
        no_local_run,
        monkeypatch,
        temporary,
        refused_install,
    ):
        """``--outdir`` is on another filesystem, so keeping the tree there
        is a copy, and it is cut short. The part that reached ``--outdir``
        is removed, the copy is made again and completes, and the line names
        the whole tree in ``--outdir``."""
        on_another_filesystem(monkeypatch, refused_install)
        cut_short_the_kept_copy(monkeypatch, times=1)
        fake.outputs = _unit_outputs()

        run_interrupted(_request(tmp_path), _approvals(tmp_path), refused_install)

        kept = kept_line(capsys.readouterr())
        assert_whole(kept, fake, refused_install)
        assert sorted(path.name for path in refused_install.iterdir()) == [
            kept.name,
            "u1",
        ]
        assert list(temporary.iterdir()) == []

    def test_while_that_copy_is_cut_short_again(
        self,
        tmp_path,
        capsys,
        fake,
        no_local_run,
        monkeypatch,
        temporary,
        refused_install,
    ):
        """Interrupted a second time, the copy is cut short again. Nothing is
        lost: the tree is still whole where it was collected, that scratch
        directory is kept, and the line says so."""
        on_another_filesystem(monkeypatch, refused_install)
        cut_short_the_kept_copy(monkeypatch, times=2)
        fake.outputs = _unit_outputs()

        run_interrupted(_request(tmp_path), _approvals(tmp_path), refused_install)

        kept = kept_line(capsys.readouterr())
        assert kept.parent.parent == temporary
        assert_complete(kept, fake.outputs)
        assert [path.name for path in refused_install.iterdir()] == ["u1"]
        assert [path.name for path in temporary.iterdir()] == [kept.parent.name]


class TestASecondInterruptWhileTheTreeIsKept:
    """The first interrupt comes at the install, so it is the interrupted
    run's own last step that moves the tree beside ``--outdir``; the second
    comes while it does."""

    def test_before_the_rename_moved_the_tree(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, temporary
    ):
        """The move is abandoned with the tree still where it was collected,
        the name it claimed in ``--outdir`` is released again, and the line
        names the scratch directory, which is kept."""
        outdir = tmp_path / "out"
        cut_short_the_unit_copy(monkeypatch, outdir / "u2")
        interrupt_the_rename(monkeypatch, after=False)
        fake.outputs = two_units_outputs()

        run_interrupted(two_units(tmp_path), _approvals(tmp_path), outdir)

        kept = kept_line(capsys.readouterr())
        assert kept.parent.parent == temporary
        assert_complete(kept, fake.outputs)
        assert [path.name for path in temporary.iterdir()] == [kept.parent.name]
        assert [path.name for path in outdir.iterdir()] == ["u1"]

    def test_after_the_rename_moved_the_tree(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, temporary
    ):
        """The tree is at its destination and stays there; only the scratch
        directory's leftovers go."""
        outdir = tmp_path / "out"
        cut_short_the_unit_copy(monkeypatch, outdir / "u2")
        interrupt_the_rename(monkeypatch, after=True)
        fake.outputs = two_units_outputs()

        run_interrupted(two_units(tmp_path), _approvals(tmp_path), outdir)

        kept = kept_line(capsys.readouterr())
        assert_whole(kept, fake, outdir)
        assert sorted(path.name for path in outdir.iterdir()) == [kept.name, "u1"]
        assert list(temporary.iterdir()) == []
