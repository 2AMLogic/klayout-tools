"""Issue #10257: the ``timingcheck`` dropped class is the SDF's own count.

``vvp``'s ``TIMINGCHECK`` warnings and cocotb's log share one captured stdout, so a
flush of the log can split a warning line; the transcript scan drops it from both
buckets, which used to cost the reported class one section -- which one following
the length of the run directory. The count is now read from the SDF text
``$sdf_annotate`` reads. The splice is fixed deterministically here through the
``FakeCocotbRunner`` transcripts, and the real toolchain is checked beside them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.tool_probes import HAVE_ICARUS, SKIP_NO_COCOTB
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_sdf_pipeline import (
    SDF_BENIGN_DIAGNOSTIC_REASONS,
    verify_sdf_diagnostics,
)
from klayout_tools.functional_verification_sdf_timingcheck import (
    _count_sdf_timingchecks,
)
from test_functional_verification import (
    _RESULTS_XML_WITH_SKIP,
    _SPLICED_TIMINGCHECK_TRANSCRIPT,
    _FakeRunner,
    _stub_runner,
    _write,
    _write_request,
)

# --------------------------------------------------------------------------- #
# `_count_sdf_timingchecks`: one per section, as Icarus warns.
# --------------------------------------------------------------------------- #

#: One root CELL with an `IOPATH` and whatever `TIMINGCHECK` groups the test
#: supplies in place of `%s`.
_TIMINGCHECK_SDF = """\
(DELAYFILE (SDFVERSION "3.0") (DESIGN "top") (DIVIDER .) (TIMESCALE 1ns)
  (CELL (CELLTYPE "top") (INSTANCE)
    (DELAY (ABSOLUTE (IOPATH a y (1:1:1) (1:1:1))))
%s
  )
)
"""


def _timingcheck_sdf(directory: Path, name: str, body: str) -> str:
    path = directory / name
    path.write_text(_TIMINGCHECK_SDF % body, encoding="utf-8")
    return str(path)


_SINGLE_CHECK = "(TIMINGCHECK (SETUP a (posedge b) (1:1:1)))"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", 0),
        (_SINGLE_CHECK, 1),
        # One section however many checks it holds: Icarus warns per section.
        (
            "(TIMINGCHECK (SETUP a (posedge b) (1:1:1)) (HOLD a (posedge b) (1:1:1)) "
            "(WIDTH b (1:1:1)))",
            1,
        ),
        ("\n".join([_SINGLE_CHECK] * 3), 3),
        # Icarus matches the keyword without regard to case or whitespace.
        ("(timingcheck (setup a (posedge b) (1:1:1)))", 1),
        ("(\n  TIMINGCHECK (SETUP a (posedge b) (1:1:1))\n)", 1),
        ("// (TIMINGCHECK commented out)\n/* (TIMINGCHECK in a comment) */", 0),
    ],
)
def test_count_sdf_timingchecks_counts_sections(tmp_path: Path, body, expected) -> None:
    sdf_path = _timingcheck_sdf(tmp_path, "route.sdf", body)

    assert _count_sdf_timingchecks([sdf_path]) == expected


def test_count_sdf_timingchecks_ignores_the_keyword_inside_a_quoted_name(
    tmp_path: Path,
) -> None:
    path = tmp_path / "route.sdf"
    path.write_text(
        '(DELAYFILE (CELL (CELLTYPE "(TIMINGCHECK not a section)") (INSTANCE)\n'
        f"    {_SINGLE_CHECK}\n  ))\n",
        encoding="utf-8",
    )

    assert _count_sdf_timingchecks([str(path)]) == 1


def test_count_sdf_timingchecks_sums_every_annotated_file(tmp_path: Path) -> None:
    """A bus-port split hands `$sdf_annotate` a safe file and a deferred one."""
    paths = [
        _timingcheck_sdf(tmp_path, "klt_sdf_safe.sdf", _SINGLE_CHECK),
        _timingcheck_sdf(
            tmp_path,
            "klt_sdf_deferred_bus_ports.sdf",
            "(TIMINGCHECK (HOLD a (posedge b) (1:1:1)))",
        ),
    ]

    assert _count_sdf_timingchecks(paths) == 2


def test_count_sdf_timingchecks_is_none_when_a_file_cannot_be_read(
    tmp_path: Path,
) -> None:
    """No partial total: a count missing one file's sections would be the
    undercount this function exists to remove."""
    readable = _timingcheck_sdf(tmp_path, "klt_sdf_safe.sdf", _SINGLE_CHECK)
    missing = str(tmp_path / "missing.sdf")

    assert _count_sdf_timingchecks([missing]) is None
    assert _count_sdf_timingchecks([readable, missing]) is None


# --------------------------------------------------------------------------- #
# The gate: `verify_sdf_diagnostics` reports the SDF's count, floored by the
# scan's, once per build.
# --------------------------------------------------------------------------- #

_INTACT_WARNING = "SDF WARNING: route.sdf:7: TIMINGCHECK not supported.\n"
_ACTIONABLE_ERROR_LINE = (
    "SDF ERROR: route.sdf:2976: Unable to match ModPath D -> Q in gcd._647_\n"
)


def _gate(
    tmp_path: Path, body: str, transcripts: list[str], *, request_sections: int = 0
) -> dict[str, int]:
    """``verify_sdf_diagnostics`` over an SDF staged as the pipeline stashes
    it (``annotate_paths``, issue #5769) and one transcript per seed. The
    request's own SDF (``file``) carries ``request_sections`` other sections,
    which must not be what the gate counts."""
    annotated = _timingcheck_sdf(tmp_path, "klt_sdf_safe.sdf", body)
    request_sdf = _timingcheck_sdf(
        tmp_path, "request.sdf", "\n".join([_SINGLE_CHECK] * request_sections)
    )
    build_log = tmp_path / "build_icarus.log"
    build_log.write_text("", encoding="utf-8")
    seeds = []
    for index, transcript in enumerate(transcripts):
        log = tmp_path / f"test_icarus_init_seed{index}.log"
        log.write_text(transcript, encoding="utf-8")
        seeds.append(str(log))
    sdf = {
        "file": request_sdf,
        "corner": "typ",
        "entries": "all",
        "annotate_paths": [annotated],
    }
    return verify_sdf_diagnostics(sdf, "icarus", str(build_log), seeds, {}, {})


_TWO_SECTIONS = "\n".join([_SINGLE_CHECK] * 2)


def test_gate_reports_the_sdf_count_over_a_spliced_transcript(tmp_path: Path) -> None:
    """The transcript shows one of two sections, the second spliced away by an
    interleaved cocotb log line; the SDF says two, and two is reported. Before
    issue #10257 the gate reported the transcript's 1."""
    merged = _gate(tmp_path, _TWO_SECTIONS, [_SPLICED_TIMINGCHECK_TRANSCRIPT])

    assert merged == {"timingcheck": 2}


@pytest.mark.parametrize(
    "transcript",
    [
        "",
        "SDF WARNING: /abs/route.sd   700.00ns INFO     cocotb.regression   x\n",
        "SDF WARNING: /abs/route.sdf:7: TIM   700.00ns INFO cocotb.x y\n",
    ],
    ids=["no-warning", "cut-in-path", "cut-in-message"],
)
def test_gate_count_does_not_depend_on_the_transcript(
    tmp_path: Path, transcript: str
) -> None:
    """No transcript line has to survive for the count to be right: not a
    warning's, when the capture shows none at all, and not a spliced one's
    (#1136's shape cuts inside the path, #2996's inside the message)."""
    merged = _gate(tmp_path, "\n".join([_SINGLE_CHECK] * 7), [transcript])

    assert merged == {"timingcheck": 7}


def test_gate_count_is_never_below_what_the_scan_counted(tmp_path: Path) -> None:
    merged = _gate(tmp_path, _SINGLE_CHECK, [_INTACT_WARNING * 3])

    assert merged == {"timingcheck": 3}


def test_gate_keeps_the_scan_count_for_an_sdf_without_a_section(
    tmp_path: Path,
) -> None:
    """An SDF whose text carries no section leaves the class to the scan,
    exactly as before issue #10257."""
    merged = _gate(tmp_path, "", [_SPLICED_TIMINGCHECK_TRANSCRIPT])

    assert merged == {"timingcheck": 1}


def test_gate_counts_the_annotated_files_not_the_request_sdf(tmp_path: Path) -> None:
    """Nine sections in the request's SDF, two in the file `$sdf_annotate`
    read: the simulator dropped two."""
    merged = _gate(tmp_path, _TWO_SECTIONS, [""], request_sections=9)

    assert merged == {"timingcheck": 2}


def test_gate_keeps_the_scan_count_when_the_annotated_file_is_gone(
    tmp_path: Path,
) -> None:
    """A direct caller of the gate passes no ``annotate_paths``; a deleted
    annotation file reads as none. Neither invents a count."""
    build_log = tmp_path / "build_icarus.log"
    build_log.write_text("", encoding="utf-8")
    test_log = tmp_path / "test_icarus.log"
    test_log.write_text(_SPLICED_TIMINGCHECK_TRANSCRIPT, encoding="utf-8")

    for sdf in (
        {"file": "route.sdf"},
        {"file": "route.sdf", "annotate_paths": [str(tmp_path / "gone.sdf")]},
    ):
        merged = verify_sdf_diagnostics(
            sdf, "icarus", str(build_log), [str(test_log)], {}, {}
        )

        assert merged == {"timingcheck": 1}


def test_gate_counts_once_across_spliced_seed_logs(tmp_path: Path) -> None:
    """Each seed annotates the same build, so its transcript repeats the same
    spliced warning: the SDF's count is reported once, not per seed."""
    merged = _gate(
        tmp_path,
        "\n".join([_SINGLE_CHECK] * 300),
        [_SPLICED_TIMINGCHECK_TRANSCRIPT] * 3,
    )

    assert merged == {"timingcheck": 300}


def test_gate_refuses_on_a_later_seed_and_accounts_every_section(
    tmp_path: Path,
) -> None:
    """Every seed is still scanned for an actionable diagnostic, and the
    refusal carries the SDF's count (issue #5854's ``error.sdf.dropped``)."""
    with pytest.raises(
        FunctionalVerificationError, match="Unable to match ModPath"
    ) as exc:
        _gate(
            tmp_path,
            "\n".join([_SINGLE_CHECK] * 300),
            [
                _SPLICED_TIMINGCHECK_TRANSCRIPT,
                _SPLICED_TIMINGCHECK_TRANSCRIPT + _ACTIONABLE_ERROR_LINE,
            ],
        )

    assert exc.value.details == {
        "sdf": {
            "dropped": {
                "timingcheck": {
                    "count": 300,
                    "reason": SDF_BENIGN_DIAGNOSTIC_REASONS["timingcheck"],
                }
            }
        }
    }


# --------------------------------------------------------------------------- #
# End to end, stubbed runner: the splice is fixed by the fake transcript.
# --------------------------------------------------------------------------- #

_TIMINGCHECK_DUT_V = """\
module dut (input wire a, input wire b, output wire y);
  assign y = a & b;
  specify
    (a => y) = (0.0, 0.0);
  endspecify
endmodule
"""

_TIMINGCHECK_TESTBENCH_PY = '''\
import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def test_quiescent(dut):
    """Logs at start-up, as a real regression does while $sdf_annotate
    prints its warnings into the same captured stdout."""
    dut._log.info("start-up line from the testbench")
    await Timer(1, unit="ns")
'''


def _timingcheck_sdf_text(sections: int, *, iopath_source: str = "a") -> str:
    """`sections` single-check `TIMINGCHECK` groups under one root CELL --
    the shape of issue #10257's reproduction, where a real `write_sdf`
    output has one per arc. `iopath_source="nope"` names an arc the cell's
    `specify` block does not declare (Icarus: `Unable to match ModPath`)."""
    return (
        "(DELAYFILE\n"
        '  (SDFVERSION "3.0")\n'
        '  (DESIGN "dut")\n'
        "  (DIVIDER .)\n"
        "  (TIMESCALE 1ns)\n"
        "  (CELL\n"
        '    (CELLTYPE "dut")\n'
        "    (INSTANCE)\n"
        "    (DELAY (ABSOLUTE\n"
        f"      (IOPATH {iopath_source} y (1:1:1) (1:1:1))\n"
        "    ))\n" + f"    {_SINGLE_CHECK}\n" * sections + "  )\n)\n"
    )


def _stage_timingcheck_design(directory: Path, sections: int, **sdf_fields) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    _write(directory / "dut.v", _TIMINGCHECK_DUT_V)
    _write(directory / "test_dut.py", _TIMINGCHECK_TESTBENCH_PY)
    _write(directory / "route.sdf", _timingcheck_sdf_text(sections, **sdf_fields))


def _timingcheck_request(directory: Path, name: str = "request.json") -> str:
    return _write_request(
        directory / name,
        {
            "sources": ["dut.v"],
            "hdl_toplevel": "dut",
            "testbench": {"module": "test_dut"},
            "options": {"sdf": {"file": "route.sdf", "corner": "typ"}},
        },
    )


def test_stubbed_sdf_reports_every_timingcheck_section_despite_a_splice(
    tmp_path, monkeypatch
):
    """Issue #10257's undercount, deterministically: the SDF has two
    `TIMINGCHECK` sections and the transcript shows one intact warning and
    one an interleaved cocotb log line cut after the locator. Counted from
    the transcript, the run reported 1; both sections are gone from the
    simulation, so the report must say 2."""
    _stage_timingcheck_design(tmp_path, 2)
    request_path = _timingcheck_request(tmp_path)
    runner = _FakeRunner(
        _RESULTS_XML_WITH_SKIP, extra_test_log=_SPLICED_TIMINGCHECK_TRANSCRIPT
    )
    _stub_runner(monkeypatch, runner)

    report = run_functional_verification(request_path)

    assert report["status"] == "pass"
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True
    assert sdf["partial"] is True
    assert sdf["dropped"].keys() == {"timingcheck"}
    assert sdf["dropped"]["timingcheck"]["count"] == 2


@pytest.mark.parametrize(
    "transcript",
    [
        "",
        "SDF WARNING: /abs/route.sd   700.00ns INFO     cocotb.regression   x\n",
        "SDF WARNING: /abs/route.sdf:7: TIM   700.00ns INFO cocotb.x y\n",
    ],
    ids=["no-warning", "cut-in-path", "cut-in-message"],
)
def test_stubbed_sdf_timingcheck_count_is_the_sdfs_whatever_the_transcript(
    tmp_path, monkeypatch, transcript
):
    """Counted from the transcript, each of these reported 0 and
    `partial: false` for an SDF whose seven timing checks were all dropped."""
    _stage_timingcheck_design(tmp_path, 7)
    request_path = _timingcheck_request(tmp_path)
    runner = _FakeRunner(_RESULTS_XML_WITH_SKIP, extra_test_log=transcript)
    _stub_runner(monkeypatch, runner)

    report = run_functional_verification(request_path)

    assert report["status"] == "pass"
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True
    assert sdf["partial"] is True
    assert sdf["dropped"]["timingcheck"]["count"] == 7


def test_stubbed_sdf_timingcheck_count_is_not_the_sum_of_transcript_lines(
    tmp_path, monkeypatch
):
    """The precedence, stated plainly: four sections in the SDF, three intact
    warning lines across the two transcripts. Before issue #10257 the class
    was that sum."""
    _stage_timingcheck_design(tmp_path, 4)
    request_path = _timingcheck_request(tmp_path)
    runner = _FakeRunner(
        _RESULTS_XML_WITH_SKIP,
        extra_build_log="SDF WARNING: route.sdf:3: TIMINGCHECK not supported.\n",
        extra_test_log=_INTACT_WARNING * 2,
    )
    _stub_runner(monkeypatch, runner)

    report = run_functional_verification(request_path)

    assert report["environment"]["sdf"]["dropped"]["timingcheck"]["count"] == 4


def test_stubbed_sdf_wellformed_error_beside_a_splice_fails_with_the_sdf_count(
    tmp_path, monkeypatch
):
    """The gate itself is unchanged: an intact `SDF ERROR` beside spliced
    benign lines still refuses the run, and the refusal's accounting reports
    every section the SDF carried."""
    _stage_timingcheck_design(tmp_path, 300)
    request_path = _timingcheck_request(tmp_path)
    runner = _FakeRunner(
        _RESULTS_XML_WITH_SKIP,
        extra_test_log=_SPLICED_TIMINGCHECK_TRANSCRIPT + _ACTIONABLE_ERROR_LINE,
    )
    _stub_runner(monkeypatch, runner)

    with pytest.raises(
        FunctionalVerificationError,
        match="did not fully apply: 1 diagnostic.*Unable to match ModPath",
    ) as excinfo:
        run_functional_verification(request_path)

    dropped = excinfo.value.details["sdf"]["dropped"]
    assert dropped["timingcheck"]["count"] == 300


# --------------------------------------------------------------------------- #
# End to end on the real toolchain.
# --------------------------------------------------------------------------- #


@SKIP_NO_COCOTB
@pytest.mark.skipif(not HAVE_ICARUS, reason="iverilog/vvp not installed")
@pytest.mark.parametrize("component_length", [1, 81])
def test_integration_real_icarus_sdf_timingcheck_count_is_exact_at_any_path_length(
    tmp_path, component_length
):
    """Issue #10257, end to end on the real toolchain. `vvp`'s `TIMINGCHECK`
    warnings and cocotb's log share one captured stdout; with this many
    warnings a flush of the log cuts one of them -- which one follows the
    length of the absolute path every warning echoes -- and the scan drops
    the cut line. Counted from the transcript, a run of these 300 sections
    reported 299 from one directory and 300 from another. The count is the
    SDF's now: 300 wherever the project and run directories sit, on a
    passing run that is still `annotated` and `partial`."""
    design = tmp_path / ("r" * component_length)
    _stage_timingcheck_design(design, 300)
    request_path = _timingcheck_request(design)

    report = run_functional_verification(request_path)

    assert report["status"] == "pass"
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True
    assert sdf["partial"] is True
    assert sdf["dropped"].keys() == {"timingcheck"}
    assert sdf["dropped"]["timingcheck"]["count"] == 300


@SKIP_NO_COCOTB
@pytest.mark.skipif(not HAVE_ICARUS, reason="iverilog/vvp not installed")
def test_integration_real_icarus_sdf_actionable_error_beside_timingchecks_fails(
    tmp_path,
):
    """The gate is not relaxed by the SDF-derived count: one well-formed
    `SDF ERROR` (`Unable to match ModPath`) among the 300 benign warnings
    still refuses the run, and the refusal's accounting reports every
    section the SDF carried."""
    _stage_timingcheck_design(tmp_path, 300, iopath_source="nope")
    request_path = _timingcheck_request(tmp_path)

    with pytest.raises(
        FunctionalVerificationError, match="did not fully apply: 1 diagnostic"
    ) as excinfo:
        run_functional_verification(request_path)

    assert "Unable to match ModPath" in str(excinfo.value)
    dropped = excinfo.value.details["sdf"]["dropped"]
    assert dropped["timingcheck"]["count"] == 300
