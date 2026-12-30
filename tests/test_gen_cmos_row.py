"""``klt gen cmos_row``: the SPICE corpus, reproducible outputs and failures."""

import hashlib
import json
import os
import subprocess
import sys

import klayout.db as kdb
import pytest

from cmos_row_cli_support import (
    ACTIVE_LAYERS,
    CELLS,
    CORPUS,
    VARIANTS,
    corpus_row,
    merged,
    read_top,
    run_row,
    snapshot,
    write_params,
)
from klayout_tools import gen_cmos_row
from klayout_tools.cli import main
from klayout_tools.cmos_row_geometry import complete_row_geometry
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_schedule import schedule_row
from klayout_tools.drc import run_drc
from klayout_tools.lvs import run_lvs

CASES = [(pdk, cell) for pdk in VARIANTS for cell in CELLS]


@pytest.mark.parametrize("pdk,cell", CASES)
def test_corpus_is_clean_and_matches_its_source(pdk, cell, tmp_path, capsys):
    gds = tmp_path / f"{cell}.gds"
    params = CORPUS / f"{pdk}-{cell}.json"
    code, out = run_row(capsys, "--params", params, "--pdk", VARIANTS[pdk], "-o", gds)
    assert code == 0, out.err
    assert (tmp_path / f"{cell}.row.json").read_text() == out.out

    drc = run_drc(str(gds), pdk)
    assert (drc["status"], drc["violations"]) == ("clean", [])
    reference = {
        "netlist": str(CORPUS / f"{pdk}.spice"),
        "top": cell,
        "form": "subckt-call",
        "deck": pdk,
    }
    lvs = run_lvs(
        json.dumps(
            {
                "layout": {"file": str(gds), "deck": pdk, "top": cell},
                "reference": reference,
                "options": {"anchor_top_level_pins": True},
            }
        )
    )
    assert lvs["status"] == "match", lvs["mismatches"]
    check_report(json.loads(out.out), pdk, cell, gds)


def check_report(report, pdk, cell, gds):
    """The report agrees with the plan, the completed row and the stream."""
    row = corpus_row(pdk, cell)
    plan = plan_row(row)
    geometry = complete_row_geometry(row, schedule_row(row, plan))
    left, bottom, right, top_edge = geometry["bounds_dbu"]
    assert report["schema_version"] == "klt.cmos_row.report/1"
    assert (report["cell"], report["pdk"], report["dbu_um"]) == (cell, pdk, 0.001)
    assert report["width_dbu"] == right - left
    assert report["orientations"] == plan["rows"]
    assert report["break_counts"] == {
        pol: len(plan["breaks_before"][pol]) for pol in "np"
    }
    assert report["gate_pairs"] == plan["gate_pairs"]
    assert report["aligned_pair_count"] == len(plan["gate_pairs"])
    assert [port["name"] for port in report["ports"]] == row["ports"]

    loaded, top = read_top(gds)
    assert top.name == cell
    assert (top.bbox().left, top.bbox().width()) == (left, report["width_dbu"])
    diffusion, poly, well = (merged(loaded, top, pair) for pair in ACTIVE_LAYERS[pdk])
    active = diffusion.interacting(poly)
    # One diffusion island per unbroken segment of each strip.
    assert active.not_interacting(well).count() == report["break_counts"]["n"] + 1
    assert active.interacting(well).count() == report["break_counts"]["p"] + 1
    # An aligned pair is one poly shape over both of its channels.
    channels = {
        d["id"]: kdb.Box(*d["channel_dbu"]).center()
        for pol in "np"
        for segment in geometry["strips"][pol]["segments"]
        for d in segment["devices"]
    }
    for pair in report["gate_pairs"]:
        n_point, p_point = channels[pair["n"]], channels[pair["p"]]
        assert any(
            shape.inside(n_point) and shape.inside(p_point) for shape in poly.each()
        ), pair


@pytest.mark.parametrize("pdk,cell", CASES)
def test_fresh_processes_deliver_identical_bytes(pdk, cell, tmp_path):
    outputs = []
    for seed in ("1", "2"):
        where = tmp_path / seed
        where.mkdir()
        done = subprocess.run(
            [sys.executable, "-m", "klayout_tools.cli", "gen", "cmos_row"]
            + ["--params", str(CORPUS / f"{pdk}-{cell}.json")]
            + ["--pdk", VARIANTS[pdk], "--format", "json"],
            cwd=where,
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            check=True,
        )
        assert sorted(os.listdir(where)) == [f"{cell}.gds", f"{cell}.row.json"]
        outputs.append(
            (
                (where / f"{cell}.gds").read_bytes(),
                (where / f"{cell}.row.json").read_bytes(),
                done.stdout,
            )
        )
    assert outputs[0] == outputs[1]
    stream = outputs[0][0]
    bgnlib = stream.index(b"\x00\x1c\x01\x02") + 4
    assert stream[bgnlib : bgnlib + 24] == bytes(24), "GDS carries a timestamp"


def test_relative_netlist_follows_the_params_directory(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    design = tmp_path / "design"
    (design / "child").mkdir(parents=True)
    (tmp_path / "current").symlink_to(design / "child", target_is_directory=True)
    source = (CORPUS / "sky130.spice").read_bytes()
    (design / "sky130.spice").write_bytes(source)
    decoy = source.replace(b"w=0.65", b"w=0.85", 1)
    assert decoy != source
    (tmp_path / "sky130.spice").write_bytes(decoy)
    params = write_params(design, "sky130", "inv", netlist="sky130.spice")

    for path, output in [(params, "direct.gds"), ("current/../params.json", "via.gds")]:
        code, out = run_row(capsys, "--params", path, "--pdk", "sky130", "-o", output)
        assert code == 0, out.err
        assert json.loads(out.out)["provenance"]["input"]["content_hash"] == (
            f"sha256:{hashlib.sha256(source).hexdigest()}"
        )
    for suffix in [".gds", ".row.json"]:
        assert (tmp_path / f"via{suffix}").read_bytes() == (
            tmp_path / f"direct{suffix}"
        ).read_bytes()


def test_report_and_layout_use_the_same_netlist_snapshot(tmp_path, capsys, monkeypatch):
    source = tmp_path / "input.spice"
    original = (CORPUS / "sky130.spice").read_bytes().replace(b"\n", b"\r\n")
    edited = original.replace(b"w=0.65", b"w=0.85", 1)
    source.write_bytes(original)
    params = write_params(tmp_path, "sky130", "inv", netlist=source.name)
    args = ("--params", params, "--pdk", "sky130", "-o")
    clean = tmp_path / "clean.gds"
    code, out = run_row(capsys, *args, clean)
    assert code == 0, out.err

    build = gen_cmos_row._build

    def save_during_generation(*args, **kwargs):
        source.write_bytes(edited)
        return build(*args, **kwargs)

    monkeypatch.setattr(gen_cmos_row, "_build", save_during_generation)
    changed = tmp_path / "changed.gds"
    code, out = run_row(capsys, *args, changed)
    assert code == 0, out.err
    assert source.read_bytes() == edited != original
    assert changed.read_bytes() == clean.read_bytes()
    assert json.loads(out.out)["provenance"]["input"] == {
        "role": "netlist",
        "content_hash": f"sha256:{hashlib.sha256(original).hexdigest()}",
    }
    assert (tmp_path / "changed.row.json").read_bytes() == (
        tmp_path / "clean.row.json"
    ).read_bytes()


UNTERMINATED = ".subckt nand2 A B Y VPWR VGND\n"


@pytest.mark.parametrize(
    "extra,code",
    [
        ({"netlist": UNTERMINATED.encode()}, "invalid_subcircuit"),
        ({"netlist": b"\xff\xfe\x00"}, "unreadable_netlist"),
        ({"netlist": None}, "unreadable_netlist"),
        ({"top": "absent"}, "invalid_subcircuit"),
        (
            {"port_constraints": {"Y": {"edge": "left", "x_dbu": 500}}},
            "infeasible_port",
        ),
        ({"port_constraints": {"Q": {"edge": "top"}}}, "invalid_port_constraint"),
        ({"max_nodes": 1}, "search_limit"),
        ({"pinned_order": {"n": "XNA"}}, "invalid_order"),
        ({"rails": "VPWR"}, "invalid_params"),
        ({"spacing_um": 1}, "invalid_params"),
        ({"report": ""}, "invalid_params"),
    ],
)
def test_a_refused_row_writes_and_replaces_nothing(extra, code, tmp_path, capsys):
    inputs, clean, used = (tmp_path / name for name in ("in", "clean", "used"))
    for directory in (inputs, clean, used):
        directory.mkdir()
    good = write_params(inputs, "sky130", "nand2", "good.json")
    exit_code, out = run_row(
        capsys, "--params", good, "--pdk", "sky130A", "-o", used / "row.gds"
    )
    assert exit_code == 0, out.err
    before = snapshot(used)

    extra = dict(extra)
    if "netlist" in extra:
        source = inputs / "bad.spice"
        if extra["netlist"] is not None:
            source.write_bytes(extra["netlist"])
        extra["netlist"] = str(source)
    bad = write_params(inputs, "sky130", "nand2", "bad.json", **extra)
    for target in (clean, used):
        exit_code, out = run_row(
            capsys, "--params", bad, "--pdk", "sky130A", "-o", target / "row.gds"
        )
        assert (exit_code, out.out) == (1, "")
        error = json.loads(out.err)["error"]
        assert (error["command"], error["code"]) == ("gen", code)
        assert error["message"]
    assert snapshot(clean) == {}
    assert snapshot(used) == before


@pytest.mark.parametrize("target", ["report", "output", "missing"])
def test_an_unwritable_destination_leaves_no_partial_pair(target, tmp_path, capsys):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "taken.gds").mkdir()
    extra, output = {}, out_dir / "row.gds"
    if target == "report":
        extra["report"] = str(out_dir / "taken.gds")
        output.write_bytes(b"previous layout")
    elif target == "output":
        output = out_dir / "taken.gds"
        (out_dir / "taken.row.json").write_bytes(b"previous report")
    else:
        output = out_dir / "absent" / "row.gds"
    before = snapshot(out_dir)
    params = write_params(tmp_path, "sky130", "inv", **extra)
    exit_code, out = run_row(
        capsys, "--params", params, "--pdk", "sky130", "-o", output
    )
    assert (exit_code, out.out) == (1, "")
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert snapshot(out_dir) == before


@pytest.mark.parametrize(
    "option, path",
    [
        ("report", "row.row.json/"),
        ("report", "missing/../row.row.json"),
        ("report", "missing/../summary.json"),
        ("report", "report\x00.json"),
        ("report", "broken.json"),
        ("output", "missing/../row.gds"),
        ("output", "row.row.json/../row.gds"),
    ],
)
def test_invalid_caller_paths_leave_a_valid_pair_untouched(
    option, path, tmp_path, capsys
):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    gds = out_dir / "row.gds"
    first = write_params(tmp_path, "sky130", "nand2", "first.json")
    code, out = run_row(capsys, "--params", first, "--pdk", "sky130", "-o", gds)
    assert code == 0, out.err
    (out_dir / "broken.json").symlink_to("missing/../row.row.json")
    before = snapshot(out_dir)

    invalid = f"{out_dir}/{path}"
    extra = {"report": invalid} if option == "report" else {}
    other = write_params(tmp_path, "sky130", "inv", **extra)
    output = invalid if option == "output" else gds
    code, out = run_row(capsys, "--params", other, "--pdk", "sky130", "-o", output)
    assert (code, out.out) == (1, "")
    error = json.loads(out.err)["error"]
    assert error["code"] == "write_failed"
    assert repr(invalid) in error["message"]
    assert snapshot(out_dir) == before


def test_publish_follows_valid_symlinks_and_parent_traversal(tmp_path, capsys):
    destination = tmp_path / "destination"
    (destination / "child").mkdir(parents=True)
    (tmp_path / "link").symlink_to(destination / "child", target_is_directory=True)
    report = tmp_path / "report.json"
    report.symlink_to("destination/report.json")
    params = write_params(tmp_path, "sky130", "inv", report=str(report))
    code, out = run_row(
        capsys,
        "--params",
        params,
        "--pdk",
        "sky130",
        "-o",
        f"{tmp_path}/link/../row.gds",
    )
    assert code == 0, out.err
    assert (destination / "row.gds").is_file()
    assert not (tmp_path / "row.gds").exists()
    assert report.is_symlink()
    assert (destination / report.name).read_text() == out.out


@pytest.mark.parametrize("suffix", [".gds", ".oas"])
def test_stream_rejects_a_name_the_writer_changes(suffix, tmp_path, capsys):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    gds = out_dir / f"row{suffix}"
    params = write_params(tmp_path, "sky130", "inv")
    args = ("--params", params, "--pdk", "sky130", "-o", gds)
    code, out = run_row(capsys, *args, "--cell-name", "Amp$Stage")
    assert code == 0, out.err
    loaded, top = read_top(gds)
    assert json.loads(out.out)["cell"] == top.name == "Amp$Stage"
    before = snapshot(out_dir)

    code, out = run_row(capsys, *args, "--cell-name", "Amp Stage")
    assert (code, out.out) == (1, "")
    error = json.loads(out.err)["error"]
    assert error["code"] == "invalid_params"
    assert "Amp Stage" in error["message"]
    assert snapshot(out_dir) == before


def test_a_failed_second_rename_restores_the_first_file(tmp_path, capsys, monkeypatch):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    gds = out_dir / "row.gds"
    first = write_params(tmp_path, "sky130", "nand2")
    assert run_row(capsys, "--params", first, "--pdk", "sky130", "-o", gds)[0] == 0
    link = tmp_path / "link.gds"
    link.hardlink_to(gds)
    os.utime(gds, ns=(1_000_000_000, 1_000_000_000))
    before = snapshot(out_dir)
    other = write_params(tmp_path, "sky130", "nor2", "other.json")
    real = os.replace

    def full_disk(source, destination, **kwargs):
        if str(destination).endswith(".row.json"):
            raise OSError(28, "No space left on device")
        real(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", full_disk)
    exit_code, out = run_row(capsys, "--params", other, "--pdk", "sky130", "-o", gds)
    assert exit_code == 1
    error = json.loads(out.err)["error"]
    assert error["code"] == "write_failed"
    assert "No space left on device" in error["message"]
    assert snapshot(out_dir) == before
    # The very file is back: other links still name it and it was not touched.
    assert os.path.samefile(gds, link)
    assert gds.stat().st_mtime_ns == 1_000_000_000


def test_a_layout_that_cannot_be_rendered_publishes_nothing(
    tmp_path, capsys, monkeypatch
):
    def refuse(layout, path, error_cls):
        raise error_cls("scratch volume is read-only")

    monkeypatch.setattr(gen_cmos_row, "write_layout", refuse)
    monkeypatch.chdir(tmp_path)
    params = write_params(tmp_path, "sky130", "inv")
    exit_code, out = run_row(capsys, "--params", params, "--pdk", "sky130")
    assert exit_code == 1
    assert json.loads(out.err)["error"]["code"] == "write_failed"
    assert os.listdir(tmp_path) == ["params.json"]


@pytest.mark.parametrize(
    "argv,code",
    [
        (["--pdk", "ihp-sg13g2"], "unsupported_pdk"),
        (["--pdk", "sky130B"], "unsupported_variant"),
        ([], "invalid_params"),
        (["--pdk", "sky130", "-o", "row.txt"], "invalid_params"),
    ],
)
def test_unsupported_selections(argv, code, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PDK", raising=False)
    params = write_params(tmp_path, "sky130", "inv")
    exit_code, out = run_row(capsys, "--params", params, *argv)
    assert exit_code == 1
    assert json.loads(out.err)["error"]["code"] == code
    assert os.listdir(tmp_path) == ["params.json"]


@pytest.mark.parametrize("params", [None, "{not json", "{}"])
def test_missing_or_unreadable_params(params, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    argv = [] if params is None else ["--params", params]
    exit_code, out = run_row(capsys, *argv, "--pdk", "sky130")
    assert exit_code == 1
    assert json.loads(out.err)["error"]["code"] == "invalid_params"
    assert os.listdir(tmp_path) == []


def test_outputs_may_not_overwrite_an_input(tmp_path, capsys):
    netlist = tmp_path / "cells.gds"  # a netlist under a stream suffix
    netlist.write_text((CORPUS / "sky130.spice").read_text())
    params = write_params(tmp_path, "sky130", "inv", netlist=str(netlist))
    exit_code, out = run_row(
        capsys, "--params", params, "--pdk", "sky130", "-o", netlist
    )
    assert exit_code == 1
    assert json.loads(out.err)["error"]["code"] == "invalid_params"
    assert netlist.read_text() == (CORPUS / "sky130.spice").read_text()


def test_pdk_root_is_a_usage_error(tmp_path, capsys):
    params = write_params(tmp_path, "sky130", "inv")
    exit_code, out = run_row(
        capsys, "--params", params, "--pdk", "sky130", "--pdk-root", tmp_path
    )
    assert exit_code == 2
    assert "--pdk-root" in json.loads(out.err)["error"]["message"]


def test_inline_params_cell_name_default_paths_and_pdk_variable(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PDK", "gf180mcuC")
    params = json.loads((CORPUS / "gf180mcu-nand2.json").read_text())
    params["netlist"] = str(CORPUS / params["netlist"])
    params["pinned_order"] = {"n": ["MNB", "MNA"]}
    exit_code, out = run_row(
        capsys, "--params", json.dumps(params), "--cell-name", "ROW"
    )
    assert exit_code == 0, out.err
    report = json.loads(out.out)
    assert (report["cell"], report["pdk"]) == ("ROW", "gf180mcu")
    assert [d["id"] for d in report["orientations"]["n"]] == ["MNB", "MNA"]
    loaded, top = read_top(tmp_path / "ROW.gds")
    assert top.name == "ROW"
    assert json.loads((tmp_path / "ROW.row.json").read_text()) == report


def test_a_cell_name_with_a_separator_needs_an_output(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    params = write_params(tmp_path, "sky130", "inv")
    exit_code, out = run_row(
        capsys, "--params", params, "--pdk", "sky130", "--cell-name", "../up"
    )
    assert exit_code == 1
    assert json.loads(out.err)["error"]["code"] == "invalid_params"
    assert os.listdir(tmp_path) == ["params.json"]


@pytest.mark.parametrize("suffix", [".oas", ".Oas", ".OAS"])
def test_oasis_output_and_text_summary(suffix, tmp_path, capsys):
    params = write_params(
        tmp_path, "sky130", "inv", report=str(tmp_path / "ports.json")
    )
    gds = tmp_path / f"inv{suffix}"
    argv = ["gen", "cmos_row", "--params", str(params), "--pdk", "sky130"]
    assert main([*argv, "-o", str(gds)]) == 0
    text = capsys.readouterr().out
    assert f"gds_path: {gds}" in text
    assert f"report_path: {tmp_path / 'ports.json'}" in text
    assert "breaks: n=0 p=0" in text and "  VGND  edge=" in text
    assert gds.read_bytes().startswith(b"%SEMI-OASIS")


def test_listed_generator_accepts_its_search_budget_default(capsys, tmp_path):
    assert main(["gen", "--list", "--format", "json"]) == 0
    listed = {g["name"]: g for g in json.loads(capsys.readouterr().out)["generators"]}
    assert list(listed) == sorted(listed)
    params = {p["name"]: p for p in listed["cmos_row"]["params"]}
    assert list(params)[:4] == ["netlist", "top", "rails", "bodies"]
    budget = params["max_nodes"]
    request = write_params(tmp_path, "sky130", "inv", max_nodes=budget["default"])
    code, out = run_row(
        capsys, "--params", request, "--pdk", "sky130", "-o", tmp_path / "inv.gds"
    )
    assert code == 0, out.err
    assert (budget["type"], budget["default"]) == ("int", 100_000)
