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
from klayout_tools.lvs_netgen_includes import anchor_includes, library_includes
from lvs_composite_support import write_inputs
from test_lvs_gzip_inputs import MISWIRED, VERILOG, comparable, digest, request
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
def test_netgen_follows_nested_includes_beside_each_symlink(tmp_path):
    header, body = BUF_LIBRARY.split("\n", 1)
    body = body.rsplit(".ends", 1)[0]
    root = tmp_path / "run"
    lib_text = f".include a/cell.inc\n{header}\n.include b/cell.inc\n.ends\n"
    req = _source_route(root, lib_text=lib_text)
    wrapper = root / "cell.inc"
    wrapper.write_text(".include devices.spice\n")
    for name, devices in (("a", "* no devices\n"), ("b", body)):
        directory = root / name
        directory.mkdir()
        (directory / "cell.inc").symlink_to(wrapper)
        (directory / "devices.spice").write_text(devices)
    _gzip_netgen_inputs(req)

    report = run_lvs(json.dumps(req))
    assert report["status"] == "match", report["mismatches"]

    included = root / "b" / "devices.spice"
    _gzip_in_place(str(included))
    with pytest.raises(LvsError) as raised:
        run_lvs(json.dumps(req))
    assert f"netgen engine cannot read the gzipped file '{included}'" in str(
        raised.value
    )


@needs_netgen
@pytest.mark.parametrize("gzip_library", [False, True], ids=["plain", "gzipped"])
@pytest.mark.parametrize(
    "target", ["buf.inc.gz", "device$rev.spice", "lib/../device.spice"]
)
def test_netgen_source_route_refuses_a_gzipped_include(tmp_path, gzip_library, target):
    header, body = BUF_LIBRARY.split("\n", 1)
    body = body.rsplit(".ends", 1)[0]
    root = tmp_path / "run"
    req = _source_route(root, lib_text=f"{header}\n.include {target}\n.ends\n")
    if target.startswith("lib/"):
        revision = root / "models" / "rev2"
        revision.mkdir(parents=True)
        (root / "lib").symlink_to(revision, target_is_directory=True)
        (root / "device.spice").write_text("* lexical decoy\n")
    included = (root / target).resolve()
    included.write_text(body)
    library = req["reference"]["pin_order_files"][0]
    if gzip_library:
        _gzip_in_place(library)

    report = run_lvs(json.dumps(req))
    assert report["status"] == "match", report["mismatches"]
    (source,) = report["provenance"]["pin_order_sources"]
    assert source["includes"] == [
        {
            "path": {
                "scope": "repo",
                "path": included.relative_to(tmp_path.resolve()).as_posix(),
            },
            "sha256": digest(str(included)),
        }
    ]

    _gzip_in_place(str(included))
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


@needs_netgen
@pytest.mark.parametrize("quote", ['"', "'"], ids=["double", "single"])
def test_netgen_source_route_refuses_a_quoted_include_it_would_cut(tmp_path, quote):
    """Netgen does not open the first word of a quoted name holding a space, so a
    decompressed copy naming that word would change what it reads."""
    header, body = BUF_LIBRARY.split("\n", 1)
    body = body.rsplit(".ends", 1)[0]
    root = tmp_path / "run"
    include = f".include {quote}model devices.spice{quote}"
    req = _source_route(root, lib_text=f"{header}\n{include}\n.ends\n")
    (root / "model").write_text(body)
    (root / "model devices.spice").write_text(body.replace("w=520000u", "w=1040000u"))
    assert run_lvs(json.dumps(req))["status"] == "mismatch"

    _gzip_in_place(req["reference"]["pin_order_files"][0])
    with pytest.raises(LvsError, match="cannot preserve its include"):
        run_lvs(json.dumps(req))


@pytest.mark.parametrize(
    "directive",
    [
        '.include "a b.spice"',
        ".include 'a b.spice'",
        '.include "a\tb.spice"',
        '.include "a  b.spice"',
        '.include\n+ "a\n+ b.spice"',
        '.include "a.spice',
        '.include " a.spice"',
        ".include \"a.spice'",
    ],
)
def test_a_quoted_include_that_does_not_close_is_not_rewritten(tmp_path, directive):
    with pytest.raises(LvsError, match="cannot preserve its include"):
        anchor_includes(str(tmp_path / "lib.spice"), directive.encode())


@pytest.mark.parametrize(
    "directive", [".include a.spice", '.include "a.spice"', ".include 'a.spice' ; x"]
)
def test_a_whole_include_target_is_made_absolute(tmp_path, directive):
    copy = anchor_includes(str(tmp_path / "lib.spice"), directive.encode())

    assert copy == f".include {tmp_path / 'a.spice'}".encode()


@needs_netgen
@pytest.mark.parametrize("gzip_library", [False, True], ids=["plain", "gzipped"])
def test_check_follows_a_retargeted_include_symlink(
    tmp_path, tmp_path_factory, gzip_library
):
    header, body = BUF_LIBRARY.split("\n", 1)
    body = body.rsplit(".ends", 1)[0]
    external = tmp_path_factory.mktemp("external")
    for revision, width in (("v1", "w=520000u"), ("v2", "w=1040000u")):
        (external / revision).mkdir()
        (external / revision / "devices.spice").write_text(
            body.replace("w=520000u", width)
        )
    current = external / "current"
    current.symlink_to("v1", target_is_directory=True)
    included = current / "devices.spice"
    req = _source_route(
        tmp_path / "run", lib_text=f"{header}\n.include {included}\n.ends\n"
    )
    if gzip_library:
        _gzip_in_place(req["reference"]["pin_order_files"][0])
    report = run_lvs(json.dumps(req))
    assert report["status"] == "match", report["mismatches"]
    (source,) = report["provenance"]["pin_order_sources"]
    assert [i["path"] for i in source["includes"]] == [str(included)]
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report))
    assert check_lvs_report(str(saved))["status"] == "match"

    current.unlink()
    current.symlink_to("v2", target_is_directory=True)

    assert run_lvs(json.dumps(req))["status"] == "mismatch"
    assert check_lvs_report(str(saved))["status"] == "drifted"


def test_include_records_keep_the_names_netgen_opens(tmp_path):
    """A symlink stays in the recorded name, also when ``..`` follows it (folding
    that would name the sibling); each name for one file is recorded, and a
    directory linked to itself does not recurse."""
    run = tmp_path / "run"
    (tmp_path / "models" / "rev2").mkdir(parents=True)
    (tmp_path / "v1").mkdir()
    run.mkdir()
    (run / "lib").symlink_to(tmp_path / "models" / "rev2", target_is_directory=True)
    (tmp_path / "current").symlink_to("v1", target_is_directory=True)
    (run / "self").symlink_to(".", target_is_directory=True)
    (tmp_path / "models" / "device.spice").write_text("* real\n")
    (run / "device.spice").write_text("* lexical decoy\n")
    (tmp_path / "v1" / "a.spice").write_text("* a\n")
    (run / "loop.spice").write_text(".include self/loop.spice\n")
    library = run / "top.spice"
    library.write_text(
        ".include lib/../device.spice\n.include ../v1/a.spice\n"
        ".include ../current/a.spice\n.include loop.spice\n"
    )

    records = library_includes(str(library), library.read_bytes())

    assert [r["path"] for r in records] == [
        f"{run}/lib/../device.spice",
        str(tmp_path / "v1" / "a.spice"),
        str(tmp_path / "current" / "a.spice"),
        str(run / "loop.spice"),
        str(run / "self" / "loop.spice"),
    ]
    assert records[0]["sha256"] == digest(str(tmp_path / "models" / "device.spice"))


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
