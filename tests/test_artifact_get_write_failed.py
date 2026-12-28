"""``klt artifact get REF -o OUT``: an ``OUT`` the OS will not let ``get``
write is the error envelope, not an ``OSError`` traceback (issue #10453).

A single-object ``get`` streams the object into a ``.klt-artifact-*.part``
file beside ``OUT`` and moves it into place once the bytes verify. The OS can
refuse that at three calls of ``artifact_objects.fetch_to`` -- creating
``OUT``'s directory, creating the ``.part`` file in it, and moving the
verified file over ``OUT`` -- and each used to end the run with a traceback:
exit ``1``, but an empty stdout and, for a JSON caller, no envelope to parse.
``get`` now reports all three as ``write_failed``, the code ``get --all``
already uses for an output it cannot write.

Every refusal here is the filesystem's own, nothing is patched: a mode-``0555``
directory (skipped for a user the mode does not stop, such as root), a regular
file where a parent directory is needed, and a directory where ``OUT`` goes.
The last two refuse root as well, so the handler is exercised on any worker.
The broker fixtures come from ``test_artifact_store``, which sits at its
file-size ceiling.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from test_artifact_store import REPO, _put, _run

# Fixtures pytest must find in *this* module's namespace: `broker` and `report`
# are requested by name below, `no_url_leak` is autouse (the secret-leak guard
# every artifact test runs under).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report

FORMATS = ["json", "text"]


@pytest.fixture
def sha256(broker, report: Path, tmp_path: Path, capsys) -> str:
    """The digest of ``report``, stored on the fake broker."""
    code, payload = _put(report, tmp_path / "m.json", capsys)
    assert code == 0
    return payload["entries"][0]["sha256"]


@pytest.fixture
def read_only(tmp_path: Path):
    """A mode-``0555`` directory holding one earlier file, ``kept``."""
    directory = tmp_path / "ro"
    directory.mkdir()
    (directory / "kept").write_bytes(b"earlier\n")
    directory.chmod(0o555)
    try:
        if os.access(directory, os.W_OK):
            pytest.skip("this user can write to a mode-0555 directory")
        yield directory
    finally:
        directory.chmod(0o755)


def _get(sha256: str, out: Path, capsys, fmt: str, *extra: str) -> tuple[int, str, str]:
    return _run(
        ["artifact", "get", sha256, "-o", str(out), "--repo", REPO]
        + ["--format", fmt, *extra],
        capsys,
    )


def _assert_write_failed(
    result: tuple[int, str, str], fmt: str, out: Path, reason: int
) -> None:
    """Exit ``1``, nothing on stdout, and stderr is the one ``write_failed``
    diagnostic: in JSON the error envelope, in text one ``klt artifact get:``
    line. Both name ``OUT`` as it was given and the OS reason."""
    code, stdout, err = result
    assert code == 1
    assert stdout == ""
    if fmt == "json":
        envelope = json.loads(err)
        assert set(envelope) == {"schema_version", "error"}
        assert envelope["schema_version"] == 1
        error = envelope["error"]
        assert error["command"] == "artifact get"
        assert error["code"] == "write_failed"
        message = error["message"]
    else:
        (line,) = err.splitlines()
        assert line.startswith("klt artifact get: ")
        message = line.removeprefix("klt artifact get: ")
    assert message == f"cannot write {out}: {os.strerror(reason)}"


def _part_files(root: Path) -> list[Path]:
    return list(root.rglob(".klt-artifact-*"))


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("leaf", ["out", "sub/out"])
def test_an_unwritable_output_directory_is_write_failed(
    sha256, read_only, tmp_path, capsys, fmt, leaf
):
    """``out``: the directory does not take the ``.part`` file. ``sub/out``:
    it does not take the missing parent either, which fails a call earlier."""
    out = read_only / leaf

    result = _get(sha256, out, capsys, fmt)

    _assert_write_failed(result, fmt, out, errno.EACCES)
    assert [path.name for path in read_only.iterdir()] == ["kept"]
    assert not _part_files(tmp_path)


@pytest.mark.parametrize("fmt", FORMATS)
def test_force_leaves_an_existing_output_it_cannot_replace(
    sha256, read_only, tmp_path, capsys, fmt
):
    out = read_only / "kept"

    result = _get(sha256, out, capsys, fmt, "--force")

    _assert_write_failed(result, fmt, out, errno.EACCES)
    assert out.read_bytes() == b"earlier\n"
    assert not _part_files(tmp_path)


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_file_where_a_parent_directory_is_needed_is_write_failed(
    sha256, tmp_path, capsys, fmt
):
    """Refused while creating ``OUT``'s directory, before any ``.part`` file
    exists."""
    blocker = tmp_path / "blocker"
    blocker.write_bytes(b"a file, not a directory\n")
    out = blocker / "sub" / "out"

    result = _get(sha256, out, capsys, fmt)

    _assert_write_failed(result, fmt, out, errno.ENOTDIR)
    assert blocker.read_bytes() == b"a file, not a directory\n"
    assert not _part_files(tmp_path)


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_directory_where_the_output_goes_is_write_failed_with_force(
    sha256, tmp_path, capsys, fmt
):
    """Refused at the last step: the object was fetched and verified into the
    ``.part`` file, which cannot be moved over a directory and is removed."""
    out = tmp_path / "restored"
    out.mkdir()
    (out / "kept").write_bytes(b"earlier\n")

    result = _get(sha256, out, capsys, fmt, "--force")

    _assert_write_failed(result, fmt, out, errno.EISDIR)
    assert [path.name for path in out.iterdir()] == ["kept"]
    assert (out / "kept").read_bytes() == b"earlier\n"
    assert not _part_files(tmp_path)
