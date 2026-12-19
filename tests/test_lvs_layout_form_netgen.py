"""Library SHA-256 provenance, ``--check`` drift, and Netgen source-reading
unit tests for ``layout.form: "subckt-call"`` (issue #8306).

Split out of ``test_lvs_layout_form.py`` so both modules stay below the
500-line per-file ceiling; the corpus-gated AES tests live in
``test_lvs_layout_form.py``.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

from klayout_tools import lvs_netgen
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, check_lvs_report, rerun_lvs_report, run_lvs
from klayout_tools.lvs_netgen import _NETGEN_ENGINE_VERSION_RE, _resolve_netgen_binary

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "schemas"
    / "lvs-response.schema.json"
)

BUF_LAYOUT = """\
.subckt sky130_fd_sc_hd__buf_1 VGND VPWR X A VPB VNB
X0 a_int A VGND VNB sky130_fd_pr__nfet_01v8 ad=0.1 pd=1 as=0.1 ps=1 w=0.52 l=0.15
X1 a_int A VPWR VPB sky130_fd_pr__pfet_01v8_hvt ad=0.2 pd=2 as=0.2 ps=2 w=0.79 l=0.15
X2 X a_int VGND VNB sky130_fd_pr__nfet_01v8 ad=0.1 pd=1 as=0.1 ps=1 w=0.52 l=0.15
X3 X a_int VPWR VPB sky130_fd_pr__pfet_01v8_hvt ad=0.2 pd=2 as=0.2 ps=2 w=0.79 l=0.15
.ends
.subckt top A X VPWR VGND
Xbuf VGND VPWR X A VPWR VGND sky130_fd_sc_hd__buf_1
.ends
"""

BUF_LIBRARY = """\
.subckt sky130_fd_sc_hd__buf_1 A VGND VNB VPB VPWR X
X0 a_int A VGND VNB sky130_fd_pr__nfet_01v8 w=520000u l=150000u
X1 a_int A VPWR VPB sky130_fd_pr__pfet_01v8_hvt w=790000u l=150000u
X2 X a_int VGND VNB sky130_fd_pr__nfet_01v8 w=520000u l=150000u
X3 X a_int VPWR VPB sky130_fd_pr__pfet_01v8_hvt w=790000u l=150000u
.ends
"""

BUF_VERILOG = """\
module top (A, X, VPWR, VGND);
  input A, VPWR, VGND;
  output X;
  sky130_fd_sc_hd__buf_1 u0 (
    .A(A), .VGND(VGND), .VNB(VGND), .VPB(VPWR), .VPWR(VPWR), .X(X)
  );
endmodule
"""

MINI_NETGEN_SETUP = """\
permute default
property default
foreach dev {sky130_fd_pr__nfet_01v8 sky130_fd_pr__pfet_01v8_hvt} {
    permute "-circuit1 $dev" 1 3
    permute "-circuit2 $dev" 1 3
    property "-circuit1 $dev" tolerance {w 0.01} {l 0.01}
    property "-circuit2 $dev" tolerance {w 0.01} {l 0.01}
    property "-circuit1 $dev" delete as ad ps pd
    property "-circuit2 $dev" delete as ad ps pd
}
"""


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    return tmp_path


def _write(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def validate_schema(report: dict) -> None:
    import jsonschema

    jsonschema.validate(report, json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def netgen_info() -> tuple[str | None, tuple[int, ...] | None]:
    try:
        binary = _resolve_netgen_binary({}, ".")
    except LvsError:
        return None, None
    completed = subprocess.run(
        [binary, "-batch"], input="quit\n", capture_output=True, text=True, timeout=15
    )
    match = _NETGEN_ENGINE_VERSION_RE.search(completed.stdout or "")
    if not match:
        return binary, None
    parts = tuple(int(p) for p in match.group(1).split(".") if p.isdigit())
    return binary, parts


def _buf_gate_request(
    tmp_path: Path,
    *,
    engine: str = "klayout",
    layout_text: str = BUF_LAYOUT,
    lib_text: str = BUF_LIBRARY,
    setup: str | None = None,
) -> tuple[dict, Path]:
    lib_path = tmp_path / "buf_lib.spice"
    _write(lib_path, lib_text)
    req: dict = {
        "engine": engine,
        "layout": {
            "netlist": _write(tmp_path / "layout.spice", layout_text),
            "top": "top",
            "deck": "sky130",
            "form": "subckt-call",
        },
        "reference": {
            "netlist": _write(tmp_path / "ref.v", BUF_VERILOG),
            "top": "top",
            "form": "gate-level-verilog",
            "pin_order_files": [str(lib_path)],
        },
    }
    if setup is not None:
        req["options"] = {"netgen_setup": _write(tmp_path / "setup.tcl", setup)}
    return req, lib_path


def test_pin_order_sources_record_sha256_and_check_detects_library_drift(
    tmp_path, capsys
):
    req, lib_path = _buf_gate_request(tmp_path)
    report = run_lvs(json.dumps(req))
    validate_schema(report)
    (source,) = report["provenance"]["pin_order_sources"]
    assert source["sha256"] == hashlib.sha256(lib_path.read_bytes()).hexdigest()

    report_path = tmp_path / "saved.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")

    # Intact library -> match (exit 0).
    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    # Changed library -> drifted (exit 3), naming the changed library in JSON and text.
    original_bytes = lib_path.read_bytes()
    lib_path.write_text(
        BUF_LIBRARY.replace("w=520000u", "w=1040000u", 1), encoding="utf-8"
    )
    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 3
    drifted = json.loads(capsys.readouterr().out)
    assert drifted["status"] == "drifted"
    (bad,) = [c for c in drifted["checks"] if not c["match"]]
    assert bad["field"] == "provenance.pin_order_sources[0].sha256"
    # Issue #9778: a library inside the checkout is recorded (and named)
    # repo-relative, so the report verifies from any clone.
    assert bad["file"] == lib_path.name
    assert main(["lvs", "--check", str(report_path), "--format", "text"]) == 3
    assert lib_path.name in capsys.readouterr().out

    # Missing library -> unverifiable (exit 4).
    lib_path.unlink()
    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 4
    missing = json.loads(capsys.readouterr().out)
    assert missing["status"] == "unverifiable"

    # Restored library -> match (exit 0).
    lib_path.write_bytes(original_bytes)
    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    # Legacy report without sha256 records replays identically under --check/--rerun.
    legacy = json.loads(report_path.read_text(encoding="utf-8"))
    for entry in legacy["provenance"]["pin_order_sources"]:
        del entry["sha256"]
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(json.dumps(legacy), encoding="utf-8")
    assert check_lvs_report(str(legacy_path))["status"] == "match"
    rerun = rerun_lvs_report(str(legacy_path))
    assert rerun["status"] == "match" and rerun["drift"] == []


def test_netgen_subckt_call_layout_passes_original_layout_libraries_and_verilog(
    tmp_path, monkeypatch
):
    req, lib_path = _buf_gate_request(
        tmp_path, engine="netgen", setup=MINI_NETGEN_SETUP
    )
    extra_lib = tmp_path / "fill_lib.spice"
    extra_lib.write_text(".subckt fill_1 VGND VPWR\n.ends\n", encoding="utf-8")
    req["reference"]["pin_order_files"] = [str(extra_lib), str(lib_path)]
    captured: list[tuple[list[str], str]] = []

    real_run = subprocess.run
    monkeypatch.setattr(lvs_netgen.shutil, "which", lambda c: "/opt/netgen")

    def fake_run(cmd, *args, **kwargs):
        if cmd[0] != "/opt/netgen":
            return real_run(cmd, *args, **kwargs)
        script = Path(cmd[-1]).read_text(encoding="utf-8")
        captured.append((list(cmd), script))
        log_match = re.search(r"(\S+comp\.out)", script)
        assert log_match is not None, script
        Path(log_match.group(1).replace("\\", "")).write_text(
            "Final result: Circuits match uniquely.\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, "Netgen 1.5.316 compiled\n", "")

    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)
    report = run_lvs(json.dumps(req))
    assert report["status"] == "match"
    (cmd, script) = captured[0]
    assert cmd[:3] == ["/opt/netgen", "-batch", "source"]
    assert "-blackbox" not in script
    assert str(tmp_path / "layout.spice") in script
    assert script.index(str(extra_lib)) < script.index(str(lib_path))
    assert script.index(str(lib_path)) < script.index(str(tmp_path / "ref.v"))


def test_netgen_subckt_call_gate_level_verilog_clean_wire_and_library_width_faults(
    tmp_path, capsys
):
    binary, _ = netgen_info()
    if binary is None:
        pytest.skip("netgen is not installed on this machine")

    req, lib_path = _buf_gate_request(
        tmp_path, engine="netgen", setup=MINI_NETGEN_SETUP
    )
    req_path = tmp_path / "req.json"
    saved_path = tmp_path / "report.json"
    req_path.write_text(json.dumps(req), encoding="utf-8")

    assert main(["lvs", str(req_path), "-o", str(saved_path), "--format", "json"]) == 0
    clean = json.loads(capsys.readouterr().out)
    assert clean["status"] == "match" and clean["error_count"] == 0
    validate_schema(clean)

    # Wire fault in layout -> mismatch (exit 3).
    fault_req, _ = _buf_gate_request(
        tmp_path / "wire_fault",
        engine="netgen",
        layout_text=BUF_LAYOUT.replace("Xbuf VGND VPWR X A", "Xbuf VGND VPWR X VGND"),
        setup=MINI_NETGEN_SETUP,
    )
    (tmp_path / "wire_req.json").write_text(json.dumps(fault_req), encoding="utf-8")
    assert main(["lvs", str(tmp_path / "wire_req.json"), "--format", "json"]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "mismatch"

    # Doubling X0's width in the cell library is caught both fresh and on --rerun.
    original_lib = lib_path.read_text(encoding="utf-8")
    lib_path.write_text(
        original_lib.replace("w=520000u", "w=1040000u", 1), encoding="utf-8"
    )
    assert main(["lvs", str(req_path), "--format", "json"]) == 3
    wide = json.loads(capsys.readouterr().out)
    assert wide["status"] == "mismatch"
    assert wide["category_error_counts"].get("device.property", 0) >= 1
    assert main(["lvs", "--check", str(saved_path), "--rerun", "--format", "json"]) == 3
    capsys.readouterr()
    lib_path.write_text(original_lib, encoding="utf-8")
    assert main(["lvs", "--check", str(saved_path), "--rerun", "--format", "json"]) == 0
    capsys.readouterr()


def test_pdk_rooted_and_portable_external_library_checks(tmp_path):
    (tmp_path / "pdk" / "sky130A" / "libs.tech").mkdir(parents=True)
    pdk_dir = tmp_path / "pdk" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "spice"
    lib_file = Path(_write(pdk_dir / "sky130_fd_sc_hd.spice", BUF_LIBRARY))
    req = {
        "layout": {
            "netlist": _write(tmp_path / "layout.spice", BUF_LAYOUT),
            "top": "top",
            "deck": "sky130",
            "form": "subckt-call",
        },
        "reference": {
            "netlist": _write(tmp_path / "ref.v", BUF_VERILOG),
            "top": "top",
            "form": "gate-level-verilog",
            "library": "sky130_fd_sc_hd",
            "pdk": "sky130A",
            "pdk_root": str(tmp_path / "pdk"),
        },
    }
    report = run_lvs(json.dumps(req))
    assert report["provenance"]["pin_order_sources"][0]["path"].startswith("$PDK_ROOT/")
    report_path = Path(_write(tmp_path / "pdk_report.json", json.dumps(report)))
    assert check_lvs_report(str(report_path))["status"] == "match"

    intact = lib_file.read_bytes()
    lib_file.write_text(BUF_LIBRARY.replace("w=520000u", "w=1040000u", 1))
    assert check_lvs_report(str(report_path))["status"] == "drifted"
    lib_file.unlink()
    assert check_lvs_report(str(report_path))["status"] == "unverifiable"
    lib_file.write_bytes(intact)
    assert check_lvs_report(str(report_path))["status"] == "match"

    # External library rewritten by portable_paths: true -> unverifiable under --check.
    ext_dir = tmp_path.parent / f"{tmp_path.name}_ext"
    ext_lib = _write(ext_dir / "ext_lib.spice", BUF_LIBRARY)
    ext_req, _ = _buf_gate_request(tmp_path / "ext_case")
    ext_req["reference"]["pin_order_files"] = [ext_lib]
    ext_req["portable_paths"] = True
    ext_report = run_lvs(json.dumps(ext_req))
    ext_report_path = _write(tmp_path / "ext_report.json", json.dumps(ext_report))
    assert check_lvs_report(ext_report_path)["status"] == "unverifiable"


def test_pdk_root_recorded_on_another_host_falls_back_to_host_pdk_root(
    tmp_path, monkeypatch
):
    (tmp_path / "pdk" / "sky130A" / "libs.tech").mkdir(parents=True)
    pdk_dir = tmp_path / "pdk" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "spice"
    _write(pdk_dir / "sky130_fd_sc_hd.spice", BUF_LIBRARY)
    req = {
        "layout": {
            "netlist": _write(tmp_path / "layout.spice", BUF_LAYOUT),
            "top": "top",
            "deck": "sky130",
            "form": "subckt-call",
        },
        "reference": {
            "netlist": _write(tmp_path / "ref.v", BUF_VERILOG),
            "top": "top",
            "form": "gate-level-verilog",
            "library": "sky130_fd_sc_hd",
            "pdk": "sky130A",
            "pdk_root": str(tmp_path / "pdk"),
        },
    }
    report = run_lvs(json.dumps(req))
    # The report was written on a host whose PDK root is absent on this one.
    report["reference_conversion"]["pdk_root"] = str(tmp_path / "other-host" / "pdk")
    report_path = _write(tmp_path / "foreign_root_report.json", json.dumps(report))

    # $PDK_ROOT outranks the host's other PDK stores, so this is deterministic
    # whatever PDK installs the verifying host happens to carry.
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))
    assert check_lvs_report(report_path)["status"] == "match"


def test_netgen_flatten_falls_back_to_serialized_spice(tmp_path, monkeypatch):
    req, _ = _buf_gate_request(tmp_path, engine="netgen")
    req["options"] = {"flatten_layout": True, "flatten_reference": True}
    captured: list[str] = []
    real_run = subprocess.run
    monkeypatch.setattr(lvs_netgen.shutil, "which", lambda c: "/opt/netgen")

    def fake_run(cmd, *args, **kwargs):
        if cmd[0] != "/opt/netgen":
            return real_run(cmd, *args, **kwargs)
        script = Path(cmd[-1])
        captured.append(script.read_text())
        assert script.with_name("layout.spice").is_file()
        assert script.with_name("reference.spice").is_file()
        script.with_name("comp.out").write_text(
            "Final result: Netlists do not match.\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, "Netgen 1.5.316 compiled\n", "")

    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)
    run_lvs(json.dumps(req))
    (script,) = captured
    assert "readnet verilog" not in script
