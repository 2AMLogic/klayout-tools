"""``klt gen cmos_row``: what a failed run leaves behind."""

import errno
import io
import json
import os
import struct
import subprocess
import sys

import pytest

from cmos_row_cli_support import CORPUS, read_top, run_row, snapshot, write_params
from klayout_tools import gen_cmos_row, signoff_publish
from klayout_tools.cli import main

OUTPUTS = ("row.gds", "row.row.json")


def publish_nand2(tmp_path, capsys):
    """A previous pair in ``out/``, with fixed times, and the arguments for it."""
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    args = ("--pdk", "sky130", "-o", out_dir / "row.gds")
    first = write_params(tmp_path, "sky130", "nand2", "first.json")
    code, out = run_row(capsys, "--params", first, *args)
    assert code == 0, out.err
    for name in OUTPUTS:
        os.utime(out_dir / name, ns=(1_000_000_000, 1_000_000_000))
    return out_dir, args


def state(directory):
    """Bytes, identity and modification time of every entry."""
    return {
        path.name: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
        for path in directory.iterdir()
    }


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize("destination", OUTPUTS)
@pytest.mark.parametrize("moved", ["params", "netlist"])
def test_an_input_moved_onto_a_destination_is_kept(
    moved, destination, existing, tmp_path, capsys, monkeypatch
):
    if existing:
        out_dir, _ = publish_nand2(tmp_path, capsys)
    else:
        out_dir = tmp_path / "out"
        out_dir.mkdir()
    netlist = tmp_path / "in.spice"
    netlist.write_bytes((CORPUS / "sky130.spice").read_bytes())
    params = write_params(tmp_path, "sky130", "inv", netlist=str(netlist))
    source = {"params": params, "netlist": netlist}[moved]
    content = source.read_bytes()
    expected = {**snapshot(out_dir), destination: content}
    build = gen_cmos_row._build

    def move_then_build(*args):
        source.replace(out_dir / destination)
        return build(*args)

    monkeypatch.setattr(gen_cmos_row, "_build", move_then_build)
    code, out = run_row(
        capsys, "--params", params, "--pdk", "sky130", "-o", out_dir / "row.gds"
    )
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "invalid_params"
    assert snapshot(out_dir) == expected


@pytest.mark.parametrize("busy", [1, 2])
def test_busy_backups_after_delivery_only_warn(busy, tmp_path, capsys, monkeypatch):
    out_dir, args = publish_nand2(tmp_path, capsys)
    before = snapshot(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    unlink = os.unlink
    leftovers = []

    def busy_backup(name, **kwargs):
        path = out_dir / name
        if path.name.startswith(".klt-") and path.exists() and len(leftovers) < busy:
            leftovers.append(path)
            raise OSError(errno.EBUSY, "Device or resource busy")
        unlink(name, **kwargs)

    monkeypatch.setattr(os, "unlink", busy_backup)
    code, out = run_row(capsys, "--params", other, *args)
    assert code == 0, out.err
    assert out.out == (out_dir / "row.row.json").read_text()
    loaded, top = read_top(out_dir / "row.gds")
    assert top.name == json.loads(out.out)["cell"] == "inv"
    assert "write_failed" not in out.err
    assert len(leftovers) == busy
    published = {out_dir / name for name in OUTPUTS}
    assert set(out_dir.iterdir()) == published | set(leftovers)
    for path in leftovers:
        assert str(path) in out.err
        assert path.read_bytes() in before.values()
    assert out.err.count("klt: warning:") == busy


class _FullDisk(io.StringIO):
    """Takes the result into its buffer and fails to flush it."""

    def flush(self):
        # The layout writer flushes an untouched stdout first; that is harmless.
        if self.tell():
            raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("format", ["json", "text"])
def test_an_undeliverable_result_restores_the_pair(
    format, tmp_path, capsys, monkeypatch
):
    out_dir, args = publish_nand2(tmp_path, capsys)
    before = state(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", _FullDisk())
        code = main(
            ["gen", "cmos_row", "--params", str(other), "--format", format]
            + [str(arg) for arg in args]
        )
    assert code == 1
    error = capsys.readouterr().err
    assert "could not write <stdout>: No space left on device" in error
    assert state(out_dir) == before


def run_process(params, args, stdout):
    command = [sys.executable, "-m", "klayout_tools.cli", "gen", "cmos_row"]
    command += ["--params", str(params), "--format", "json", *map(str, args)]
    return subprocess.run(command, stdout=stdout, stderr=subprocess.PIPE, timeout=120)


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_a_full_stdout_is_a_structured_write_failure(tmp_path, capsys):
    out_dir, args = publish_nand2(tmp_path, capsys)
    before = state(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    with open("/dev/full", "wb") as full:
        result = run_process(other, args, full)
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stderr)["error"]["code"] == "write_failed"
    assert state(out_dir) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX pipe semantics")
def test_a_departed_reader_still_publishes(tmp_path, capsys):
    out_dir, args = publish_nand2(tmp_path, capsys)
    other = write_params(tmp_path, "sky130", "inv")
    read, write = os.pipe()
    os.close(read)
    try:
        result = run_process(other, args, write)
    finally:
        os.close(write)
    assert result.returncode == 0, result.stderr
    assert json.loads((out_dir / "row.row.json").read_text())["cell"] == "inv"


def refuse_links(*args, **kwargs):
    raise OSError(errno.EPERM, "Operation not permitted")


def fail_report_rename(monkeypatch):
    replace = os.replace

    def full_disk(source, destination, **kwargs):
        if str(destination).endswith(".row.json"):
            raise OSError(errno.ENOSPC, "No space left on device")
        replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", full_disk)


@pytest.mark.parametrize("copy_backup", [False, True])
def test_different_inherited_access_refuses_the_pair(
    copy_backup, tmp_path, capsys, monkeypatch
):
    out_dir, args = publish_nand2(tmp_path, capsys)
    before = state(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    report = (out_dir / "row.row.json").stat()

    def native_acl(fd):
        # Only the report has a file-specific grant. The sibling files
        # inherit the directory's permissions, as on Windows and macOS.
        return b"explicit" if os.path.samestat(os.fstat(fd), report) else b"inherited"

    monkeypatch.setattr(signoff_publish, "_native_acl", native_acl)
    if copy_backup:
        monkeypatch.setattr(os, "link", refuse_links)
    code, out = run_row(capsys, "--params", other, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert "row.row.json" in out.err
    assert state(out_dir) == before


@pytest.mark.skipif(sys.platform not in ("win32", "darwin"), reason="native ACLs")
@pytest.mark.parametrize("name", OUTPUTS)
def test_file_specific_grant_survives_a_refused_replacement(name, tmp_path, capsys):
    out_dir, args = publish_nand2(tmp_path, capsys)
    target = out_dir / name
    with target.open("rb") as handle:
        inherited = signoff_publish._native_acl(handle.fileno())
    if sys.platform == "win32":
        grant = ["icacls", target, "/grant", "*S-1-1-0:(R)"]
    else:
        grant = ["chmod", "+a", "everyone allow read", target]
    subprocess.run(grant, check=True)
    with target.open("rb") as handle:
        acl = signoff_publish._native_acl(handle.fileno())
    assert acl != inherited
    before = state(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    code, out = run_row(capsys, "--params", other, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert name in out.err
    assert state(out_dir) == before
    with target.open("rb") as handle:
        assert signoff_publish._native_acl(handle.fileno()) == acl


def set_named_group_acl(path, gid, attribute="system.posix_acl_access"):
    """Install a Linux POSIX ACL with a read grant for a single named group."""
    if sys.platform != "linux":
        pytest.skip("requires Linux POSIX ACL xattrs")
    # Linux's POSIX ACL xattr format, version 2. The owning group has no grant
    # even though the ACL mask makes the group mode bits read as r--.
    undefined = 0xFFFFFFFF
    entries = [
        (0x01, 6, undefined),  # user::rw-
        (0x04, 0, undefined),  # group::---
        (0x08, 4, gid),  # group:<gid>:r--
        (0x10, 4, undefined),  # mask::r--
        (0x20, 0, undefined),  # other::---
    ]
    acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *e) for e in entries)
    try:
        os.setxattr(path, attribute, acl)
    except OSError as exc:
        if exc.errno == errno.ENOTSUP:
            pytest.skip("the test filesystem does not support POSIX ACLs")
        raise


def access_acls(out_dir):
    return {
        name: os.getxattr(out_dir / name, "system.posix_acl_access") for name in OUTPUTS
    }


@pytest.fixture
def shared_pair(tmp_path, capsys):
    out_dir, args = publish_nand2(tmp_path, capsys)
    for gid, name in enumerate(OUTPUTS, 42000):
        set_named_group_acl(out_dir / name, gid)
    return out_dir, ("--params", write_params(tmp_path, "sky130", "inv"), *args)


def test_changed_pair_retains_its_named_access_acls(shared_pair, capsys):
    out_dir, args = shared_pair
    before = snapshot(out_dir)
    acls = access_acls(out_dir)
    code, out = run_row(capsys, *args)
    assert code == 0, out.err
    assert json.loads(out.out)["cell"] == "inv"
    after = snapshot(out_dir)
    assert set(after) == set(OUTPUTS)
    assert all(after[name] != before[name] for name in OUTPUTS)
    assert access_acls(out_dir) == acls


def test_copy_rollback_restores_the_layout_access_acl(shared_pair, capsys, monkeypatch):
    out_dir, args = shared_pair
    acls = access_acls(out_dir)
    before = snapshot(out_dir)
    layout = out_dir / "row.gds"
    previous = layout.stat()
    monkeypatch.setattr(os, "link", refuse_links)
    fail_report_rename(monkeypatch)
    code, out = run_row(capsys, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert "No space left on device" in out.err
    assert layout.stat().st_ino != previous.st_ino
    assert layout.stat().st_mtime_ns == previous.st_mtime_ns
    assert snapshot(out_dir) == before
    assert access_acls(out_dir) == acls


def test_an_unwritable_report_acl_keeps_both_originals(
    shared_pair, capsys, monkeypatch
):
    out_dir, args = shared_pair
    before = state(out_dir)
    acls = access_acls(out_dir)
    setxattr = os.setxattr

    def deny_report_acl(fd, attribute, value):
        if value == acls["row.row.json"]:
            raise PermissionError(errno.EACCES, "cannot set report ACL")
        setxattr(fd, attribute, value)

    monkeypatch.setattr(os, "setxattr", deny_report_acl)
    code, out = run_row(capsys, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert "cannot set report ACL" in out.err
    assert state(out_dir) == before
    assert access_acls(out_dir) == acls


def test_replacement_excludes_a_new_directory_default_acl(tmp_path, capsys):
    out_dir, args = publish_nand2(tmp_path, capsys)
    set_named_group_acl(out_dir, 42002, "system.posix_acl_default")
    for name in OUTPUTS:
        path = out_dir / name
        if "system.posix_acl_access" in os.listxattr(path):
            os.removexattr(path, "system.posix_acl_access")
        path.chmod(0o640)
    other = write_params(tmp_path, "sky130", "inv")
    code, out = run_row(capsys, "--params", other, *args)
    assert code == 0, out.err
    for name in OUTPUTS:
        assert "system.posix_acl_access" not in os.listxattr(out_dir / name)
        assert (out_dir / name).stat().st_mode & 0o777 == 0o640


@pytest.mark.skipif(os.name == "nt", reason="POSIX sticky directories")
@pytest.mark.parametrize("why", ["no hard links", "another user in a sticky dir"])
def test_an_unlinkable_file_is_copied_with_its_times(
    why, tmp_path, capsys, monkeypatch
):
    out_dir, args = publish_nand2(tmp_path, capsys)
    before = snapshot(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    if why == "no hard links":
        monkeypatch.setattr(os, "link", refuse_links)
    else:
        out_dir.chmod(0o1777)
        stranger = os.geteuid() + 1
        monkeypatch.setattr(os, "geteuid", lambda: stranger)
        monkeypatch.setattr(os, "link", lambda *a, **k: pytest.fail("linked"))
    fail_report_rename(monkeypatch)
    code, out = run_row(capsys, "--params", other, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert snapshot(out_dir) == before
    assert (out_dir / "row.gds").stat().st_mtime_ns == 1_000_000_000


def test_a_linked_file_that_cannot_be_kept_is_not_replaced(
    tmp_path, capsys, monkeypatch
):
    out_dir, args = publish_nand2(tmp_path, capsys)
    (tmp_path / "link.gds").hardlink_to(out_dir / "row.gds")
    before = state(out_dir)
    other = write_params(tmp_path, "sky130", "inv")
    monkeypatch.setattr(os, "link", refuse_links)
    code, out = run_row(capsys, "--params", other, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert state(out_dir) == before
