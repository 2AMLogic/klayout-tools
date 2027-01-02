"""Command-scored functional regressions through the CLI and signoff grader."""

import json
import sys

import pytest

from klayout_tools.cli import main
from test_functional_verification_verilog_top import needs_icarus
from test_signoff import STA_MULTI_CORNER_CLEAN_ENVELOPE, _digital_item_5, _write

_RUNNER = """\
import json, os, subprocess
from pathlib import Path

sources = ["../and2.v", "../tb.v"]
subprocess.run(["iverilog", "-s", "tb", "-o", "image", *sources], check=True)
output = subprocess.check_output(["vvp", "image"], text=True).splitlines()
observed = [line for line in output if line.startswith("OUT ")]
expected = ["OUT " + str(int(a) & int(b)) for a, b in
            (line.split() for line in Path("stimulus.txt").read_text().splitlines())]
passed = observed == expected
print("Runner output belongs in its log")
summary = {"tests": [{"name": "replay", "status": "passed" if passed else "failed"}],
           "test_count": 1, "passed_count": int(passed),
           "failed_count": int(not passed), "skipped_count": 0}
Path(os.environ["KLT_FV_SUMMARY"]).write_text(json.dumps(summary))
raise SystemExit(0 if passed else 9)
"""

_BENCH = """\
module tb;
  reg a, b; wire y; integer fd, k, n;
  and2 dut(a, b, y);
  initial begin
    fd = $fopen("stimulus.txt", "r");
    for (k = 0; k < 4; k = k + 1) begin
      n = $fscanf(fd, "%d %d", a, b);
      #1; $display("OUT %b", y);
    end
    $finish;
  end
endmodule
"""


def _cli(request, capsys, code, *args):
    rc = main(["functional-verification", str(request), "--format", "json", *args])
    out = capsys.readouterr()
    assert rc == code, out
    return json.loads(out.err if code == 1 else out.out)


@needs_icarus
def test_bit_exact_replay_grades_item_5(tmp_path, capsys):
    work = tmp_path / "suite"
    work.mkdir()
    (work / "runner.py").write_text(_RUNNER)
    (work / "stimulus.txt").write_text("0 0\n0 1\n1 0\n1 1\n")
    (tmp_path / "tb.v").write_text(_BENCH)
    request = tmp_path / "request.json"
    command = {
        "argv": [sys.executable, "runner.py"],
        "cwd": "suite",
        "inputs": ["suite/runner.py", "suite/stimulus.txt"],
    }
    request.write_text(
        json.dumps(
            {
                "sources": ["and2.v", "tb.v"],
                "hdl_toplevel": "and2",
                "testbench": {"command": command},
            }
        )
    )
    sta = _write(tmp_path, "sta.json", STA_MULTI_CORNER_CLEAN_ENVELOPE)
    for expr, code, verdict in [("a & b", 0, "pass"), ("a", 3, "fail")]:
        (tmp_path / "and2.v").write_text(
            f"module and2(input a,b, output y); assign y = {expr}; endmodule"
        )
        report = _cli(request, capsys, code)
        assert report["status"] == verdict
        assert report["environment"]["sdf"] is None
        assert report["environment"]["command"]["argv"] == command["argv"]
        fv = _write(tmp_path, "fv.json", report)
        assert _digital_item_5(tmp_path, [sta, fv])["status"] == (
            "met" if code == 0 else "unmet"
        )


def _summary(*statuses):
    return {
        "tests": [{"name": f"case{i}", "status": s} for i, s in enumerate(statuses)],
        "test_count": len(statuses),
        **{f"{s}_count": statuses.count(s) for s in ("passed", "failed", "skipped")},
    }


@pytest.fixture
def request_file(tmp_path):
    (tmp_path / "dut.v").write_text("module dut; endmodule")
    (tmp_path / "runner.py").write_text(
        "import os, shutil, sys\n"
        "shutil.copyfile('score.json', os.environ['KLT_FV_SUMMARY'])\n"
        "sys.exit(int(sys.argv[1]))\n"
    )
    (tmp_path / "score.json").write_text(json.dumps(_summary("passed", "skipped")))
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "sources": ["dut.v"],
                "hdl_toplevel": "dut",
                "testbench": {
                    "command": {
                        "argv": [sys.executable, "runner.py", "0"],
                        "inputs": ["runner.py", "score.json"],
                    }
                },
            }
        )
    )
    return request


@pytest.mark.parametrize("status,exit_code", [("passed", 42), ("failed", 0)])
def test_command_and_tests_must_both_pass(request_file, capsys, status, exit_code):
    doc = json.loads(request_file.read_text())
    doc["testbench"]["command"]["argv"][-1] = str(exit_code)
    request_file.write_text(json.dumps(doc))
    request_file.with_name("score.json").write_text(json.dumps(_summary(status)))
    report = _cli(request_file, capsys, 3)
    assert report["status"] == "fail"
    assert report["environment"]["command"]["exit_code"] == exit_code
    assert report["tests"][0]["status"] == status


@pytest.mark.parametrize(
    "raw",
    [
        "broken json",
        "[]",
        "{}",
        json.dumps(_summary()),
        json.dumps(_summary("skipped")),
        json.dumps({**_summary("passed"), "passed_count": True}),
        json.dumps({**_summary("passed"), "failed_count": 1}),
        json.dumps({**_summary("passed"), "test_count": 2}),
        json.dumps(_summary("unknown")),
        json.dumps({**_summary("passed"), "tests": [{"status": "passed"}]}),
    ],
)
def test_invalid_summary_is_a_run_error(request_file, capsys, raw):
    request_file.with_name("score.json").write_text(raw)
    assert "summary" in _cli(request_file, capsys, 1)["error"]["message"]


def test_fresh_summary_required_even_in_reused_outdir(request_file, capsys):
    _cli(request_file, capsys, 0)
    request_file.with_name("runner.py").write_text("print('no summary this run')")
    assert "summary" in _cli(request_file, capsys, 1)["error"]["message"]


@pytest.mark.parametrize(
    "spec",
    [
        {"argv": ["missing-klt-test-runner"]},
        {
            "timeout_s": 0.02,
            "argv": [sys.executable, "-c", "import time; time.sleep(10)"],
        },
        {"argv": "python runner.py"},
        {"argv": []},
        {"argv": [123]},
        {"argv": [""]},
        {"cwd": "absent"},
        {"cwd": 5},
        {"timeout_s": -1},
        {"timeout_s": True},
        {"inputs": "runner.py"},
        {"inputs": ["absent"]},
        {"inputs": []},
        {"extra_key": True},
    ],
)
def test_invalid_recipe_or_launch(request_file, capsys, spec):
    doc = json.loads(request_file.read_text())
    doc["testbench"]["command"].update(spec)
    request_file.write_text(json.dumps(doc))
    assert (
        _cli(request_file, capsys, 1)["error"]["command"] == "functional-verification"
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("options", {"sdf": {}}),
        ("options", {"initial_state": {}}),
        ("options", {"trace": True}),
        ("options", {"coverage": True}),
        ("options", {"defines": {}}),
        ("parameters", {}),
        ("engine", "icarus"),
        ("env", {}),
        ("requires_tools", []),
        ("pdk", {}),
        ("testbench.module", "test_dut"),
        ("testbench.verilog_top", "tb"),
        ("testbench.plusargs", ["+a"]),
    ],
)
def test_rejects_inapplicable_fields(request_file, capsys, field, value):
    doc = json.loads(request_file.read_text())
    if field.startswith("testbench."):
        doc["testbench"][field.split(".")[1]] = value
    else:
        doc[field] = value
    request_file.write_text(json.dumps(doc))
    assert "testbench.command" in _cli(request_file, capsys, 1)["error"]["message"]


def test_rejects_mutations_and_pdk_flag(request_file, capsys):
    proposals = request_file.with_name("proposals.json")
    proposals.write_text(json.dumps({"scope": ["dut.v"], "proposals": []}))
    assert (
        "--mutations"
        in _cli(request_file, capsys, 1, "--mutations", str(proposals))["error"][
            "message"
        ]
    )
    assert (
        "--pdk" in _cli(request_file, capsys, 1, "--pdk", "sky130A")["error"]["message"]
    )


def test_offline_check_tracks_declared_files_and_request(
    request_file, capsys, monkeypatch
):
    import hashlib

    from klayout_tools import functional_verification_command as command

    report = _cli(request_file, capsys, 0)
    assert "testbench_module" not in report["environment"]
    command_inputs = report["environment"]["command"]["inputs"]
    for name, entry in zip(["runner.py", "score.json"], command_inputs, strict=True):
        assert (
            entry["sha256"]
            == hashlib.sha256(request_file.with_name(name).read_bytes()).hexdigest()
        )
    path = request_file.with_name("report.json")
    path.write_text(json.dumps(report))

    def forbidden(*args, **kwargs):
        pytest.fail("--check executed the command")

    monkeypatch.setattr(command, "run_in_group", forbidden)
    assert _cli(request_file, capsys, 0, "--check", str(path))["status"] == "match"
    for name, field in [
        ("runner.py", "environment.command.inputs[0].sha256"),
        ("score.json", "environment.command.inputs[1].sha256"),
        ("dut.v", "environment.sources[0].sha256"),
    ]:
        file = request_file.with_name(name)
        original = file.read_bytes()
        file.write_bytes(original + b"\n")
        check = _cli(request_file, capsys, 3, "--check", str(path))
        assert check["status"] == "drifted"
        assert field in [c["field"] for c in check["checks"] if not c["match"]]
        file.write_bytes(original)
    doc = json.loads(request_file.read_text())
    doc["testbench"]["command"]["timeout_s"] = 8
    request_file.write_text(json.dumps(doc))
    assert [
        c["field"]
        for c in _cli(request_file, capsys, 3, "--check", str(path))["checks"]
        if not c["match"]
    ] == ["provenance.request_sha256"]


def test_committed_command_inputs_required(request_file, capsys):
    report = _cli(request_file, capsys, 0)
    path = request_file.with_name("report.json")
    report["environment"]["command"]["inputs"].pop()
    path.write_text(json.dumps(report))
    assert (
        "inputs[1]"
        in _cli(request_file, capsys, 1, "--check", str(path))["error"]["message"]
    )
    del report["environment"]["command"]
    path.write_text(json.dumps(report))
    assert (
        "environment.command"
        in _cli(request_file, capsys, 1, "--check", str(path))["error"]["message"]
    )
