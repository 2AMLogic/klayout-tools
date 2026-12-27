"""Resume must agree with the Yosys reader on source text and frontend mode."""

import gzip
import json

import pytest

from klayout_tools.cli import main
from test_equiv_resume import HAVE_YOSYS
from test_equiv_resume_inputs import (
    _READMEM_SOURCE,
    _discard_diagnostic,
    _edit_memory_file,
    _fingerprint,
    _request,
    _stage_readmem_pair,
)

needs_yosys = pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed")
pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _cli(capsys, request_path, *flags):
    rc = main(["equiv", request_path, "--format", "json", *flags])
    captured = capsys.readouterr()
    return rc, json.loads(captured.err if rc == 1 else captured.out)


@needs_yosys
@pytest.mark.parametrize("compressed", [False, True], ids=["plain", "gzip"])
def test_cli_resume_discards_memory_read_split_by_carriage_return(
    tmp_path, capsys, compressed
):
    source = _READMEM_SOURCE.replace("$readmemb", "$read\rmemb")
    request_path = _stage_readmem_pair(tmp_path, source)
    if compressed:
        for name in ("gold", "gate"):
            data = (tmp_path / f"{name}.v").read_bytes()
            (tmp_path / f"{name}.v.gz").write_bytes(gzip.compress(data))
        request_path = _request(tmp_path, ["gold.v.gz"], ["gate.v.gz"])

    rc, initial = _cli(capsys, request_path)
    assert rc == 0 and initial["status"] == "equivalent"
    _edit_memory_file(tmp_path)
    resumed_rc, resumed = _cli(capsys, request_path, "--resume")
    fresh_rc, fresh = _cli(capsys, request_path)

    assert resumed["resume"]["resumed_stage"] == 0
    assert "$readmemb" in _discard_diagnostic(resumed)["message"]
    assert resumed_rc == fresh_rc != 0
    assert resumed["status"] == fresh["status"]


@needs_yosys
def test_cli_reorders_identical_bytes_with_different_frontends(tmp_path, capsys):
    guarded = """\
`ifndef TOP_DEFINED
`define TOP_DEFINED
module top(input clk, input a, output y);
  logic q;
  always @(posedge clk) q <= a;
  assign y = q;
endmodule
`endif
"""
    for path in ("a.sv", "b.v"):
        (tmp_path / path).write_bytes(guarded.replace("\n", "\r\n").encode("ascii"))
    (tmp_path / "gate.v").write_text(
        "module top(input clk, input a, output reg y);\n"
        "  always @(posedge clk) y <= a;\nendmodule\n",
        encoding="ascii",
    )
    request_path = _request(tmp_path, ["a.sv", "b.v"], ["gate.v"])
    rc, initial = _cli(capsys, request_path)
    assert rc == 0 and initial["status"] == "equivalent"
    rc, unchanged = _cli(capsys, request_path, "--resume")
    assert rc == 0 and unchanged["resume"]["resumed_stage"] == 1

    _request(tmp_path, ["b.v", "a.sv"], ["gate.v"])
    resumed_rc, resumed = _cli(capsys, request_path, "--resume")
    fresh_rc, fresh = _cli(capsys, request_path)
    assert resumed_rc == fresh_rc == 1
    message = resumed["error"]["message"]
    assert "b.v" in message and "syntax error" in message
    assert message == fresh["error"]["message"]


@pytest.mark.parametrize("side", ["gold", "gate"])
def test_source_fingerprint_uses_mode_independently_of_location(tmp_path, side):
    relocated = tmp_path / "moved"
    relocated.mkdir()
    sv = tmp_path / "a.sv"
    svh = relocated / "b.SVH"
    verilog = relocated / "b.v"
    for path in (sv, svh, verilog):
        path.write_bytes(b"// same bytes\r\n")

    def fingerprint(path):
        sources = {"gold": [str(sv)], "gate": [str(sv)]}
        sources[side] = [str(path)]
        return _fingerprint(**sources, engine_version="0")

    assert fingerprint(sv) == fingerprint(svh)
    assert fingerprint(sv) != fingerprint(verilog)
