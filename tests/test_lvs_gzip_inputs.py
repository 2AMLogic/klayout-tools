"""``klt lvs`` reads a gzipped gate-level Verilog reference and gzipped
pin-order files (issue #12282): the same verdict as from the plain files,
detected by content, with digests over the bytes as stored.

The Netgen, ``klayout-runset`` and composite-reference routes are in
``test_lvs_gzip_inputs_engines.py``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

import lvs_tmp_repo
from klayout_tools.cli import main
from klayout_tools.lvs import (
    LvsError,
    check_lvs_report,
    read_reference_netlist,
    rerun_lvs_report,
    run_lvs,
)
from klayout_tools.lvs_gate_level_convert import _library_cell_body_lookup
from klayout_tools.lvs_netgen_includes import library_includes
from klayout_tools.signoff import build_tier_report
from klayout_tools.verilog_module_names import reference_module_names

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: A macro netlist with more than one cell.
CELLS = """\
.subckt INV A Y VPWR VGND
.ends
.subckt BUF A X VPWR VGND
.ends
"""

LAYOUT = (
    CELLS
    + """\
.subckt top a y vpwr vgnd
X1 a n1 vpwr vgnd INV
X2 n1 y vpwr vgnd BUF
.ends
"""
)

VERILOG = """\
module top (a, y, vpwr, vgnd);
  input a, vpwr, vgnd;
  output y;
  wire n1;
  INV u1 (.A(a), .Y(n1));
  BUF u2 (.A(n1), .X(y));
endmodule
"""

#: ``u2`` wired to the wrong net, so the compare has mismatches to reproduce.
MISWIRED = VERILOG.replace(".A(n1)", ".A(a)")


def stored(path: Path, text: str, *, compress: bool) -> str:
    """Write ``text`` to ``path``, gzipped or not -- the name is left alone, so
    a caller chooses the suffix independently of the content."""
    data = text.encode()
    path.write_bytes(gzip.compress(data, mtime=0) if compress else data)
    return str(path)


def digest(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def request(
    root: Path,
    *,
    verilog: str = VERILOG,
    cells: str = CELLS,
    reference: str = "ref.v",
    library: str = "cells.spice",
    gz_reference: bool = False,
    gz_library: bool = False,
    engine: str = "klayout",
) -> dict:
    root.mkdir(exist_ok=True)
    (root / "layout.spice").write_text(LAYOUT)
    return {
        "engine": engine,
        "layout": {"netlist": str(root / "layout.spice"), "top": "top"},
        "reference": {
            "netlist": stored(root / reference, verilog, compress=gz_reference),
            "top": "top",
            "form": "gate-level-verilog",
            "pin_order_files": [
                stored(root / library, cells, compress=gz_library),
            ],
        },
    }


def comparable(report: dict) -> dict:
    """The fields that must not depend on how the inputs are stored."""
    conversion = dict(report["reference_conversion"])
    conversion["pin_order_files"] = len(conversion["pin_order_files"])
    return {
        "status": report["status"],
        "mismatches": report["mismatches"],
        "reference_conversion": conversion,
        "power_connectivity": report["power_connectivity"],
        "cells": [s["cells"] for s in report["provenance"]["pin_order_sources"]],
    }


@pytest.mark.parametrize("verilog", [VERILOG, MISWIRED], ids=["match", "miswired"])
@pytest.mark.parametrize(
    ("reference", "library"),
    [("ref.v.gz", "cells.spice.gz"), ("ref.v", "cells.spice")],
    ids=["gz-suffix", "no-suffix"],
)
def test_gzipped_inputs_compare_as_the_plain_files_do(
    tmp_path, verilog, reference, library
):
    plain = run_lvs(json.dumps(request(tmp_path / "plain", verilog=verilog)))
    expected = "match" if verilog == VERILOG else "mismatch"
    assert plain["status"] == expected, plain["mismatches"]

    for gz_reference, gz_library in ((True, False), (False, True), (True, True)):
        root = tmp_path / f"gz{int(gz_reference)}{int(gz_library)}"
        req = request(
            root,
            verilog=verilog,
            reference=reference,
            library=library,
            gz_reference=gz_reference,
            gz_library=gz_library,
        )
        report = run_lvs(json.dumps(req))

        assert comparable(report) == comparable(plain)
        # Digests are over the bytes as stored, never the decompressed text.
        assert report["environment"]["reference_sha256"] == digest(
            req["reference"]["netlist"]
        )
        (source,) = report["provenance"]["pin_order_sources"]
        assert source["sha256"] == digest(req["reference"]["pin_order_files"][0])
        assert source["cells"] == 2


def test_direct_gate_level_reader_decompresses_its_own_inputs(tmp_path):
    reference = request(tmp_path, gz_reference=True, gz_library=True)["reference"]

    netlist = read_reference_netlist(
        reference["netlist"],
        form=reference["form"],
        pin_order_files=reference["pin_order_files"],
    )

    top = netlist.circuit_by_name("TOP")
    assert sorted(inst.circuit_ref().name for inst in top.each_subcircuit()) == [
        "BUF",
        "INV",
    ]


def test_uncompressed_digests_are_those_of_the_file(tmp_path):
    req = request(tmp_path)
    report = run_lvs(json.dumps(req))
    assert report["environment"]["reference_sha256"] == digest(
        req["reference"]["netlist"]
    )
    (source,) = report["provenance"]["pin_order_sources"]
    assert source["sha256"] == digest(req["reference"]["pin_order_files"][0])


def _damage(kind: str, text: str) -> bytes:
    blob = gzip.compress(text.encode(), mtime=0)
    return {
        "truncated": blob[: len(blob) // 2],
        "header-only": blob[:2],
        "bad-deflate": blob[:10] + b"\xff" * 16 + blob[-8:],
        "bad-crc": blob[:-8] + bytes(b ^ 0xFF for b in blob[-8:-4]) + blob[-4:],
        "trailing-junk": blob + b"\x01\x02junk",
    }[kind]


@pytest.mark.parametrize(
    "kind", ["truncated", "header-only", "bad-deflate", "bad-crc", "trailing-junk"]
)
@pytest.mark.parametrize("damaged", ["reference", "pin-order"])
def test_a_damaged_gzip_input_is_a_named_error(tmp_path, capsys, kind, damaged):
    req = request(tmp_path)
    if damaged == "reference":
        path, text = Path(req["reference"]["netlist"]), VERILOG
    else:
        path, text = Path(req["reference"]["pin_order_files"][0]), CELLS
    path.write_bytes(_damage(kind, text))

    with pytest.raises(LvsError) as raised:
        run_lvs(json.dumps(req))
    message = str(raised.value)
    assert message == (
        f"could not decompress '{path}': truncated or corrupt gzip stream"
    )

    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(req))
    assert main(["lvs", str(request_path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert message in captured.out + captured.err
    assert "Traceback" not in captured.err


def test_check_and_rerun_verify_the_gzipped_files_as_committed(tmp_path, capsys):
    req = request(
        tmp_path,
        reference="ref.v.gz",
        library="cells.spice.gz",
        gz_reference=True,
        gz_library=True,
    )
    report = run_lvs(json.dumps(req))
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report))
    before = sorted(p.name for p in tmp_path.iterdir())

    assert check_lvs_report(str(saved))["status"] == "match"
    rerun = rerun_lvs_report(str(saved))
    assert (rerun["status"], rerun["drift"]) == ("match", [])
    assert main(["lvs", "--check", str(saved), "--rerun"]) == 0
    capsys.readouterr()
    assert sorted(p.name for p in tmp_path.iterdir()) == before  # nothing unpacked

    for name, text, field in (
        ("ref.v.gz", MISWIRED, "environment.reference_sha256"),
        (
            "cells.spice.gz",
            CELLS + "* edited\n",
            "provenance.pin_order_sources[0].sha256",
        ),
    ):
        original = (tmp_path / name).read_bytes()
        stored(tmp_path / name, text, compress=True)
        checked = check_lvs_report(str(saved))
        assert checked["status"] == "drifted"
        assert [c["field"] for c in checked["checks"] if not c["match"]] == [field]
        (tmp_path / name).write_bytes(original)


def test_signoff_grades_a_clean_checkout_holding_only_the_gzipped_files(
    tmp_path, monkeypatch
):
    origin = tmp_path / "origin"
    origin.mkdir()
    subprocess.run(["git", "-C", str(origin), "init", "-q"], check=True)
    req = request(
        origin,
        reference="ref.v.gz",
        library="cells.spice.gz",
        gz_reference=True,
        gz_library=True,
    )
    req["layout"]["netlist"] = "layout.spice"
    req["reference"]["netlist"] = "ref.v.gz"
    req["reference"]["pin_order_files"] = ["cells.spice.gz"]
    (origin / "request.json").write_text(json.dumps(req))
    monkeypatch.chdir(origin)
    report = run_lvs("request.json")
    (origin / "report.json").write_text(json.dumps(report))

    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "-C", str(origin), "add", "-A"], check=True)
    subprocess.run([*git, "-C", str(origin), "commit", "-qm", "x"], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    assert not (clone / "ref.v").exists()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    graded = build_tier_report(
        {
            "block": "demo",
            "kind": "digital",
            "evidence": {"4": str(clone / "report.json")},
        }
    )
    item = next(item for item in graded["items"] if item["id"] == 4)

    assert item["status"] == "met", item
    drift = item["citation"]["reference_drift"]
    assert drift["state"] == "current"
    assert drift["current_reference_sha256"] == digest(str(clone / "ref.v.gz"))


def test_a_gzipped_library_records_the_include_closure_of_the_plain_one(tmp_path):
    """Targets are read through the compression, nested ones too; each digest
    stays over the included file's stored bytes."""
    stored(tmp_path / "leaf.spice", "* leaf\n", compress=False)
    stored(tmp_path / "mid.spice", ".include leaf.spice\n", compress=True)
    top = ".include mid.spice\n.include missing.spice\n" + CELLS
    plain = tmp_path / "plain.spice"
    gzipped = tmp_path / "gzipped.spice"
    stored(plain, top, compress=False)
    stored(gzipped, top, compress=True)

    records = library_includes(str(gzipped), gzipped.read_bytes())

    assert records == library_includes(str(plain), plain.read_bytes())
    assert [r.get("target") or Path(r["path"]).name for r in records] == [
        "mid.spice",
        "missing.spice",
        "leaf.spice",
    ]
    assert records[0]["sha256"] == digest(str(tmp_path / "mid.spice"))

    req = request(
        tmp_path / "run", cells=".include ../leaf.spice\n" + CELLS, gz_library=True
    )
    (source,) = run_lvs(json.dumps(req))["provenance"]["pin_order_sources"]
    assert [i["sha256"] for i in source["includes"]] == [
        digest(str(tmp_path / "leaf.spice"))
    ]


def test_finfet_cell_bodies_are_read_from_a_gzipped_source(tmp_path):
    path = stored(tmp_path / "cells.spice", CELLS, compress=True)

    class PinOrders(dict):
        cell_sources = {"INV": path}

    body = _library_cell_body_lookup(PinOrders())("INV")

    assert body.splitlines() == [".subckt INV A Y VPWR VGND", ".ends"]


def test_module_name_fallback_reads_a_gzipped_reference(tmp_path):
    source = "module \\a$b (x);\n  input x;\nendmodule\n"
    path = stored(tmp_path / "ref.v", source, compress=True)

    names = reference_module_names(path, "gate-level-verilog")

    assert names == {"reference_module_names": {"a$b": "a_b"}}
