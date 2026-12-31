"""``klt gen cmos_row``: what was requested is what is read and published."""

import hashlib
import json
import os

import pytest

from cmos_row_cli_support import CORPUS, run_row, snapshot, write_params
from klayout_tools import gen_cmos_row
from klayout_tools.cli import gen_cmd, main
from klayout_tools.signoff_publish import publish_together


@pytest.mark.parametrize("spelling", ["sky130.spice/", "sky130.spice/."])
def test_netlist_is_opened_as_spelled(spelling, tmp_path, capsys):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (tmp_path / "sky130.spice").write_bytes((CORPUS / "sky130.spice").read_bytes())
    args = ("--pdk", "sky130", "-o", out_dir / "row.gds")
    first = write_params(tmp_path, "sky130", "nand2", "first.json")
    code, out = run_row(capsys, "--params", first, *args)
    assert code == 0, out.err
    before = snapshot(out_dir)

    other = write_params(tmp_path, "sky130", "inv", netlist=spelling)
    code, out = run_row(capsys, "--params", other, *args)
    assert (code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "unreadable_netlist"
    assert snapshot(out_dir) == before


def test_params_moved_after_loading_keep_their_directory(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    design = tmp_path / "design"
    design.mkdir()
    source = (CORPUS / "sky130.spice").read_bytes()
    (design / "sky130.spice").write_bytes(source)
    (tmp_path / "sky130.spice").write_bytes(source.replace(b"w=0.65", b"w=0.85", 1))
    params = write_params(design, "sky130", "inv", netlist="sky130.spice")
    load = gen_cmd.load_params_source

    def move_after_loading(*args):
        loaded = load(*args)
        params.rename(tmp_path / "moved.json")
        return loaded

    monkeypatch.setattr(gen_cmd, "load_params_source", move_after_loading)
    code, out = run_row(capsys, "--params", params, "--pdk", "sky130", "-o", "a.gds")
    assert code == 0, out.err
    assert json.loads(out.out)["provenance"]["input"]["content_hash"] == (
        f"sha256:{hashlib.sha256(source).hexdigest()}"
    )


def test_relative_netlist_uses_the_revision_that_supplied_params(
    tmp_path, capsys, monkeypatch
):
    old, new = tmp_path / "rev-a", tmp_path / "rev-b"
    old.mkdir()
    new.mkdir()
    current = tmp_path / "current"
    current.symlink_to(old, target_is_directory=True)
    source = (CORPUS / "sky130.spice").read_bytes()
    other = source.replace(b"w=0.65", b"w=0.85", 1)
    assert source != other
    (old / "sky130.spice").write_bytes(source)
    (new / "sky130.spice").write_bytes(other)
    params = write_params(old, "sky130", "inv", netlist="sky130.spice")
    gds = tmp_path / "control.gds"
    code, out = run_row(capsys, "--params", params, "--pdk", "sky130", "-o", gds)
    assert code == 0, out.err
    expected = out.out, gds.read_bytes()
    load = gen_cmd.load_params_source

    def switch_revision(*args):
        loaded = load(*args)
        relink(current, new)
        return loaded

    monkeypatch.setattr(gen_cmd, "load_params_source", switch_revision)
    output = tmp_path / "result.gds"
    code, out = run_row(
        capsys, "--params", current / params.name, "--pdk", "sky130", "-o", output
    )
    assert code == 0, out.err
    assert (out.out, output.read_bytes()) == expected


@pytest.mark.skipif(
    os.name == "nt", reason="Windows holds the directory against rename"
)
@pytest.mark.parametrize(
    "when", ["routing", "first rename", "second fails", "last rename"]
)
@pytest.mark.parametrize("replace_directory", [False, True])
def test_moved_output_directory_keeps_its_original_pair(
    when, replace_directory, tmp_path, capsys, monkeypatch
):
    out_dir = tmp_path / "out"
    archived = tmp_path / "archived"
    out_dir.mkdir()
    gds = out_dir / "row.gds"
    args = ("--pdk", "sky130", "-o", gds)
    first = write_params(tmp_path, "sky130", "nand2", "first.json")
    code, out = run_row(capsys, "--params", first, *args)
    assert code == 0, out.err
    before = snapshot(out_dir)
    other = write_params(tmp_path, "sky130", "inv")

    def archive():
        out_dir.rename(archived)
        if replace_directory:
            out_dir.mkdir()
            (out_dir / "row.gds").write_bytes(b"new owner's file")

    if when == "routing":
        build = gen_cmos_row._build

        def move_then_build(*args, **kwargs):
            archive()
            return build(*args, **kwargs)

        monkeypatch.setattr(gen_cmos_row, "_build", move_then_build)
    else:
        replace = os.replace
        last = gds.name if when == "first rename" else "row.row.json"

        def replace_then_move(src, dst, **kwargs):
            if when == "second fails" and os.path.basename(dst) == "row.row.json":
                archive()
                raise OSError(28, "No space left on device")
            replace(src, dst, **kwargs)
            if os.path.basename(dst) == last and not archived.exists():
                archive()

        monkeypatch.setattr(os, "replace", replace_then_move)

    code, out = run_row(capsys, "--params", other, *args)
    assert (code, out.out) == (1, "")
    error = json.loads(out.err)["error"]
    assert error["code"] == "write_failed"
    if when == "second fails":
        assert "No space left on device" in error["message"]
    assert snapshot(archived) == before
    if replace_directory:
        assert snapshot(out_dir) == {"row.gds": b"new owner's file"}
    else:
        assert not out_dir.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory sharing mode")
def test_windows_holds_the_output_directory_until_publication(
    tmp_path, capsys, monkeypatch
):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    archived = tmp_path / "archived"
    params = write_params(tmp_path, "sky130", "inv")
    build = gen_cmos_row._build

    def try_move_while_routing(*args, **kwargs):
        with pytest.raises(PermissionError):
            out_dir.rename(archived)
        return build(*args, **kwargs)

    monkeypatch.setattr(gen_cmos_row, "_build", try_move_while_routing)
    code, out = run_row(
        capsys, "--params", params, "--pdk", "sky130", "-o", out_dir / "row.gds"
    )
    assert code == 0, out.err
    out_dir.rename(archived)
    assert (archived / "row.row.json").read_text() == out.out
    assert (archived / "row.gds").is_file()


def relink(path, target):
    path.unlink()
    path.symlink_to(target)


@pytest.mark.parametrize(
    "changed, becomes, code",
    [
        ("row.gds", "row.row.json", "write_failed"),
        ("row.gds", "../in.spice", "write_failed"),
        ("row.row.json", "../in.spice", "write_failed"),
        ("linked.gds", "other.gds", "write_failed"),
        ("../netlist.spice", "out/row.gds", "invalid_params"),
    ],
)
def test_a_destination_that_changes_during_generation_is_refused(
    changed, becomes, code, tmp_path, capsys, monkeypatch
):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    source = (CORPUS / "sky130.spice").read_bytes()
    (tmp_path / "in.spice").write_bytes(source)
    (tmp_path / "netlist.spice").symlink_to("in.spice")
    first = write_params(tmp_path, "sky130", "nand2", "first.json")
    for name in ("row.gds", "other.gds"):
        exit_code, out = run_row(
            capsys, "--params", first, "--pdk", "sky130", "-o", out_dir / name
        )
        assert exit_code == 0, out.err
    (out_dir / "linked.gds").symlink_to("row.gds")
    report = str(out_dir / "row.row.json")
    other = write_params(
        tmp_path, "sky130", "inv", netlist="netlist.spice", report=report
    )
    output = out_dir / ("linked.gds" if changed == "linked.gds" else "row.gds")
    build, expected = gen_cmos_row._build, {}

    def change_during_generation(*args, **kwargs):
        relink(out_dir / changed, becomes)
        expected.update(snapshot(out_dir))
        return build(*args, **kwargs)

    monkeypatch.setattr(gen_cmos_row, "_build", change_during_generation)
    exit_code, out = run_row(capsys, "--params", other, "--pdk", "sky130", "-o", output)
    assert (exit_code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == code
    assert snapshot(out_dir) == expected
    assert (out_dir / changed).is_symlink()
    assert (tmp_path / "in.spice").read_bytes() == source


def test_a_destination_rebound_under_the_publication_lock_is_refused(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.write_bytes(b"old first")
    second.write_bytes(b"old second")
    targets = [os.path.realpath(path) for path in (first, second)]

    def rebind():  # runs once the directories are locked, before staging
        relink(second, first)

    with pytest.raises(OSError, match="changed after it was checked"):
        publish_together(
            [(targets[0], b"new first"), (targets[1], b"new second")],
            refusal=rebind,
            exact=True,
        )
    assert first.read_bytes() == b"old first"
    assert sorted(os.listdir(tmp_path)) == ["first", "second"]


def test_a_request_built_from_the_full_discovery_entry_runs(capsys, tmp_path):
    assert main(["gen", "--list", "--format", "json"]) == 0
    listed = {g["name"]: g for g in json.loads(capsys.readouterr().out)["generators"]}
    params = {p["name"]: p["default"] for p in listed["cmos_row"]["params"]}
    assert (params["pinned_order"], params["port_constraints"]) == ({}, {})
    assert params["report"] is None
    required = json.loads(write_params(tmp_path, "sky130", "inv").read_text())
    params.update(required)
    gds = tmp_path / "inv.gds"

    code, out = run_row(
        capsys, "--params", json.dumps(params), "--pdk", "sky130", "-o", gds
    )
    assert code == 0, out.err
    assert (tmp_path / "inv.row.json").read_text() == out.out
