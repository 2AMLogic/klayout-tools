"""The command-list output directory as request input (issue #10280): the
runner created its directories with bare ``os.makedirs`` calls, so an
``--outdir`` that exists but cannot hold the report -- unwritable, a regular
file, or with a unit's path taken by something that is not a directory --
escaped ``klt sim`` as a ``PermissionError``/``FileExistsError`` traceback.
Every creation site is a ``SimError`` naming the path instead, raised before
any step runs: the top-level ``--outdir`` and each unit directory, serially
and across the unit pool, on batch at the failed-unit report and at the
collected-tree install, and an input's parent directory inside a unit. A unit
directory is still never reused: what a failed cleanup leaves behind is
refused, not run in.

Hermetic like ``tests/test_sim_commands.py``: local units run a real ``sh``
and the Spot transport is that suite's fake command runner. Every probe
unit's only approved step creates a sentinel file when it runs, so an absent
sentinel proves a refusal came before any step.
"""

from __future__ import annotations

import errno
import json
import shlex
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from klayout_tools.sim import SimError, run_sim
from test_sim_commands import SCRIPT, _approvals, _request, _unit_outputs, _write
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run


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


def probe_request(tmp_path: Path, *ids: str) -> tuple[str, str, Path]:
    """``(request, approvals, sentinel)``: every unit's only approved step
    creates ``sentinel`` when it runs, so an absent sentinel proves that no
    step did."""
    sentinel = tmp_path / "ran.txt"
    script = f"echo ran > {shlex.quote(str(sentinel))}"
    approvals = _write(
        tmp_path / "probe-approvals.json",
        {
            "schema_version": 1,
            "approvals": [
                {
                    "id": "probe",
                    "interpreter": "sh",
                    "allowed_arguments": [["-c", script]],
                }
            ],
        },
    )
    request = _write(
        tmp_path / "probe.json",
        {
            "commands": [
                {"id": ident, "argv": ["sh", "-c", script]} for ident in ids or ("u1",)
            ]
        },
    )
    return request, approvals, sentinel


def assert_refused_before_any_step(
    caught: pytest.ExceptionInfo[SimError], blocked: Path, sentinel: Path
) -> None:
    message = str(caught.value)
    assert message.startswith("cannot create output directory ")
    assert str(blocked) in message
    assert caught.value.code is None
    assert not sentinel.exists()


def blocked_unit_path(tmp_path: Path, kind: str) -> tuple[Path, Path]:
    """``(outdir, outdir / "u1")``: a writable ``--outdir`` whose unit's
    path is taken by something a unit directory cannot replace."""
    outdir = tmp_path / "out"
    outdir.mkdir()
    blocked = outdir / "u1"
    if kind == "regular-file":
        blocked.write_text("in the way\n", encoding="utf-8")
    else:
        blocked.symlink_to(tmp_path / "absent")
    return outdir, blocked


def assert_left_alone(blocked: Path, kind: str) -> None:
    if kind == "regular-file":
        assert blocked.read_text(encoding="utf-8") == "in the way\n"
    else:
        assert blocked.is_symlink()
        assert not blocked.exists()


class TestOutdirCannotBeCreated:
    """Every creation site raises ``SimError`` naming the path, before any
    step runs and with nothing uploaded that need not be."""

    @pytest.mark.parametrize("backend", ["local", "local-parallel"])
    def test_unwritable_outdir_names_a_unit_directory(
        self, tmp_path, readonly_outdir, backend
    ):
        """The existing directory passes the top-level check; the refusal is
        the first unit directory. Across the unit pool the ``SimError``
        crosses the thread boundary, naming exactly one unit."""
        request, approvals, sentinel = probe_request(tmp_path, "u1", "u2")

        with pytest.raises(SimError) as caught:
            run_sim(
                request,
                backend=backend,
                command_approvals=approvals,
                artifacts_dir=str(readonly_outdir),
            )

        unit_dirs = [str(readonly_outdir / ident) for ident in ("u1", "u2")]
        assert sum(unit_dir in str(caught.value) for unit_dir in unit_dirs) == 1
        assert isinstance(caught.value.__cause__, PermissionError)
        assert not sentinel.exists()
        assert list(readonly_outdir.iterdir()) == []

    @pytest.mark.parametrize("backend", ["local", "batch"])
    def test_outdir_regular_file_is_refused_before_anything_runs(
        self, tmp_path, fake, backend
    ):
        """An identity-independent creation failure, at the top-level
        ``--outdir``: nothing is uploaded."""
        blocked = tmp_path / "out"
        blocked.write_text("not a directory\n", encoding="utf-8")
        request, approvals, sentinel = probe_request(tmp_path)

        with pytest.raises(SimError) as caught:
            run_sim(
                request,
                backend=backend,
                command_approvals=approvals,
                artifacts_dir=str(blocked),
            )

        assert_refused_before_any_step(caught, blocked, sentinel)
        assert "the path exists but is not a directory" in str(caught.value)
        assert caught.value.__cause__.errno == errno.EEXIST
        assert blocked.read_text(encoding="utf-8") == "not a directory\n"
        assert fake.calls == []

    @pytest.mark.parametrize("kind", ["regular-file", "dangling-symlink"])
    def test_unit_path_taken_by_a_non_directory_is_refused(self, tmp_path, kind):
        """A writable ``--outdir`` whose unit's path cannot become a
        directory: the run stops there, and what took the path is left as
        is."""
        outdir, blocked = blocked_unit_path(tmp_path, kind)
        request, approvals, sentinel = probe_request(tmp_path)

        with pytest.raises(SimError) as caught:
            run_sim(
                request,
                backend="local",
                command_approvals=approvals,
                artifacts_dir=str(outdir),
            )

        assert_refused_before_any_step(caught, blocked, sentinel)
        assert "a file or symbolic link is in its place" in str(caught.value)
        assert [path.name for path in outdir.iterdir()] == ["u1"]
        assert_left_alone(blocked, kind)

    @pytest.mark.parametrize("stage", ["failed-job", "collected-tree"])
    def test_batch_report_or_install_on_a_unit_path_taken_by_a_file(
        self, tmp_path, fake, no_local_run, stage
    ):
        """Both batch paths that create a unit directory on this host: the
        failed-unit report after a failed job, and the install of a collected
        tree. The job was submitted; what took the path stays."""
        outdir, blocked = blocked_unit_path(tmp_path, "regular-file")
        if stage == "failed-job":
            fake.failures["job.json"] = fake_completed(
                returncode=1, stderr="AccessDenied"
            )
        else:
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

    def test_batch_install_into_an_unwritable_outdir(
        self, tmp_path, fake, no_local_run, readonly_outdir
    ):
        """The job succeeds; the collected tree cannot be installed."""
        fake.outputs = _unit_outputs()
        request, approvals, sentinel = probe_request(tmp_path)

        with pytest.raises(SimError) as caught:
            run_sim(
                request,
                backend="batch",
                command_approvals=approvals,
                artifacts_dir=str(readonly_outdir),
            )

        assert_refused_before_any_step(caught, readonly_outdir / "u1", sentinel)
        assert isinstance(caught.value.__cause__, PermissionError)
        assert len(fake.submissions()) == 1
        assert list(readonly_outdir.iterdir()) == []


def run_cli(request: str, approvals: str, outdir: str, fmt: str) -> int:
    """``klt sim <request> --backend local --outdir <outdir> --format <fmt>``."""
    return main(
        [
            "sim",
            request,
            "--backend",
            "local",
            "--outdir",
            outdir,
            "--format",
            fmt,
            "--command-approvals",
            approvals,
        ]
    )


def assert_cli_refused(captured, blocked: Path, fmt: str) -> None:
    """Exit already checked by the caller: empty stdout, no traceback, and
    one diagnostic naming ``blocked`` -- the envelope in JSON mode, the
    ``klt sim:`` line in text mode."""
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


class TestCliOutdirCannotBeCreated:
    """Exit 1, empty stdout, and the ``klt sim`` diagnostic on stderr -- the
    documented failure for a request, never a traceback."""

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_unwritable_outdir_is_the_error_envelope(
        self, tmp_path, capsys, readonly_outdir, fmt
    ):
        request, approvals, sentinel = probe_request(tmp_path)

        assert run_cli(request, approvals, str(readonly_outdir), fmt) == 1

        assert_cli_refused(capsys.readouterr(), readonly_outdir / "u1", fmt)
        assert not sentinel.exists()
        assert list(readonly_outdir.iterdir()) == []

    @pytest.mark.parametrize("fmt", ["json", "text"])
    def test_regular_file_outdir_is_the_error_envelope(self, tmp_path, capsys, fmt):
        blocked = tmp_path / "out"
        blocked.write_text("not a directory\n", encoding="utf-8")
        request, approvals, sentinel = probe_request(tmp_path)

        assert run_cli(request, approvals, str(blocked), fmt) == 1

        assert_cli_refused(capsys.readouterr(), blocked, fmt)
        assert not sentinel.exists()
        assert blocked.read_text(encoding="utf-8") == "not a directory\n"


def test_an_earlier_unit_directory_that_cannot_be_removed_is_never_reused(
    tmp_path, monkeypatch
):
    """The unit directory is recreated after a removal whose own errors are
    silent. Whatever survives that removal is refused, never run in: the
    earlier run's results must not pass for this one's."""
    outdir = tmp_path / "out"
    first = run_sim(
        _request(tmp_path),
        backend="local",
        command_approvals=_approvals(tmp_path),
        artifacts_dir=str(outdir),
    )
    assert first["status"] == "pass"
    stale = outdir / "u1" / "out.txt"
    request, approvals, sentinel = probe_request(tmp_path)
    monkeypatch.setattr(shutil, "rmtree", lambda *args, **kwargs: None)

    with pytest.raises(SimError) as caught:
        run_sim(
            request,
            backend="local",
            command_approvals=approvals,
            artifacts_dir=str(outdir),
        )

    assert str(outdir / "u1") in str(caught.value)
    assert "an earlier directory could not be removed" in str(caught.value)
    assert not sentinel.exists()
    assert stale.read_text().strip() == "made"


def test_an_input_nested_under_another_input_is_a_sim_error(tmp_path):
    """An input's parent directory is a creation of its own: ``a`` is a file
    by the time ``a/b`` needs it to be a directory."""
    (tmp_path / "a").write_text("flat\n")
    (tmp_path / "b").write_text("nested\n")
    request = _write(
        tmp_path / "req.json",
        {
            "commands": [
                {
                    "id": "u1",
                    "argv": ["sh", "-c", SCRIPT],
                    "inputs": ["a", {"path": "b", "name": "a/b"}],
                }
            ]
        },
    )

    with pytest.raises(SimError) as caught:
        run_sim(request, backend="local", command_approvals=_approvals(tmp_path))

    assert str(tmp_path / ".klt" / "sim" / "u1" / "a") in str(caught.value)
    assert not (tmp_path / ".klt" / "sim" / "u1" / "out.txt").exists()
