"""The deck output directory as request input (issue #9320): ``--outdir``
naming a path that exists but is not a directory -- a dangling symlink, a
regular file -- is a ``SimError`` at the directory-creation boundary, so
``klt sim`` reports it through its error envelope instead of dying on the
``FileExistsError`` that ``os.makedirs(..., exist_ok=True)`` lets through; a
fresh path and a symlink to an existing directory keep accepting unit
outputs; and the artifact install of an off-host run shares the boundary.

Issue #10266 adds the per-unit boundary: an ``--outdir`` that exists but
cannot hold a unit directory -- unwritable, or with the unit's path taken by
something that is not a directory -- is the same structured failure, raised
before any engine starts.

The CLI cases drive the real entry point (``klayout_tools.cli.main``) through
the real dispatcher with nothing mocked -- the only stand-in is the
deterministic stub engine of ``tests/test_sim_decks.py``; the off-host cases
add that suite's in-memory fleet and transport fakes, so nothing here touches
AWS, SSH or S3.
"""

from __future__ import annotations

import errno
import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_decks as sd
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError, ensure_outdir
from test_sim_decks import (
    _FakeFleet,
    _FakeRemoteLauncher,
    batch_deck_request,
    deck_request,
    install_fake_batch,
    install_fake_remote,
    remote_deck_request,
    run_local,
    write_request,
)


def dangling_symlink(tmp_path: Path, name: str = "dangling") -> tuple[Path, Path]:
    """``<name>`` -> ``<name>-target`` (absent): a path that is neither a
    directory nor absent, which is what ``exist_ok=True`` does not cover."""
    link, target = tmp_path / name, tmp_path / f"{name}-target"
    link.symlink_to(target)
    return link, target


@pytest.fixture
def readonly_outdir(tmp_path: Path) -> Iterator[Path]:
    """``<tmp_path>/out``: an existing directory this test identity cannot
    create a unit directory in. Mode bits alone do not establish that (root
    writes through ``0o555``), so the fixture probes with a real creation
    attempt and skips where it succeeds -- a privileged run then never passes
    without having exercised the denial."""
    outdir = tmp_path / "out"
    outdir.mkdir()
    outdir.chmod(0o555)
    try:
        (outdir / ".probe").touch()
    except PermissionError:
        pass
    else:
        (outdir / ".probe").unlink()
        outdir.chmod(0o755)
        pytest.skip("this identity writes into a mode-0555 directory (root)")
    try:
        yield outdir
    finally:
        outdir.chmod(0o755)


def run_cli(tmp_path: Path, outdir: str, fmt: str = "json") -> int:
    """``klt sim <request> --backend local --outdir <outdir> --format <fmt>``."""
    return main(
        [
            "sim",
            str(write_request(tmp_path, deck_request(tmp_path))),
            "--backend",
            "local",
            "--outdir",
            outdir,
            "--format",
            fmt,
        ]
    )


def staged_unit_tree(tmp_path: Path) -> Path:
    """A fresh collection directory holding one unit's tree."""
    collected = tmp_path / "collected"
    (collected / "tt_27c").mkdir(parents=True)
    (collected / "tt_27c" / "stdout.bin").write_bytes(b"pulled\n")
    return collected


class TestCliOutdirIsNotADirectory:
    """Exit 1, empty stdout, and the ``klt sim`` diagnostic on stderr -- the
    documented failure for a request, never a traceback."""

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_dangling_symlink_is_a_sim_error(self, tmp_path, capsys, fmt):
        link, target = dangling_symlink(tmp_path)

        assert run_cli(tmp_path, str(link), fmt) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Traceback" not in captured.err
        if fmt == "json":
            # The whole of stderr is the one envelope.
            envelope = json.loads(captured.err)
            assert envelope["schema_version"] == 1
            assert envelope["error"]["command"] == "sim"
            assert str(link) in envelope["error"]["message"]
        else:
            assert captured.err.startswith("klt sim: ")
            assert str(link) in captured.err
        # Refused, never repaired: the link survives and nothing is created.
        assert link.is_symlink()
        assert not target.exists()
        assert not target.is_symlink()

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_regular_file_is_the_same_structured_failure(self, tmp_path, capsys, fmt):
        blocked = tmp_path / "blocked"
        blocked.write_text("not a directory\n", encoding="utf-8")

        assert run_cli(tmp_path, str(blocked), fmt) == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Traceback" not in captured.err
        if fmt == "json":
            envelope = json.loads(captured.err)
            assert envelope["schema_version"] == 1
            assert envelope["error"]["command"] == "sim"
            assert str(blocked) in envelope["error"]["message"]
        else:
            assert captured.err.startswith("klt sim: ")
            assert str(blocked) in captured.err
        assert blocked.read_text(encoding="utf-8") == "not a directory\n"

    @pytest.mark.parametrize("kind", ["fresh", "symlink-to-directory"])
    def test_fresh_path_and_directory_symlink_accept_outputs(
        self, tmp_path, capsys, kind
    ):
        real = tmp_path / "real"
        outdir = real
        if kind == "symlink-to-directory":
            real.mkdir()
            outdir = tmp_path / "linked"
            outdir.symlink_to(real, target_is_directory=True)

        assert run_cli(tmp_path, str(outdir)) == 0

        report = json.loads(capsys.readouterr().out)
        assert report["status"] == "pass"
        assert report["passed"] == 2
        for name in (
            "tt_27c/stdout.bin",
            "tt_27c/out/measure.raw",
            "ss_125c/stdout.bin",
        ):
            assert (real / name).is_file()


def assert_refused_before_any_engine(
    captured, fmt: str, outdir: Path, blocked: Path, left: list[str]
) -> None:
    """Exit already checked by the caller: the refusal is the envelope (or
    the text diagnostic), it names ``blocked``, and ``outdir`` still holds
    exactly ``left`` -- no unit directory, so no engine ever ran."""
    assert captured.out == ""
    assert "Traceback" not in captured.err
    if fmt == "json":
        envelope = json.loads(captured.err)
        assert envelope["schema_version"] == 1
        assert envelope["error"]["command"] == "sim"
        assert str(blocked) in envelope["error"]["message"]
    else:
        assert captured.err.startswith("klt sim: ")
        assert str(blocked) in captured.err
    assert sorted(path.name for path in outdir.iterdir()) == left


class TestCliUnitDirectoryCannotBeCreated:
    """Issue #10266: the top-level ``--outdir`` passes ``ensure_outdir`` when
    it exists, so the failure used to escape at the per-unit ``os.makedirs``
    as a ``PermissionError`` traceback. It is the same structured failure
    now, and no engine starts."""

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_readonly_outdir_is_a_sim_error(
        self, tmp_path, capsys, readonly_outdir, fmt
    ):
        assert run_cli(tmp_path, str(readonly_outdir), fmt) == 1

        assert_refused_before_any_engine(
            capsys.readouterr(), fmt, readonly_outdir, readonly_outdir / "tt_27c", []
        )

    @pytest.mark.parametrize("fmt", ["json", "text"])
    @pytest.mark.parametrize("kind", ["regular-file", "dangling-symlink"])
    def test_unit_path_taken_by_a_non_directory_is_the_same_failure(
        self, tmp_path, capsys, fmt, kind
    ):
        """A writable ``--outdir`` whose first unit's path cannot become a
        directory: the run stops there, and what took the path is left as is."""
        outdir = tmp_path / "out"
        outdir.mkdir()
        if kind == "regular-file":
            blocked = outdir / "tt_27c"
            blocked.write_text("not a directory\n", encoding="utf-8")
        else:
            blocked, target = dangling_symlink(outdir, "tt_27c")

        assert run_cli(tmp_path, str(outdir), fmt) == 1

        assert_refused_before_any_engine(
            capsys.readouterr(), fmt, outdir, blocked, ["tt_27c"]
        )
        if kind == "regular-file":
            assert blocked.read_text(encoding="utf-8") == "not a directory\n"
        else:
            assert blocked.is_symlink()
            assert not target.exists()


class TestRunSimOutdir:
    def test_dangling_symlink_raises_sim_error_keeping_the_mkdir_cause(self, tmp_path):
        link, target = dangling_symlink(tmp_path)
        write_request(tmp_path, deck_request(tmp_path))

        with pytest.raises(SimError, match="cannot create output directory") as caught:
            sim.run_sim(
                str(tmp_path / "request.json"),
                backend="local",
                artifacts_dir=str(link),
            )

        assert str(link) in str(caught.value)
        assert isinstance(caught.value.__cause__, OSError)
        assert caught.value.code is None
        assert link.is_symlink()
        assert not target.exists()

    @pytest.mark.parametrize("backend", ["local", "local-parallel"])
    def test_readonly_outdir_names_the_unit_directory_and_keeps_the_cause(
        self, tmp_path, readonly_outdir, backend
    ):
        """Both in-process dispatches (issue #10266): serial, and across the
        unit pool, where the ``SimError`` must cross the thread boundary.
        Exactly one unit's directory is named -- the first in request order
        serially, whichever unit the pool observed failing first."""
        request = deck_request(tmp_path)
        write_request(tmp_path, request)

        with pytest.raises(SimError, match="cannot create output directory") as caught:
            sim.run_sim(
                str(tmp_path / "request.json"),
                backend=backend,
                artifacts_dir=str(readonly_outdir),
            )

        unit_dirs = [str(readonly_outdir / deck["id"]) for deck in request["decks"]]
        message = str(caught.value)
        assert sum(unit_dir in message for unit_dir in unit_dirs) == 1
        assert isinstance(caught.value.__cause__, PermissionError)
        assert caught.value.code is None
        assert list(readonly_outdir.iterdir()) == []

    @pytest.mark.parametrize("kind", ["regular-file", "dangling-symlink"])
    def test_unit_path_taken_by_a_non_directory_is_refused_before_any_engine(
        self, tmp_path, kind
    ):
        outdir = tmp_path / "out"
        outdir.mkdir()
        if kind == "regular-file":
            blocked = outdir / "tt_27c"
            blocked.write_text("not a directory\n", encoding="utf-8")
        else:
            blocked, target = dangling_symlink(outdir, "tt_27c")
        write_request(tmp_path, deck_request(tmp_path))

        with pytest.raises(SimError, match="cannot create output directory") as caught:
            sim.run_sim(
                str(tmp_path / "request.json"),
                backend="local",
                artifacts_dir=str(outdir),
            )

        assert str(blocked) in str(caught.value)
        assert "the path exists but is not a directory" in str(caught.value)
        assert caught.value.__cause__.errno == errno.EEXIST
        if kind == "regular-file":
            assert blocked.read_text(encoding="utf-8") == "not a directory\n"
        else:
            assert blocked.is_symlink()
            assert not target.exists()
        assert [path.name for path in outdir.iterdir()] == ["tt_27c"]


class TestEnsureOutdir:
    def test_a_regular_file_in_a_parents_place_reports_the_os_reason(self, tmp_path):
        """Not only ``EEXIST``: any creation failure names the path and
        keeps the operating system's reason, cause intact."""
        blocked = tmp_path / "blocked"
        blocked.write_text("not a directory\n", encoding="utf-8")

        with pytest.raises(SimError, match="cannot create output directory") as caught:
            ensure_outdir(str(blocked / "sub"))

        assert str(blocked / "sub") in str(caught.value)
        assert "Not a directory" in str(caught.value)
        assert caught.value.__cause__.errno == errno.ENOTDIR
        assert blocked.read_text(encoding="utf-8") == "not a directory\n"


class TestInstallUnitTrees:
    """The off-host analogue: collected unit trees are installed through the
    same creation boundary."""

    def test_dangling_outdir_symlink_is_a_sim_error(self, tmp_path):
        link, target = dangling_symlink(tmp_path)
        collected = staged_unit_tree(tmp_path)

        with pytest.raises(SimError, match="cannot create output directory") as caught:
            sd._install_unit_trees(
                [{"id": "tt_27c"}], outdir=str(link), source_root=str(collected)
            )

        assert str(link) in str(caught.value)
        assert isinstance(caught.value.__cause__, OSError)
        assert link.is_symlink()
        assert not target.exists()

    def test_symlink_to_a_directory_installs_through_the_link(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "linked"
        link.symlink_to(real, target_is_directory=True)
        collected = staged_unit_tree(tmp_path)

        sd._install_unit_trees(
            [{"id": "tt_27c"}], outdir=str(link), source_root=str(collected)
        )

        assert (real / "tt_27c" / "stdout.bin").read_bytes() == b"pulled\n"

    def test_clearing_without_a_unit_tree_needs_no_directory(self, tmp_path):
        """``source_root=None`` only clears stale unit trees: a run that
        collected nothing keeps succeeding on an unusable outdir."""
        link, _ = dangling_symlink(tmp_path)

        sd._install_unit_trees([{"id": "tt_27c"}], outdir=str(link), source_root=None)

        assert link.is_symlink()


class TestBatchCollection:
    def test_collected_unit_trees_hit_the_same_boundary(self, tmp_path, monkeypatch):
        """A finished job whose unit trees cannot be installed is the same
        structured failure, raised before its report is delivered."""
        link, target = dangling_symlink(tmp_path)
        install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))

        with pytest.raises(SimError, match="cannot create output directory") as caught:
            run_local(tmp_path, batch_deck_request(tmp_path), outdir="dangling")

        assert str(link) in str(caught.value)
        assert isinstance(caught.value.__cause__, OSError)
        assert link.is_symlink()
        assert not target.exists()


class TestRemoteRecovery:
    def test_failed_recovery_on_an_unusable_outdir_still_reports(
        self, tmp_path, monkeypatch
    ):
        """Recovery never raises: an install that cannot create the outdir is
        recorded on the units, under the transport failure that stays
        authoritative."""
        from klayout_tools import remote_transport

        link, target = dangling_symlink(tmp_path)
        install_fake_remote(monkeypatch, tmp_path)

        def failing_run(**kwargs):
            raise remote_transport.RemoteTransportError("ssh went away")

        def partial_pull(*, local_artifacts_dir, **kwargs):
            unit_dir = os.path.join(local_artifacts_dir, "tt_27c")
            os.makedirs(unit_dir, exist_ok=True)
            with open(os.path.join(unit_dir, "stdout.bin"), "wb") as handle:
                handle.write(b"partial\n")

        monkeypatch.setattr(sd.remote_transport, "run_remote_job", failing_run)
        monkeypatch.setattr(sd.remote_transport, "pull_artifacts", partial_pull)
        report = run_local(tmp_path, remote_deck_request(tmp_path), outdir="dangling")

        assert report["status"] == "error"
        assert _FakeRemoteLauncher.last_instance.terminated is True
        message = report["units"][0]["diagnostics"][0]["message"]
        assert "ssh went away" in message
        assert "artifact recovery failed" in message
        assert "cannot create output directory" in message
        assert str(link) in message
        assert "no unit streams were recovered" in message
        assert link.is_symlink()
        assert not target.exists()
