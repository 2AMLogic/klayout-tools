"""A command-list batch job's collected outputs outlive a copy that fails
(issue #10402).

``tests/test_sim_commands_outdir_batch.py`` covers a unit destination that
is refused at the install. The next step can fail too: the copy of a unit's
collected outputs into its directory, part-way, on a full disk. The job has
run by then, and a command list has no ``--resume`` or ``--attach``. So the
collected tree is kept exactly as for a refusal, the cut-short unit
directory is removed rather than left to pass for the unit's outputs, and
the error names the directory, the cause and where the tree is.

Keeping the tree is a copy of its own when ``--outdir`` is on another
filesystem, and that copy can stop part-way as well. What it wrote is then
removed, the tree goes to a temporary directory instead, and an entry that
already had the kept tree's name is never touched.

The copies fail for real: a collected file this identity cannot read stops
``shutil.copytree`` after it has copied the rest. Only the filesystem
boundary is simulated, by failing renames into ``--outdir`` with ``EXDEV``
as the kernel does across filesystems.

An interrupt where that copy fails is handled the same way, for the
directory (issue #10566); what happens to the tree is
``tests/test_sim_commands_interrupt.py``'s.
"""

from __future__ import annotations

import errno
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from klayout_tools import sim_batch
from klayout_tools.sim import SimError, run_sim
from klayout_tools.sim_errors import ensure_fresh_dir
from test_sim_commands import SCRIPT, _approvals, _request, _unit_outputs, _write
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run
from test_sim_commands_outdir import run_cli
from test_sim_commands_outdir_batch import (
    assert_ran_once_and_kept,
    block,
    cli_message,
    kept_tree,
)

REMOVED = "; the incomplete directory was removed; the batch job had already run"
LEFT = "; the directory is incomplete and could not be removed; the batch job"


@pytest.fixture
def unprivileged(tmp_path: Path) -> None:
    """Skip where this identity reads a mode-``0`` file (root): the copies
    here fail on one, and a privileged run must not pass without it."""
    probe = tmp_path / "probe"
    probe.write_text("probe\n", encoding="utf-8")
    probe.chmod(0)
    try:
        probe.read_text(encoding="utf-8")
    except PermissionError:
        return
    finally:
        probe.unlink()
    pytest.skip("this identity reads a mode-0 file (root)")


@pytest.fixture
def temporary(tmp_path: Path, monkeypatch) -> Path:
    """The system temporary directory for this test, so a tree kept there
    can be found."""
    path = tmp_path / "tmp"
    path.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


@pytest.fixture
def locked_dirs() -> Iterator[list[Path]]:
    """Directories a test made read-only, made writable again afterwards."""
    locked: list[Path] = []
    try:
        yield locked
    finally:
        for path in locked:
            if path.is_dir():
                path.chmod(0o755)


def after_collection(monkeypatch, then: Callable[[Path], None]) -> None:
    """Call ``then(collected)`` once the job's outputs are collected and
    before they are installed."""
    collect = sim_batch.collect_outputs

    def collect_then(config, job_id, destination):
        collect(config, job_id, destination)
        then(Path(destination))

    monkeypatch.setattr(sim_batch, "collect_outputs", collect_then)


def on_another_filesystem(monkeypatch, outdir: Path) -> None:
    """Make ``outdir`` behave as a directory on a filesystem of its own:
    a rename into it fails with ``EXDEV``."""
    rename = os.rename

    def cross_device(src, dst, **kwargs):
        if Path(dst).parent == outdir:
            raise OSError(errno.EXDEV, os.strerror(errno.EXDEV), str(src), 0, str(dst))
        return rename(src, dst, **kwargs)

    monkeypatch.setattr(os, "rename", cross_device)


def outputs(*, wave_in: str = "u1") -> dict[str, str]:
    """One unit's collected outputs, with a ``wave.raw`` in ``wave_in``."""
    return _unit_outputs() | {f"units/{wave_in}/wave.raw": "wave\n"}


def copy_failed(tmp_path: Path, outdir: Path, request: str | None = None) -> SimError:
    with pytest.raises(SimError) as caught:
        run_sim(
            request or _request(tmp_path),
            backend="batch",
            command_approvals=_approvals(tmp_path),
            artifacts_dir=str(outdir),
        )
    assert str(caught.value).startswith("cannot copy collected outputs into ")
    assert caught.value.code is None
    return caught.value


class TestCollectedTreeOutlivesAFailedCopy:
    """The unit destination is accepted and the copy into it then fails."""

    def test_a_copy_that_fails_part_way_keeps_the_whole_tree(
        self, tmp_path, fake, no_local_run, monkeypatch, unprivileged
    ):
        """``u1`` is installed, then ``u2``'s copy stops short of one file.
        The whole tree is kept beside the units, ``u1`` stays installed, and
        the cut-short ``u2`` is removed."""
        outdir = tmp_path / "out"
        after_collection(
            monkeypatch, lambda tree: (tree / "units/u2/wave.raw").chmod(0)
        )
        fake.outputs = outputs(wave_in="u2") | {
            name.replace("/u1/", "/u2/"): content
            for name, content in _unit_outputs(out="second\n").items()
        }
        unit = {"argv": ["sh", "-c", SCRIPT], "outputs": ["out.txt"]}
        request = _write(
            tmp_path / "req.json",
            {"commands": [{"id": "u1", **unit}, {"id": "u2", **unit}]},
        )

        error = copy_failed(tmp_path, outdir, request)

        message = str(error)
        assert os.strerror(errno.EACCES) in message
        assert REMOVED in message
        assert " more)" not in message
        assert isinstance(error.__cause__, SimError)
        assert isinstance(error.__cause__.__cause__, shutil.Error)
        kept = assert_ran_once_and_kept(fake, message, outdir / "u2")
        assert kept.parent == outdir
        assert (kept / "units/u2/out.txt").read_text(encoding="utf-8") == "second\n"
        assert (kept / "units/u2/wave.raw").stat().st_size == len("wave\n")
        assert (outdir / "u1" / "out.txt").read_text(encoding="utf-8") == "made\n"
        assert sorted(path.name for path in outdir.iterdir()) == [kept.name, "u1"]

    @pytest.mark.parametrize(
        ("unreadable", "counted"),
        [(["wave.raw", "stdout.bin"], True), ([""], False)],
        ids=["two-files", "the-unit-directory"],
    )
    def test_the_message_gives_one_cause_and_counts_the_rest(
        self,
        tmp_path,
        fake,
        no_local_run,
        monkeypatch,
        unprivileged,
        unreadable,
        counted,
    ):
        """``shutil.copytree`` reports every entry it could not copy as one
        list. The message carries the first and a count, never the list; a
        unit directory that cannot be read at all is a single cause."""
        outdir = tmp_path / "out"
        after_collection(
            monkeypatch,
            lambda tree: [(tree / "units/u1" / name).chmod(0) for name in unreadable],
        )
        fake.outputs = outputs()

        message = str(copy_failed(tmp_path, outdir))

        assert os.strerror(errno.EACCES) in message
        assert (" (and 1 more)" + REMOVED in message) is counted
        assert REMOVED in message
        assert "[(" not in message
        kept = kept_tree(message)
        (kept / "units/u1").chmod(0o755)
        assert (kept / "units/u1/out.txt").read_text(encoding="utf-8") == "made\n"
        assert [path.name for path in outdir.iterdir()] == [kept.name]

    def test_a_cut_short_directory_that_cannot_be_removed_is_named_incomplete(
        self, tmp_path, fake, no_local_run, monkeypatch, unprivileged, locked_dirs
    ):
        """What the copy made before it failed includes a file in a
        read-only directory, so removing the unit directory fails as well.
        It stays, and the message says it is incomplete."""
        outdir = tmp_path / "out"

        def lock(tree: Path) -> None:
            (tree / "units/u1/wave.raw").chmod(0)
            (tree / "units/u1/locked").chmod(0o555)
            locked_dirs.extend([tree / "units/u1/locked", outdir / "u1/locked"])

        after_collection(monkeypatch, lock)
        fake.outputs = outputs() | {"units/u1/locked/deep.txt": "deep\n"}

        message = str(copy_failed(tmp_path, outdir))

        assert LEFT in message
        kept = assert_ran_once_and_kept(fake, message, outdir / "u1")
        assert kept.parent == outdir
        locked_dirs.append(kept / "units/u1/locked")
        assert (outdir / "u1/locked/deep.txt").read_text(encoding="utf-8") == "deep\n"
        assert not (outdir / "u1/wave.raw").exists()

    def test_without_a_tree_to_keep_the_copy_failure_is_reported_alone(
        self, tmp_path, unprivileged
    ):
        source = tmp_path / "source"
        source.mkdir()
        (source / "wave.raw").write_text("wave\n", encoding="utf-8")
        (source / "wave.raw").chmod(0)
        unit_dir = tmp_path / "out" / "u1"

        with pytest.raises(SimError) as caught:
            ensure_fresh_dir(str(unit_dir), source=str(source))

        message = str(caught.value)
        assert message.startswith(
            f"cannot copy collected outputs into {str(unit_dir)!r}"
        )
        assert message.endswith("; the incomplete directory was removed")
        assert not unit_dir.exists()

    def test_without_a_tree_to_keep_an_interrupt_is_only_re_raised(
        self, tmp_path, capsys, monkeypatch
    ):
        """No job's collected outputs are behind this directory -- a local
        unit's, or a failed batch unit's report -- so an interrupt there
        removes nothing it would not have removed, and says nothing
        (issue #10566)."""

        def interrupt(*_args, **_kwargs):
            raise KeyboardInterrupt

        monkeypatch.setattr(shutil, "rmtree", interrupt)
        with pytest.raises(KeyboardInterrupt):
            ensure_fresh_dir(str(tmp_path / "out" / "u1"))

        captured = capsys.readouterr()
        assert captured.out == captured.err == ""

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_the_cli_exits_1_with_the_envelope_and_the_outputs_kept(
        self, tmp_path, capsys, fake, no_local_run, monkeypatch, unprivileged, fmt
    ):
        outdir = tmp_path / "out"
        after_collection(
            monkeypatch, lambda tree: (tree / "units/u1/wave.raw").chmod(0)
        )
        fake.outputs = outputs()

        exit_code = run_cli(
            _request(tmp_path), _approvals(tmp_path), str(outdir), fmt, backend="batch"
        )

        assert exit_code == 1
        message = cli_message(capsys.readouterr(), fmt)
        assert "cannot copy collected outputs into " in message
        assert REMOVED in message
        kept = assert_ran_once_and_kept(fake, message, outdir / "u1")
        # Issue #11288: the run had started, so its error is saved beside them.
        names = sorted(path.name for path in outdir.iterdir())
        assert names == [kept.name, "report.json"]
        assert '"error"' in (outdir / "report.json").read_text()


class TestKeptTreeOnAnotherFilesystem:
    """``--outdir`` is not on the temporary directory's filesystem, so the
    tree is kept there by copying it. Each run is refused at the install by
    a file that took the unit's path while the job ran."""

    def refused(self, tmp_path: Path, outdir: Path) -> str:
        with pytest.raises(SimError) as caught:
            run_sim(
                _request(tmp_path),
                backend="batch",
                command_approvals=_approvals(tmp_path),
                artifacts_dir=str(outdir),
            )
        return str(caught.value)

    def test_a_copy_that_completes_keeps_the_tree_in_outdir(
        self, tmp_path, fake, no_local_run, monkeypatch, temporary
    ):
        """The copy is the whole tree, and a link in it is copied as the
        link it is, never as what it points at."""
        outdir = tmp_path / "out"
        outdir.mkdir()
        on_another_filesystem(monkeypatch, outdir)
        elsewhere = tmp_path / "elsewhere.txt"
        elsewhere.write_text("not the job's\n", encoding="utf-8")

        def block_and_link(tree: Path) -> None:
            block(outdir / "u1", "regular-file")
            (tree / "units/u1/link").symlink_to(elsewhere)

        after_collection(monkeypatch, block_and_link)
        fake.outputs = outputs()

        message = self.refused(tmp_path, outdir)

        kept = assert_ran_once_and_kept(fake, message, outdir / "u1")
        assert kept.parent == outdir
        assert (kept / "units/u1/wave.raw").read_text(encoding="utf-8") == "wave\n"
        assert os.readlink(kept / "units/u1/link") == str(elsewhere)
        assert "incomplete" not in message
        assert list(temporary.iterdir()) == []

    def test_a_copy_that_stops_part_way_is_removed_from_outdir(
        self, tmp_path, fake, no_local_run, monkeypatch, temporary, unprivileged
    ):
        """The tree goes to the temporary directory whole, and the part of
        it that reached ``--outdir`` does not stay there to pass for it."""
        outdir = tmp_path / "out"
        outdir.mkdir()
        on_another_filesystem(monkeypatch, outdir)

        def block_and_cut_short(tree: Path) -> None:
            block(outdir / "u1", "regular-file")
            (tree / "units/u1/wave.raw").chmod(0)

        after_collection(monkeypatch, block_and_cut_short)
        fake.outputs = outputs()

        message = self.refused(tmp_path, outdir)

        kept = assert_ran_once_and_kept(fake, message, outdir / "u1")
        assert temporary in kept.parents
        assert (kept / "units/u1/wave.raw").stat().st_size == len("wave\n")
        assert "incomplete" not in message
        assert [path.name for path in outdir.iterdir()] == ["u1"]

    def test_a_partial_copy_that_cannot_be_removed_is_named(
        self,
        tmp_path,
        fake,
        no_local_run,
        monkeypatch,
        temporary,
        unprivileged,
        locked_dirs,
    ):
        outdir = tmp_path / "out"
        outdir.mkdir()
        on_another_filesystem(monkeypatch, outdir)

        def block_and_lock(tree: Path) -> None:
            block(outdir / "u1", "regular-file")
            (tree / "units/u1/wave.raw").chmod(0)
            (tree / "units/u1/locked").chmod(0o555)
            partial = outdir / tree.name / "units/u1/locked"
            locked_dirs.extend([tree / "units/u1/locked", partial])

        after_collection(monkeypatch, block_and_lock)
        fake.outputs = outputs() | {"units/u1/locked/deep.txt": "deep\n"}

        message = self.refused(tmp_path, outdir)

        kept = assert_ran_once_and_kept(fake, message, outdir / "u1")
        locked_dirs.append(kept / "units/u1/locked")
        assert temporary in kept.parents
        partial = outdir / kept.name
        assert message.endswith(
            f"were kept in {str(kept)!r} "
            f"(an incomplete copy was left in {str(partial)!r})"
        )
        assert (partial / "units/u1/locked/deep.txt").is_file()
        assert not (partial / "units/u1/wave.raw").exists()

    @pytest.mark.parametrize("taken", ["directory", "regular-file", "dangling-symlink"])
    def test_an_entry_that_already_has_the_kept_name_is_left_alone(
        self, tmp_path, fake, no_local_run, monkeypatch, temporary, taken
    ):
        """Only a directory this run created is ever removed. Whatever has
        the kept tree's name already is not this run's, on any filesystem:
        it stays as it was and the tree goes to the temporary directory."""
        outdir = tmp_path / "out"
        outdir.mkdir()
        theirs: list[Path] = []

        def block_and_take_the_name(tree: Path) -> None:
            block(outdir / "u1", "regular-file")
            theirs.append(outdir / tree.name)
            if taken == "directory":
                theirs[0].mkdir()
                (theirs[0] / "theirs.txt").write_text("theirs\n", encoding="utf-8")
            else:
                block(theirs[0], taken)

        after_collection(monkeypatch, block_and_take_the_name)
        fake.outputs = outputs()

        message = self.refused(tmp_path, outdir)

        kept = assert_ran_once_and_kept(fake, message, outdir / "u1")
        assert temporary in kept.parents
        assert "incomplete" not in message
        if taken == "directory":
            assert [path.name for path in theirs[0].iterdir()] == ["theirs.txt"]
        elif taken == "regular-file":
            assert theirs[0].read_text(encoding="utf-8") == "in the way\n"
        else:
            assert theirs[0].is_symlink() and not theirs[0].exists()
