"""Gzipped gate-level reference and pin-order files on the routes beyond the
``klayout`` engine (issue #12282): both Netgen routes, ``klayout-runset`` and
a composite reference. See ``test_lvs_gzip_inputs.py``.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

import lvs_tmp_repo
import test_lvs_klayout_runset as base
from helpers import lvs_runset_fixtures as fx
from klayout_tools.lvs import LvsError, check_lvs_report, run_lvs
from lvs_composite_support import write_inputs
from test_lvs_gzip_inputs import MISWIRED, VERILOG, comparable, digest, request, stored
from test_lvs_layout_form_netgen import (
    BUF_LIBRARY,
    MINI_NETGEN_SETUP,
    _buf_gate_request,
    netgen_info,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name
fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name

needs_netgen = pytest.mark.skipif(
    netgen_info()[0] is None, reason="netgen is not installed on this machine"
)


def _gzip_in_place(path: str) -> None:
    Path(path).write_bytes(gzip.compress(Path(path).read_bytes(), mtime=0))


def _source_route(root: Path, **kwargs) -> dict:
    """The route that hands Netgen the reference and library files by path."""
    root.mkdir()
    req, _ = _buf_gate_request(root, engine="netgen", setup=MINI_NETGEN_SETUP, **kwargs)
    return req


def _gzip_netgen_inputs(req: dict) -> None:
    _gzip_in_place(req["reference"]["netlist"])
    _gzip_in_place(req["reference"]["pin_order_files"][0])


@needs_netgen
@pytest.mark.parametrize("verilog", [VERILOG, MISWIRED], ids=["match", "miswired"])
def test_netgen_serialized_route(tmp_path, verilog):
    plain = request(tmp_path / "plain", verilog=verilog, engine="netgen")
    gzipped = request(
        tmp_path / "gz",
        verilog=verilog,
        engine="netgen",
        gz_reference=True,
        gz_library=True,
    )
    assert comparable(run_lvs(json.dumps(gzipped))) == comparable(
        run_lvs(json.dumps(plain))
    )


@needs_netgen
def test_netgen_source_route_reads_plain_copies_of_gzipped_files(tmp_path):
    plain = run_lvs(json.dumps(_source_route(tmp_path / "plain")))
    req = _source_route(tmp_path / "gz")
    _gzip_netgen_inputs(req)
    library = req["reference"]["pin_order_files"][0]

    report = run_lvs(json.dumps(req))

    # A match needs the library's transistors: Netgen really read the copy.
    assert plain["status"] == report["status"] == "match", report["mismatches"]
    assert report["mismatches"] == plain["mismatches"]
    (source,) = report["provenance"]["pin_order_sources"]
    assert source["sha256"] == digest(library)


@needs_netgen
def test_netgen_source_route_keeps_a_gzipped_librarys_relative_include(tmp_path):
    header, body = BUF_LIBRARY.split("\n", 1)
    body = body.rsplit(".ends", 1)[0]
    lib_text = f"{header}\n.include models/buf.spice\n.ends\n"
    req = _source_route(tmp_path / "run", lib_text=lib_text)
    included = tmp_path / "run" / "models" / "buf.spice"
    included.parent.mkdir()
    included.write_text(body)
    _gzip_netgen_inputs(req)

    report = run_lvs(json.dumps(req))

    assert report["status"] == "match", report["mismatches"]


@needs_netgen
@pytest.mark.parametrize("gzip_library", [False, True], ids=["plain", "gzipped"])
def test_netgen_source_route_refuses_a_gzipped_include(tmp_path, gzip_library):
    header, body = BUF_LIBRARY.split("\n", 1)
    body = body.rsplit(".ends", 1)[0]
    req = _source_route(
        tmp_path / "run", lib_text=f"{header}\n.include buf.inc.gz\n.ends\n"
    )
    included = stored(tmp_path / "run" / "buf.inc.gz", body, compress=True)
    library = req["reference"]["pin_order_files"][0]
    if gzip_library:
        _gzip_in_place(library)

    with pytest.raises(LvsError) as raised:
        run_lvs(json.dumps(req))

    assert f"netgen engine cannot read the gzipped file '{included}'" in str(
        raised.value
    )
    assert library in str(raised.value)


@needs_netgen
def test_netgen_source_route_refuses_an_include_it_cannot_respell(tmp_path):
    """A decompressed copy needs the include made absolute, and Netgen would
    cut a path holding whitespace short."""
    lib_text = BUF_LIBRARY.replace(".ends", ".include extra.spice\n.ends")
    req = _source_route(tmp_path / "with space", lib_text=lib_text)
    _gzip_netgen_inputs(req)

    with pytest.raises(LvsError, match="whitespace or a quote in the path"):
        run_lvs(json.dumps(req))


def _runset_request(root: Path, fake_klayout, *, compress: bool, verilog: str) -> dict:
    root.mkdir()
    (root / ".git").mkdir()
    fake_klayout["extract"] = False
    fake_klayout["netlist_options"]["configure_netlists"] = fx.shape_abstract_cell
    req = json.loads(fx.gate_level_request(root, verilog=verilog))
    if compress:
        _gzip_in_place(req["reference"]["netlist"])
        _gzip_in_place(req["reference"]["pin_order_files"][0])
    return req


@pytest.mark.parametrize(
    "verilog",
    [fx.GATE_LEVEL_VERILOG, fx.GATE_LEVEL_VERILOG.replace("INV", "OTHER")],
    ids=["convertible", "unknown-cell"],
)
def test_klayout_runset(tmp_path, fake_klayout, verilog):
    outcomes = []
    for name, compress in (("plain", False), ("gz", True)):
        req = _runset_request(
            tmp_path / name, fake_klayout, compress=compress, verilog=verilog
        )
        if "OTHER" in verilog:
            with pytest.raises(LvsError, match="no resolvable pin order"):
                run_lvs(json.dumps(req))
            continue
        report = run_lvs(json.dumps(req))
        assert report["status"] == "match", report["mismatches"]
        assert report["environment"]["reference_sha256"] == digest(
            req["reference"]["netlist"]
        )
        outcomes.append(comparable(report))
    assert outcomes[1:] == outcomes[:-1]


def test_klayout_runset_names_a_damaged_reference(tmp_path, fake_klayout):
    req = _runset_request(
        tmp_path / "run",
        fake_klayout,
        compress=True,
        verilog=fx.GATE_LEVEL_VERILOG,
    )
    path = Path(req["reference"]["netlist"])
    path.write_bytes(path.read_bytes()[:12])

    with pytest.raises(LvsError) as raised:
        run_lvs(json.dumps(req))

    assert str(raised.value) == (
        f"could not decompress '{path}': truncated or corrupt gzip stream"
    )


def test_composite_reference_reads_gzipped_verilog_and_library(tmp_path):
    reports = []
    for name, compress in (("plain", False), ("gz", True)):
        root = tmp_path / name
        req = write_inputs(root)
        if compress:
            _gzip_in_place(req["reference"]["gate_level_verilog"][0])
            _gzip_in_place(req["reference"]["pin_order_files"][0])
        path = root / "request.json"
        path.write_text(json.dumps(req))
        reports.append(run_lvs(str(path)))
    plain, gzipped = reports

    assert plain["status"] == gzipped["status"] == "match", gzipped["mismatches"]
    assert gzipped["mismatches"] == plain["mismatches"]
    (recorded,) = gzipped["environment"]["reference_verilog"]
    assert recorded["sha256"] == digest(req["reference"]["gate_level_verilog"][0])
    saved = root / "report.json"
    saved.write_text(json.dumps(gzipped))
    assert check_lvs_report(str(saved))["status"] == "match"
