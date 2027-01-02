"""``klt artifact put --manifest``: a manifest that cannot be written is the
``put`` error envelope, not an ``OSError`` traceback (issue #10432).

``put`` stores every file first and merges the manifest last, so a manifest
whose directory refused the write used to leave the objects stored and end
the run with a ``PermissionError`` traceback: exit ``1``, but an empty stdout
and, for a JSON caller, no envelope to parse. ``artifact_objects.add_entries``
now reports either write failure -- creating the temporary file beside the
manifest, or replacing the manifest with it -- as ``ArtifactError`` code
``write_failed``, the code ``get --all`` already uses for an output it cannot
write; the manifest is left as it was and the temporary file is removed.

The failures are injected at the ``os.open`` that creates the temporary file
and at ``os.replace``, not a mode-``0555`` directory: a worker whose user can
write to such a directory anyway (root, an ACL, some filesystems) would see
these pass or fail by accident. The broker fixtures come from
``test_artifact_store``, which sits at its file-size ceiling.

The manifest is also the public half of a stored artifact, so the write must
not narrow who can read it (issue #12598). The temporary file used to come
from ``tempfile.mkstemp``, which makes a private ``0600`` file, and the move
carried that mode onto the manifest: a new manifest was owner-only under any
umask, and a merge reset one a teammate had opened up. A new manifest now has
the mode of any file created beside it, and a merge keeps the mode of the
manifest it replaces. The umask cases run ``klt`` as a process of its own,
started under that umask, so the umask of the test process is never set.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools.artifact_manifest_write import write_manifest
from test_artifact_store import REPO, _key, _run, _sha
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report

KLT = [sys.executable, "-m", "klayout_tools.cli"]
TIMEOUT = 120
posix_modes = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")


def _committed_manifest(tmp_path: Path) -> Path:
    """A valid manifest in a directory of its own, which a failed ``put``
    must leave byte for byte and with the mode it had: one set here, so that
    it is not the mode a new file would get."""
    directory = tmp_path / "manifests"
    directory.mkdir()
    manifest = directory / "m.json"
    manifest.write_text('{"schema_version": 1, "entries": []}\n')
    manifest.chmod(0o640)
    return manifest


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _names(manifest: Path) -> list[str]:
    return [entry["name"] for entry in json.loads(manifest.read_text())["entries"]]


def _other(tmp_path: Path) -> Path:
    """A second file to put, so that a merge has an entry to add."""
    path = tmp_path / "other.json"
    path.write_bytes(b'{"status": "dirty"}\n')
    return path


def _refuse_temporary_file(
    monkeypatch: pytest.MonkeyPatch, directory: Path
) -> list[str]:
    """Make every file asked to be created in ``directory`` fail to be; the
    paths refused so far."""
    real = os.open
    refused: list[str] = []

    def refuse(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        inside = os.path.dirname(os.path.abspath(path)) == str(directory)
        if flags & os.O_CREAT and inside:
            refused.append(os.fspath(path))
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", refuse)
    return refused


def _refuse_replace(
    monkeypatch: pytest.MonkeyPatch, manifest: Path
) -> list[tuple[Path, bool]]:
    """Make every move of a file over ``manifest`` fail; each ``(temporary
    file, whether it existed when the move was refused)``."""
    real = os.replace
    refused: list[tuple[Path, bool]] = []

    def replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(dst) == str(manifest):
            refused.append((Path(src), os.path.exists(src)))
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    return refused


def _put(path: Path, manifest: Path, capsys, fmt: str) -> tuple[int, str, str]:
    return _run(
        [
            "artifact",
            "put",
            str(path),
            "--manifest",
            str(manifest),
            "--repo",
            REPO,
            "--format",
            fmt,
        ],
        capsys,
    )


def _assert_write_failed(err: str, fmt: str, manifest: Path) -> None:
    """stderr is the one ``write_failed`` diagnostic: in JSON the error
    envelope, in text one ``klt artifact put:`` line. Both name the manifest
    as it was given on the command line, and the OS reason."""
    if fmt == "json":
        envelope = json.loads(err)
        assert set(envelope) == {"schema_version", "error"}
        assert envelope["schema_version"] == 1
        error = envelope["error"]
        assert error["command"] == "artifact put"
        assert error["code"] == "write_failed"
        message = error["message"]
    else:
        (line,) = err.splitlines()
        assert line.startswith("klt artifact put: ")
        message = line.removeprefix("klt artifact put: ")
    assert str(manifest) in message
    assert "Permission denied" in message


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_manifest_directory_refusing_the_temporary_file_is_write_failed(
    broker, report, tmp_path, capsys, monkeypatch, fmt
):
    """The temporary file cannot be created: nothing is written beside the
    manifest, which is left as it was."""
    manifest = _committed_manifest(tmp_path)
    original, mode = manifest.read_bytes(), manifest.stat().st_mode
    refused = _refuse_temporary_file(monkeypatch, manifest.parent)

    code, out, err = _put(report, manifest, capsys, fmt)

    assert code == 1 and out == ""
    [tmp] = map(Path, refused)  # the write was attempted, and refused
    assert tmp.parent == manifest.parent
    assert tmp.name.startswith(".manifest-") and tmp.name.endswith(".tmp")
    assert manifest.read_bytes() == original
    assert manifest.stat().st_mode == mode
    assert os.listdir(manifest.parent) == ["m.json"]
    _assert_write_failed(err, fmt, manifest)


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_manifest_that_cannot_be_replaced_is_write_failed(
    broker, report, tmp_path, capsys, monkeypatch, fmt
):
    """The temporary file exists and holds the merged manifest when the move
    over the manifest is refused: it is removed, and the manifest is left as
    it was."""
    manifest = _committed_manifest(tmp_path)
    original, mode = manifest.read_bytes(), manifest.stat().st_mode
    refused = _refuse_replace(monkeypatch, manifest)

    code, out, err = _put(report, manifest, capsys, fmt)

    assert code == 1 and out == ""
    [(tmp, existed)] = refused
    assert existed and tmp.parent == manifest.parent
    assert tmp.name.startswith(".manifest-") and tmp.name.endswith(".tmp")
    assert not tmp.exists()
    assert manifest.read_bytes() == original
    assert manifest.stat().st_mode == mode
    assert os.listdir(manifest.parent) == ["m.json"]
    _assert_write_failed(err, fmt, manifest)


def test_an_os_error_without_an_errno_still_names_its_reason(
    broker, report, tmp_path, capsys, monkeypatch
):
    """An ``OSError`` built from a bare message has no ``strerror``: the
    diagnostic carries that message, not ``None``."""
    manifest = _committed_manifest(tmp_path)

    def replace(*args: Any, **kwargs: Any) -> None:
        raise OSError("volume went away")

    monkeypatch.setattr(os, "replace", replace)

    code, out, err = _put(report, manifest, capsys, "text")

    assert code == 1 and out == ""
    assert err == (
        f"klt artifact put: cannot write manifest {manifest}: volume went away\n"
    )


def test_the_files_are_stored_before_the_manifest_write_is_attempted(
    broker, report, tmp_path, capsys
):
    """The files are stored first, so a manifest that cannot be written
    leaves them in the store: once it can be, the same ``put`` records them
    without sending them again."""
    manifest = _committed_manifest(tmp_path)
    with pytest.MonkeyPatch.context() as refused_by:
        _refuse_temporary_file(refused_by, manifest.parent)
        code, _, _ = _put(report, manifest, capsys, "json")

    assert code == 1
    assert broker.objects == {
        _key(REPO, _sha(report.read_bytes())): report.read_bytes()
    }
    uploads = sum(1 for method, _, _ in broker.requests if method == "PUT")

    code, out, _ = _put(report, manifest, capsys, "json")

    assert code == 0
    payload = json.loads(out)
    assert [obj["uploaded"] for obj in payload["objects"]] == [False]
    assert json.loads(manifest.read_text())["entries"] == payload["entries"]
    assert sum(1 for method, _, _ in broker.requests if method == "PUT") == uploads


def test_a_manifest_path_that_is_a_directory_is_write_failed(tmp_path):
    """Only a regular file has a mode to keep. Anything else is written as a
    new manifest is, and a directory refuses the move: ``write_failed``, with
    nothing left beside it."""
    target = tmp_path / "manifests" / "m.json"
    target.mkdir(parents=True)

    with pytest.raises(store.ArtifactError) as refused:
        write_manifest(str(target), {"schema_version": 1, "entries": []})

    assert refused.value.code == "write_failed"
    assert str(target) in str(refused.value)
    assert os.listdir(target.parent) == ["m.json"] and os.listdir(target) == []


@posix_modes
def test_a_new_manifest_has_the_mode_of_a_file_created_beside_it(
    broker, report, tmp_path, capsys
):
    """Whatever this process's umask is: the manifest ``put`` creates is as
    readable as a file written next to it, not owner-only."""
    directory = tmp_path / "manifests"
    directory.mkdir()
    manifest, beside = directory / "m.json", directory / "plain.txt"
    beside.write_text("")

    code, _, _ = _put(report, manifest, capsys, "json")

    assert code == 0
    assert _mode(manifest) == _mode(beside)
    assert _names(manifest) == ["report.json"]
    assert sorted(os.listdir(directory)) == ["m.json", "plain.txt"]


@posix_modes
@pytest.mark.parametrize("mode", [0o664, 0o640, 0o600], ids="{:04o}".format)
def test_a_merge_keeps_the_mode_of_the_manifest_it_replaces(
    broker, report, tmp_path, capsys, mode
):
    """The merged manifest is a new file moved over the old one, and has the
    old one's mode: wider or narrower than this process would create."""
    manifest = _committed_manifest(tmp_path)
    assert _put(report, manifest, capsys, "json")[0] == 0
    manifest.chmod(mode)

    code, _, _ = _put(_other(tmp_path), manifest, capsys, "json")

    assert code == 0
    assert _mode(manifest) == mode
    assert _names(manifest) == ["report.json", "other.json"]
    assert os.listdir(manifest.parent) == ["m.json"]


@posix_modes
@pytest.mark.parametrize(
    ("umask", "before", "after"),
    [
        pytest.param(0o002, None, 0o664, id="new-under-0002"),
        pytest.param(0o022, None, 0o644, id="new-under-0022"),
        pytest.param(0o077, None, 0o600, id="new-under-0077"),
        pytest.param(0o077, 0o664, 0o664, id="0664-under-0077"),
        pytest.param(0o002, 0o640, 0o640, id="0640-under-0002"),
        pytest.param(0o002, 0o600, 0o600, id="0600-under-0002"),
    ],
)
def test_the_manifest_mode_of_a_put_started_under_a_umask(
    broker, report, tmp_path, capsys, umask, before, after
):
    """The table of issue #12598, each row a ``klt artifact put`` process
    started under ``umask`` against this test's broker, beside a plain file
    created under the same umask. A manifest that is not there yet comes out
    with the plain file's mode; one that is keeps the mode it had (``before``)
    and gains the entry."""
    directory = tmp_path / "manifests"
    directory.mkdir()
    manifest, beside = directory / "m.json", directory / "plain.txt"
    names = ["other.json"]
    if before is not None:
        assert _put(report, manifest, capsys, "json")[0] == 0
        manifest.chmod(before)
        names.insert(0, "report.json")
    create = "import sys; open(sys.argv[1], 'w').close()"
    put = ["artifact", "put", str(_other(tmp_path)), "--manifest", str(manifest)]

    subprocess.run(
        [sys.executable, "-c", create, str(beside)],
        check=True,
        umask=umask,
        timeout=TIMEOUT,
    )
    done = subprocess.run(
        [*KLT, *put, "--repo", REPO, "--format", "json"],
        capture_output=True,
        text=True,
        umask=umask,
        timeout=TIMEOUT,
    )

    assert (done.returncode, done.stderr) == (0, ""), done
    assert "fake0secret" not in done.stdout
    assert _mode(beside) == 0o666 & ~umask
    assert _mode(manifest) == after
    assert _names(manifest) == names
    assert sorted(os.listdir(directory)) == ["m.json", "plain.txt"]
