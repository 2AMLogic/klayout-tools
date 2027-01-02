"""Input identity and output permissions for klt restore-cells."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from helpers.posix_acl import set_named_group_acl
from klayout_tools import restore_cells, signoff_publish
from klayout_tools.cli import main
from klayout_tools.restore_cells import RestoreCellsError, run_restore_cells
from test_restore_cells import _SOURCE, _argv, _merge


@pytest.mark.parametrize("target", ["source", "merged", "symlink", "hardlink"])
def test_refuse_output_aliases(tmp_path, target):
    merged = tmp_path / "merged.gds"
    source = tmp_path / "source.gds"
    source.write_bytes(_SOURCE)
    merged.write_bytes(_SOURCE + bytes(32))
    out = tmp_path / f"{target}.gds"
    if target == "symlink":
        out.symlink_to(source)
    elif target == "hardlink":
        out.hardlink_to(merged)
    with pytest.raises(RestoreCellsError, match="--output must differ"):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert source.read_bytes() == _SOURCE
    assert merged.read_bytes() == _SOURCE + bytes(32)


@pytest.mark.parametrize("moved", ["source", "merged"])
@pytest.mark.parametrize("new_revision", [False, True])
def test_input_moved_onto_output_survives(
    tmp_path, monkeypatch, capsys, moved, new_revision
):
    merged, source, out = (
        tmp_path / s for s in ("merged.gds", "source.gds", "out.gds")
    )
    source.write_bytes(_SOURCE)
    _merge(tmp_path, source, merged)
    capsys.readouterr()
    path = source if moved == "source" else merged
    original = path.read_bytes()
    # The source is finished after the splice. KLayout reopens the merge
    # for verification, so move that file after the first layout read.
    operation = "_splice" if moved == "source" else "load_layout"
    read = getattr(restore_cells, operation)

    def move_after_read(*args, **kwargs):
        result = read(*args, **kwargs)
        if not out.exists():
            path.rename(out)
            if new_revision:
                path.write_bytes(b"new revision")
        return result

    monkeypatch.setattr(restore_cells, operation, move_after_read)
    assert main([*_argv(merged, source, out), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "--output must differ" in json.loads(captured.err)["error"]["message"]
    assert out.read_bytes() == original
    if new_revision:
        assert path.read_bytes() == b"new revision"
    else:
        assert not path.exists()
    assert not list(tmp_path.glob(".klt-restore-*"))


@pytest.fixture
def output_paths(tmp_path):
    merged, source, out = (
        tmp_path / s for s in ("merged.gds", "source.gds", "out.gds")
    )
    merged.write_bytes(_SOURCE)
    source.write_bytes(_SOURCE)
    out.write_bytes(b"previous result")
    return merged, source, out


@pytest.mark.parametrize("via_link", [False, True])
def test_invalid_output_parent_cannot_be_normalized_away(
    output_paths, capsys, via_link
):
    merged, source, out = output_paths
    requested = out.parent / "missing" / ".." / out.name
    if via_link:
        requested = out.with_name("link.gds")
        requested.symlink_to("missing/../out.gds")
    assert main([*_argv(merged, source, requested), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert str(requested) in json.loads(captured.err)["error"]["message"]
    assert out.read_bytes() == b"previous result"
    assert not requested.exists()
    assert requested.is_symlink() == via_link


def test_read_only_output_is_not_replaced(output_paths, capsys):
    merged, source, out = output_paths
    out.chmod(0o444)
    try:
        if os.access(out, os.W_OK):
            pytest.skip("this account can write a read-only file")
        assert main([*_argv(merged, source, out), "--format", "json"]) == 1
        captured = capsys.readouterr()
        assert not captured.out
        assert str(out) in json.loads(captured.err)["error"]["message"]
        assert out.read_bytes() == b"previous result"
    finally:
        out.chmod(0o600)


def test_write_access_check_does_not_truncate_output(output_paths, monkeypatch):
    merged, source, out = output_paths

    def fail_replace(staged, destination, **kwargs):
        assert Path(destination).name == out.name
        raise OSError("rename refused")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(RestoreCellsError, match="rename refused"):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert out.read_bytes() == b"previous result"


def test_current_input_name_still_protected(output_paths, monkeypatch):
    merged, source, out = output_paths
    verify = restore_cells._verify

    def change_source(*args):
        verify(*args)
        source.unlink()
        source.symlink_to(out)

    monkeypatch.setattr(restore_cells, "_verify", change_source)
    with pytest.raises(RestoreCellsError, match="--output must differ"):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert source.read_bytes() == out.read_bytes() == b"previous result"


@pytest.mark.parametrize("existing", [False, True])
def test_concurrent_output_survives_verification(output_paths, monkeypatch, existing):
    merged, source, out = output_paths
    if not existing:
        out.unlink()
    verify = restore_cells._verify

    def change_output(*args):
        verify(*args)
        other = out.with_name("other.gds")
        other.write_bytes(b"other output")
        other.replace(out)

    monkeypatch.setattr(restore_cells, "_verify", change_output)
    with pytest.raises(RestoreCellsError, match="destination changed"):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert out.read_bytes() == b"other output"


@pytest.mark.skipif(
    not hasattr(os, "O_PATH") and not hasattr(os, "O_SEARCH"),
    reason="requires search-only directory handles",
)
def test_publish_without_directory_read_access(output_paths):
    merged, source, out = output_paths
    directory = out.parent / "drop"
    directory.mkdir()
    destination = out.rename(directory / out.name)
    directory.chmod(0o300)
    try:
        if os.access(directory, os.R_OK):
            pytest.skip("this account can read a write-only directory")
        assert main(_argv(merged, source, destination)) == 0
        assert destination.read_bytes() == _SOURCE
    finally:
        directory.chmod(0o700)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes and umask")
@pytest.mark.parametrize(
    ("mode", "mask"), [(0o600, 0o022), (0o640, 0o077), (0o200, 0o022)]
)
def test_replacement_preserves_output_permissions(output_paths, mode, mask):
    merged, source, out = output_paths
    out.chmod(mode)
    link = out.with_name("link.gds")
    link.symlink_to(out.name)
    previous = os.umask(mask)
    try:
        assert main(_argv(merged, source, link)) == 0
    finally:
        os.umask(previous)
    assert link.is_symlink()
    assert stat.S_IMODE(out.stat().st_mode) == mode
    out.chmod(0o600)
    assert out.read_bytes() == _SOURCE


@pytest.mark.parametrize("different_default", [False, True])
def test_replacement_retains_named_group_acl(output_paths, different_default):
    merged, source, out = output_paths
    set_named_group_acl(out, 42000)
    acl = os.getxattr(out, "system.posix_acl_access")
    if different_default:
        set_named_group_acl(out.parent, 42002, "system.posix_acl_default")
    assert main(_argv(merged, source, out)) == 0
    assert out.read_bytes() == _SOURCE
    assert os.getxattr(out, "system.posix_acl_access") == acl


def test_replacement_does_not_inherit_new_readers(output_paths):
    merged, source, out = output_paths
    set_named_group_acl(out.parent, 42002, "system.posix_acl_default")
    if "system.posix_acl_access" in os.listxattr(out):
        os.removexattr(out, "system.posix_acl_access")
    out.chmod(0o640)
    assert main(_argv(merged, source, out)) == 0
    assert out.read_bytes() == _SOURCE
    assert stat.S_IMODE(out.stat().st_mode) == 0o640
    assert "system.posix_acl_access" not in os.listxattr(out)


def test_failed_acl_copy_keeps_previous_output(output_paths, monkeypatch, capsys):
    merged, source, out = output_paths
    set_named_group_acl(out, 42000)
    acl = os.getxattr(out, "system.posix_acl_access")

    def deny_acl(*args):
        raise PermissionError("cannot copy ACL")

    monkeypatch.setattr(os, "setxattr", deny_acl)
    assert main([*_argv(merged, source, out), "--format", "json"]) == 1
    assert "cannot copy ACL" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert out.read_bytes() == b"previous result"
    assert os.getxattr(out, "system.posix_acl_access") == acl
    assert not list(out.parent.glob(".klt-restore-*"))


def test_incompatible_native_acl_refused_before_writing(output_paths, monkeypatch):
    merged, source, out = output_paths
    previous = out.stat()

    def native_acl(fd):
        return b"explicit" if os.path.samestat(os.fstat(fd), previous) else b"inherited"

    def unexpected_write(*args):
        pytest.fail("wrote layout data with a different ACL")

    monkeypatch.setattr(signoff_publish, "_native_acl", native_acl)
    monkeypatch.setattr(restore_cells, "_splice", unexpected_write)
    with pytest.raises(RestoreCellsError, match="different access permissions"):
        run_restore_cells(str(merged), str(source), str(out), cells=["MACRO"])
    assert out.read_bytes() == b"previous result"
    assert not list(out.parent.glob(".klt-restore-*"))


def test_valid_link_to_a_new_output(output_paths):
    merged, source, out = output_paths
    link = out.with_name("link.gds")
    link.symlink_to("new.gds")
    assert main(_argv(merged, source, link)) == 0
    assert link.is_symlink()
    assert link.read_bytes() == _SOURCE


def test_retargeted_link_does_not_publish_to_either_file(output_paths, monkeypatch):
    merged, source, out = output_paths
    link = out.with_name("link.gds")
    link.symlink_to(out.name)
    other = out.with_name("other.gds")
    splice = restore_cells._splice

    def retarget(*args):
        read = splice(*args)
        link.unlink()
        link.symlink_to(other.name)
        return read

    monkeypatch.setattr(restore_cells, "_splice", retarget)
    with pytest.raises(RestoreCellsError, match="--output changed"):
        run_restore_cells(str(merged), str(source), str(link), cells=["MACRO"])
    assert out.read_bytes() == b"previous result"
    assert not other.exists()
    assert not list(out.parent.glob(".klt-restore-*"))
