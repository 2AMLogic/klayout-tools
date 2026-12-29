"""Issue #10067: Icarus's ``VPI error: Could not insert intermodpath!`` is an
SDF diagnostic of its own, with or without a companion ``SDF ERROR:`` line.

``$sdf_annotate`` reports an ``INTERCONNECT`` entry whose interconnect modpath
it could not insert in two places: ``SDF ERROR: <file>:<line>: Could not find
intermodpath!`` on stdout, and ``VPI error: Could not insert intermodpath!``
on stderr, followed by one tab-indented line per endpoint naming the two
pins. The transcript gate keyed on the ``SDF`` markers alone, so a transcript
carrying the ``VPI error:`` lines without the ``SDF ERROR:`` ones -- the
issue's report: one such line in a ~310k-entry ``INTERCONNECT`` annotation,
``annotated: true``, no ``dropped`` class -- passed as a fully annotated run
although that entry's net delay was never applied. The scan now treats the
standalone ``VPI error:`` line as an actionable diagnostic in either
transcript and carries its ``port1``/``port2`` detail lines with it.

The fixtures are those of the stubbed-runner tier that already covers the
``SDF ERROR`` gate (``test_functional_verification``) and of the #5769
arc-attribution tests (``test_functional_verification_sdf_refusal_details``),
so the VPI-only record is replayed against the same request, runner double and
annotation files those tests use. The one real-Icarus test pins which stream
each line reaches and that the scanned text is what Icarus 13.0 writes.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner as _FakeRunner
from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv
from klayout_tools.cli import main
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_sdf_diagnostics import (
    _sdf_located_first,
)
from klayout_tools.functional_verification_sdf_pipeline import (
    verify_sdf_diagnostics,
)
from test_functional_verification import (
    _RESULTS_XML_WITH_SKIP,
    _sdf_request,
    _stub_runner,
    _write,
)
from test_functional_verification_sdf_internal_bit_select import (
    _DUT_V,
    _sdf_text,
)
from test_functional_verification_sdf_refusal_details import (
    _FAN_DEFERRED_LINE,
    _FAN_DUT_V,
    _FAN_SDF,
    _TESTBENCH,
    _TIMINGCHECK_LINE,
    _intermodpath_line,
)

#: The record exactly as the issue's transcript carried it and as Icarus 13.0
#: writes it (measured: ``vvp`` stderr, tab-indented detail lines): the head
#: line, then one line per endpoint. No ``SDF ERROR:`` accompanies it.
_VPI_HEAD = "VPI error: Could not insert intermodpath!"
_PORT1 = "port1 = Y, port1_has_index = 0, port1_bit_index = 0"
_PORT2 = "port2 = B1, port2_has_index = 0, port2_bit_index = 0"
_VPI_RECORD = f"{_VPI_HEAD}\n\t{_PORT1}\n\t{_PORT2}\n"

#: A bit-selected port as Icarus names it (measured on the #5705 shape).
_BIT_PORT1 = "port1 = a, port1_has_index = 1, port1_bit_index = 0"


def _record(*details: str) -> str:
    """The actionable diagnostic the scan reports for one rejection whose
    detail lines are ``details`` -- the head line alone when there are
    none."""
    if not details:
        return _VPI_HEAD
    return f"{_VPI_HEAD} ({'; '.join(details)})"


# --------------------------------------------------------------------------- #
# `_scan_sdf_diagnostics`
# --------------------------------------------------------------------------- #


def test_scan_reports_the_rejection_with_both_ports(tmp_path):
    log = _write(tmp_path / "test_icarus.log", "fake test log\n" + _VPI_RECORD)

    assert fv._scan_sdf_diagnostics(log) == ([_record(_PORT1, _PORT2)], {})


def test_scan_limits_the_rejection_to_two_port_lines(tmp_path):
    log = _write(tmp_path / "test_icarus.log", _VPI_RECORD + f"\t{_BIT_PORT1}\n")

    assert fv._scan_sdf_diagnostics(log) == ([_record(_PORT1, _PORT2)], {})


@pytest.mark.parametrize(
    "transcript, expected",
    [
        pytest.param(_VPI_HEAD + "\n", _record(), id="head-line-only"),
        pytest.param(
            f"{_VPI_HEAD}\n\t{_PORT1}\n",
            _record(_PORT1),
            id="head-and-port1-only",
        ),
        pytest.param(
            _VPI_RECORD.replace("\t", "    "),
            _record(_PORT1, _PORT2),
            id="space-indented-details",
        ),
        pytest.param(
            f"{_VPI_HEAD}\n\t{_BIT_PORT1}\n\t{_PORT2}\n",
            _record(_BIT_PORT1, _PORT2),
            id="bit-selected-port",
        ),
        pytest.param(
            f"{_VPI_HEAD}\n"
            "\tport1 = Y, port1_has_index = 0, port1_bit_ind   5.00ns INFO  "
            "cocotb.regression   x\n"
            f"\t{_PORT2}\n",
            _record(),
            id="detail-line-spliced-by-a-log-flush",
        ),
        pytest.param(
            f"{_VPI_HEAD}\n0.00ns INFO     cocotb.regression   x\n"
            f"\t{_PORT1}\n\t{_PORT2}\n",
            _record(),
            id="details-no-longer-adjacent",
        ),
    ],
)
def test_scan_fails_on_an_incomplete_rejection_record(tmp_path, transcript, expected):
    """A missing or corrupted detail line never turns the rejection into a
    pass: the head line alone is the diagnostic, and the detail lines attach
    only when they follow it directly in Icarus's own shape."""
    log = _write(tmp_path / "test_icarus.log", transcript)

    assert fv._scan_sdf_diagnostics(log) == ([expected], {})


@pytest.mark.parametrize(
    "line",
    [
        "   695.00ns INFO     cocotb.regression   an earlier run logged "
        '"VPI error: Could not insert intermodpath!"',
        "found 0 occurrences of VPI error: Could not insert intermodpath! "
        "in the build log",
        "VPI error: Could not insert intermodpath! (quoted by this test)",
        f"\t{_PORT1}",
    ],
)
def test_scan_leaves_output_that_merely_quotes_the_rejection_alone(tmp_path, line):
    """Only the simulator's standalone line is a diagnostic. A test's own
    output that quotes the string inside a longer line, and a detail line
    with no rejection before it, stay ordinary output."""
    log = _write(tmp_path / "test_icarus.log", "fake test log\n" + line + "\n")

    assert fv._scan_sdf_diagnostics(log) == ([], {})


#: Captured from a real run with a helper process printing during annotation:
#: its newline lands after the head, and its next text before ``port2``.
_INTERLEAVED_RECORD = (
    f"progress 1152{_VPI_HEAD}\n\n\t{_PORT1}\nprogress 1153\t{_PORT2}\n"
)


@pytest.mark.parametrize(
    "record",
    [
        _INTERLEAVED_RECORD,
        _INTERLEAVED_RECORD.replace(f"\t{_PORT1}", f"progress 1154\t{_PORT1}"),
        f"progress {_VPI_HEAD}\na\nb\nc\n\t{_PORT1}\n",
    ],
)
def test_scan_counts_records_split_by_concurrent_output(tmp_path, record):
    log = _write(tmp_path / "test_icarus.log", record * 3)

    assert fv._scan_sdf_diagnostics(log) == ([_record()] * 3, {})


def test_scan_gives_a_port1_line_to_the_nearest_head_only(tmp_path):
    text = f"saw {_VPI_HEAD}\n{_INTERLEAVED_RECORD}"
    log = _write(tmp_path / "test_icarus.log", text)

    assert fv._scan_sdf_diagnostics(log) == ([_record()], {})


def test_scan_reports_each_rejection_once_with_its_own_ports(tmp_path):
    """Two rejections in a row (the shape of a fanout-N net): two
    diagnostics, each carrying the detail lines that follow its own head."""
    log = _write(tmp_path / "test_icarus.log", _VPI_RECORD * 2)

    assert fv._scan_sdf_diagnostics(log) == ([_record(_PORT1, _PORT2)] * 2, {})


def test_located_diagnostics_are_quoted_before_rejections():
    """A refusal quotes the first few diagnostics, so the ``<file>:<line>``
    lines -- the ones that find an entry in a large SDF -- come before the
    records that name bare port names; each group keeps transcript order, and
    the list itself is left as the scan returned it."""
    located_a = _intermodpath_line("route.sdf", 9).rstrip("\n")
    located_b = "SDF ERROR: route.sdf:2976: Unable to match ModPath D -> Q in gcd._647_"
    diagnostics = [_record(_PORT1, _PORT2), located_a, _record(), located_b]

    assert _sdf_located_first(diagnostics) == [
        located_a,
        located_b,
        _record(_PORT1, _PORT2),
        _record(),
    ]
    assert diagnostics[0] == _record(_PORT1, _PORT2)


def test_scan_keeps_the_conventional_diagnostics_beside_a_rejection(tmp_path):
    """The merged shape of a real run: the benign class stays counted, the
    companion ``SDF ERROR`` stays its own diagnostic, and the rejection is
    one more -- never folded into either."""
    log = _write(
        tmp_path / "test_icarus.log",
        _VPI_RECORD + _intermodpath_line("route.sdf", 9) + _TIMINGCHECK_LINE,
    )

    actionable, dropped = fv._scan_sdf_diagnostics(log)

    assert actionable == [
        _record(_PORT1, _PORT2),
        _intermodpath_line("route.sdf", 9).rstrip("\n"),
    ]
    assert dropped == {"timingcheck": 1}


# --------------------------------------------------------------------------- #
# End to end on the stubbed-runner tier
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("transcript", ["extra_build_log", "extra_test_log"])
def test_stubbed_sdf_fails_on_a_vpi_only_transcript(tmp_path, monkeypatch, transcript):
    """The issue's record: the simulator exits 0, `results.xml` is green (this
    fixture's is), no ``SDF ERROR:`` is printed -- and the run still fails,
    naming the two pins whose net delay was not applied."""
    request_path = _sdf_request(tmp_path)
    _stub_runner(
        monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP, **{transcript: _VPI_RECORD})
    )

    with pytest.raises(
        FunctionalVerificationError, match="did not fully apply"
    ) as excinfo:
        run_functional_verification(request_path)

    message = str(excinfo.value)
    assert "did not fully apply: 1 diagnostic(s) in the icarus transcript" in message
    assert _record(_PORT1, _PORT2) in message
    # No dropped class exists for it: an unapplied net delay is a failure,
    # never an exemption.
    assert getattr(excinfo.value, "details", None) is None


def test_cli_exits_1_on_a_vpi_only_transcript(tmp_path, monkeypatch, capsys):
    request_path = _sdf_request(tmp_path)
    _stub_runner(
        monkeypatch,
        _FakeRunner(_RESULTS_XML_WITH_SKIP, extra_test_log=_VPI_RECORD),
    )

    exit_code = main(["functional-verification", request_path, "--format", "json"])

    assert exit_code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "functional-verification"
    assert _record(_PORT1, _PORT2) in error["message"]
    assert "sdf" not in error


def test_stubbed_sdf_passes_when_a_test_merely_quotes_the_rejection(
    tmp_path, monkeypatch
):
    request_path = _sdf_request(tmp_path)
    _stub_runner(
        monkeypatch,
        _FakeRunner(
            _RESULTS_XML_WITH_SKIP,
            extra_test_log=(
                "   695.00ns INFO     cocotb.regression   an earlier run logged "
                '"VPI error: Could not insert intermodpath!"\n'
                f"\t{_PORT2}\n"
            ),
        ),
    )

    report = run_functional_verification(request_path)

    assert report["status"] == "pass"
    assert report["environment"]["sdf"]["annotated"] is True
    assert report["environment"]["sdf"]["partial"] is False
    assert report["environment"]["sdf"]["dropped"] == {}


def test_stubbed_sdf_keeps_the_drop_accounting_beside_a_rejection(
    tmp_path, monkeypatch
):
    """A benign class observed in the same transcript is still counted and
    still travels on the refusal as ``details.sdf.dropped``."""
    request_path = _sdf_request(tmp_path)
    _stub_runner(
        monkeypatch,
        _FakeRunner(
            _RESULTS_XML_WITH_SKIP, extra_test_log=_TIMINGCHECK_LINE + _VPI_RECORD
        ),
    )

    with pytest.raises(
        FunctionalVerificationError, match="did not fully apply"
    ) as excinfo:
        run_functional_verification(request_path)

    assert "1 diagnostic(s)" in str(excinfo.value)
    dropped = excinfo.value.details["sdf"]["dropped"]
    assert set(dropped) == {"timingcheck"}
    assert dropped["timingcheck"]["count"] == 1


def test_rejection_keeps_the_arc_attribution_of_the_companion_sdf_error(
    tmp_path, monkeypatch
):
    """When Icarus prints both lines for one entry, the conventional one is
    still attributed through its ``<file>:<line>:`` locator (issue #5769) and
    still quoted in the message -- ahead of the rejections, as in a merged
    transcript they precede it -- and each rejection is one more diagnostic
    beside it. The VPI line names bare port names only, so on its own it
    attributes nothing."""
    _write(tmp_path / "fan.v", _FAN_DUT_V)
    _write(tmp_path / "test_fan.py", _TESTBENCH)
    _write(tmp_path / "route.sdf", _FAN_SDF)
    request = {
        "engine": "icarus",
        "sources": ["fan.v"],
        "hdl_toplevel": "fan",
        "testbench": {"module": "test_fan", "testcase": None},
        "options": {
            "coverage": False,
            "timescale": ["1ns", "1ps"],
            "sdf": {"file": "route.sdf"},
        },
    }
    request_path = _write(tmp_path / "request.json", json.dumps(request))
    deferred = (
        tmp_path / ".klt" / "functional-verification" / "klt_sdf_deferred_bus_ports.sdf"
    )
    _stub_runner(
        monkeypatch,
        _FakeRunner(
            _RESULTS_XML_WITH_SKIP,
            extra_test_log=(
                _VPI_RECORD.replace("port1 = Y,", "port1 = a,").replace(
                    "port2 = B1,", "port2 = in,"
                )
                * 6
                + _intermodpath_line(deferred, _FAN_DEFERRED_LINE)
            ),
        ),
    )

    with pytest.raises(
        FunctionalVerificationError, match="did not fully apply"
    ) as excinfo:
        run_functional_verification(request_path)

    message = str(excinfo.value)
    assert "7 diagnostic(s)" in message
    assert _intermodpath_line(deferred, _FAN_DEFERRED_LINE).rstrip("\n") in message
    assert "(+2 more)" in message
    assert "a[0] → u1.in" in message
    assert "insert a buffer" in message
    assert "u_d.in" not in message


def test_any_test_transcript_fails_the_gate(tmp_path):
    """Each seed annotates in its own process, so each transcript is scanned:
    a rejection in the second seed's transcript alone fails the gate."""
    build_log = _write(tmp_path / "build_icarus.log", "")
    clean_log = _write(tmp_path / "test_icarus_0.log", "fake test log\n")
    rejected_log = _write(tmp_path / "test_icarus_1.log", _VPI_RECORD)

    with pytest.raises(
        FunctionalVerificationError, match="did not fully apply: 1 diagnostic"
    ) as excinfo:
        verify_sdf_diagnostics(
            {"file": "route.sdf", "corner": "typ", "entries": "all"},
            "icarus",
            build_log,
            [clean_log, rejected_log],
            {},
            {},
        )

    assert _record(_PORT1, _PORT2) in str(excinfo.value)


# --------------------------------------------------------------------------- #
# Measured against the real simulator
# --------------------------------------------------------------------------- #

_TB_V = """\
`timescale 1ns/1ns
module tb;
  reg in = 0;
  wire o1, o2, o3, o4, o5, o6, o7, o8;
  initial begin
    $sdf_annotate("{sdf}", dut);
  end
  dut dut(.in(in), .out1(o1), .out2(o2), .out3(o3), .out4(o4),
          .out5(o5), .out6(o6), .out7(o7), .out8(o8));
  initial begin
    #10 in = 1;
    #5 $display("DONE");
    $finish;
  end
endmodule
"""


@SKIP_NO_ICARUS
def test_real_icarus_rejection_reaches_the_transcript_without_the_sdf_error(
    tmp_path,
):
    """Pinned live on Icarus 13.0 (2026-12-21): the four zero-delay entries on
    the bit-selected internal net of the #6075 fixture each write the
    rejection to **stderr** and the ``SDF ERROR:`` to **stdout**, while the
    scalar-net entries annotate silently and `vvp` exits 0. The two streams
    are captured and buffered independently, so a transcript can carry one
    line without the other -- and the scan reads either alone. The text
    matched here is Icarus's own, not a fixture's restatement of it."""
    _write(tmp_path / "dut.v", _DUT_V)
    sdf_path = _write(tmp_path / "route.sdf", _sdf_text())
    _write(tmp_path / "tb.v", _TB_V.format(sdf=sdf_path))
    vvp_out = tmp_path / "sim.vvp"
    build = subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-gspecify",
            "-ginterconnect",
            "-o",
            str(vvp_out),
            str(tmp_path / "dut.v"),
            str(tmp_path / "tb.v"),
        ],
        capture_output=True,
        text=True,
    )
    if build.returncode != 0:
        pytest.skip(f"iverilog lacks -ginterconnect: {build.stderr.strip()[:120]}")
    proc = subprocess.run(["vvp", str(vvp_out)], capture_output=True, text=True)

    port_a = _PORT2.replace("port2 = B1", "port2 = A")
    assert proc.returncode == 0
    assert "DONE" in proc.stdout
    assert (_VPI_HEAD + "\n\t" + _PORT1 + "\n\t" + port_a + "\n") * 4 in proc.stderr
    assert proc.stderr.count(_VPI_HEAD) == 4
    assert "SDF ERROR" not in proc.stderr
    assert _VPI_HEAD not in proc.stdout
    assert proc.stdout.count("Could not find intermodpath!\n") == 4

    stderr_log = _write(tmp_path / "stderr.log", proc.stderr)
    stdout_log = _write(tmp_path / "stdout.log", proc.stdout)
    assert fv._scan_sdf_diagnostics(stderr_log) == ([_record(_PORT1, port_a)] * 4, {})
    stdout_actionable, stdout_dropped = fv._scan_sdf_diagnostics(stdout_log)
    assert len(stdout_actionable) == 4
    assert stdout_dropped == {}
    merged = _write(tmp_path / "merged.log", proc.stderr + proc.stdout)
    merged_actionable, _ = fv._scan_sdf_diagnostics(merged)
    assert merged_actionable == [_record(_PORT1, port_a)] * 4 + stdout_actionable
