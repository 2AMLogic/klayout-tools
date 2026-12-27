"""The `warnings` summary of a `klt synthesize` response (issue #1588),
as it accounts for a tri-state drive that may have lost its output enable
(issue #11416): each diagnostic line is classified once, prefixed or bare,
with one actionable representative, and the drives the log never mentions are
added from the elaborated design the side evidence invocation dumps. The
end-to-end disclosure tests live in `test_synthesize_tri_state_warning.py`."""

import pytest

from klayout_tools.synthesize_warnings import (
    TRI_STATE_DRIVE_ADVICE,
    _summarize_warnings,
    read_z_input_mux_count,
    tri_state_drive_evidence,
    z_input_mux_count,
)
from test_synthesize import _write

_TRI_STATE_LINE = (
    "Warning: Yosys has only limited support for tri-state logic at the moment."
)

#: The Verilog-frontend stage of a real `klt synthesize` run (Yosys
#: 0.67+post, sky130_fd_sc_hd; captured live, issue #11416) for
#: `assign bus = oe ? data : 8'bz;`. The tri-state line is **source-prefixed**
#: (`<path>:2: Warning: ...`), which is exactly why the `Warning: ` scan
#: never counted it. Yosys's own closing tally (`Warnings: 1 unique
#: messages, 1 total`) is real and included to prove it matches nothing.
_REAL_TRI_STATE_LOG = (
    "\n1. Executing Liberty frontend: sky130_fd_sc_hd__tt_025C_1v80.lib\n"
    "Imported 428 cell types from liberty file.\n"
    "\n2. Executing Verilog-2005 frontend: /repo/tri.v\n"
    "Parsing Verilog input from `/repo/tri.v' to AST representation.\n"
    f"/repo/tri.v:2: {_TRI_STATE_LINE}\n"
    "Generating RTLIL representation for module `\\tri_top'.\n"
    "Successfully finished Verilog frontend.\n"
    "Warnings: 1 unique messages, 1 total\n"
)

#: Every `Warning`-bearing line the `8'b0` control's real run log carries
#: (captured live): ABC's own benign note, and Yosys's tally. Neither is
#: about tri-state logic, and neither may raise the diagnostic.
_REAL_CONTROL_LOG = (
    'ABC: Warning: The network is combinational (run "fraig" or '
    '"fraig_sweep").\n'
    "Warnings: 1 unique messages, 1 total\n"
)

#: `dump t:$mux t:$pmux` of the elaborated design right after `proc`, as the
#: side evidence invocation writes it (captured live, Yosys 0.67+post). The
#: ternary and the `case` default put `z` on `A`; `bufif0` puts it on `B`;
#: `bufif1` (A) prints no warning at all; the last two cells are ordinary
#: muxes with no `z` and must not count.
_TERNARY_CELL = (
    '  attribute \\src "/repo/tri.v:2.14-2.36"\n'
    "  cell $mux $ternary$/repo/tri.v:2$1\n"
    "    parameter \\WIDTH 8\n"
    "    connect \\A 8'zzzzzzzz\n"
    "    connect \\B \\data\n"
    "    connect \\S \\oe\n"
    "    connect \\Y $ternary$/repo/tri.v:2$1_Y\n"
    "  end\n"
)
_PMUX_CELL = (
    '  attribute \\src "/repo/case.v:3.14-3.14|/repo/case.v:3.5-6.12"\n'
    "  attribute \\full_case 1\n"
    "  cell $pmux $procmux$3\n"
    "    parameter \\WIDTH 8\n"
    "    parameter \\S_WIDTH 2\n"
    "    connect \\A 8'zzzzzzzz\n"
    "    connect \\B { \\a \\b }\n"
    "    connect \\S { $procmux$5_CMP $procmux$4_CMP }\n"
    "    connect \\Y $procmux$3_Y\n"
    "  end\n"
)
_BUFIF0_CELL = (
    '  attribute \\src "/repo/bufif0.v:2.9-2.25"\n'
    "  cell $mux $ternary$/repo/bufif0.v:2$1\n"
    "    parameter \\WIDTH 1\n"
    "    connect \\A \\data\n"
    "    connect \\B 1'z\n"
    "    connect \\S \\oe\n"
    "    connect \\Y $ternary$/repo/bufif0.v:2$1_Y\n"
    "  end\n"
)
_BUFIF1_CELL = (
    '  attribute \\src "/repo/bufif1.v:2.9-2.25"\n'
    "  cell $mux $ternary$/repo/bufif1.v:2$1\n"
    "    parameter \\WIDTH 1\n"
    "    connect \\A 1'z\n"
    "    connect \\B \\data\n"
    "    connect \\S \\oe\n"
    "    connect \\Y $ternary$/repo/bufif1.v:2$1_Y\n"
    "  end\n"
)
_CLEAN_MUX_CELL = (
    "  cell $mux $auto$normal.v:4$7\n"
    "    parameter \\WIDTH 4\n"
    "    connect \\A 4'0000\n"
    "    connect \\B \\sel_data\n"
    "    connect \\S \\sel\n"
    "    connect \\Y $auto$normal.v:4$7_Y\n"
    "  end\n"
)
_CLEAN_PMUX_CELL = (
    "  cell $pmux $auto$wide.v:9$12\n"
    "    parameter \\WIDTH 2\n"
    "    parameter \\S_WIDTH 3\n"
    "    connect \\A 2'0x\n"
    "    connect \\B { \\p \\q \\r }\n"
    "    connect \\S { \\s0 \\s1 \\s2 }\n"
    "    connect \\Y $auto$wide.v:9$12_Y\n"
    "  end\n"
)
_REAL_MUX_DUMP = "\n" + "".join(
    (
        _TERNARY_CELL,
        _PMUX_CELL,
        _BUFIF0_CELL,
        _BUFIF1_CELL,
        _CLEAN_MUX_CELL,
        _CLEAN_PMUX_CELL,
    )
)


def _tri_state_representative(report: dict) -> dict:
    return next(
        rep
        for rep in report["warnings"]["representatives"]
        if rep["category"] == "tri_state_drive"
    )


# --------------------------------------------------------------------------- #
# The summary's own accounting (issue #11416 review point 2)
# --------------------------------------------------------------------------- #


def test_summary_counts_each_prefixed_engine_line_once():
    """Two independently enabled ternary assignments print two
    source-prefixed lines on distinct source lines: two `tri_state_drive`
    findings, nothing in `other`, one actionable representative."""
    log_text = _REAL_TRI_STATE_LOG + f"/repo/tri.v:3: {_TRI_STATE_LINE}\n"

    summary = _summarize_warnings(log_text)

    assert summary["total"] == 2
    assert summary["by_category"] == {"tri_state_drive": 2}
    assert summary["representatives"] == [
        {"category": "tri_state_drive", "count": 2, "text": TRI_STATE_DRIVE_ADVICE}
    ]


def test_summary_counts_a_bare_tri_state_line_once():
    """The bare `Warning: ` form (a build that prints it without a location)
    used to be counted twice -- as `other` by the engine scan and again by
    the dedicated entry. It is one `tri_state_drive` finding."""
    summary = _summarize_warnings(f"{_TRI_STATE_LINE}\n")

    assert summary["total"] == 1
    assert summary["by_category"] == {"tri_state_drive": 1}
    assert "other" not in summary["by_category"]


def test_summary_repeated_capability_adds_only_the_unlogged_drives():
    """`repeated` is how the dumped drives beyond the engine lines enter the
    summary: one line plus one silent primitive is two findings with a
    single representative; `total` still counts every category."""
    capability, repeated = tri_state_drive_evidence(_REAL_TRI_STATE_LOG, 2)

    summary = _summarize_warnings(
        _REAL_TRI_STATE_LOG,
        capability_warnings={"timing_unavailable": "no stime", **capability},
        repeated=repeated,
    )

    assert capability == {"tri_state_drive": TRI_STATE_DRIVE_ADVICE}
    assert repeated == {"tri_state_drive": 1}
    assert summary["total"] == 3
    assert summary["by_category"] == {"timing_unavailable": 1, "tri_state_drive": 2}
    assert _tri_state_representative({"warnings": summary})["count"] == 2


def test_summary_without_tri_state_evidence_is_unchanged():
    """Every other category keeps its raw first message as representative and
    its existing counts -- the engine scan was only widened for the one
    source-prefixed diagnostic."""
    summary = _summarize_warnings(
        "Warning: Latch inferred for signal `\\q' from process `\\p'.\n"
        "/repo/tri.v:9: Warning: Wire \\w is used but has no driver.\n"
        "Warnings: 2 unique messages, 2 total\n",
        repeated={"tri_state_drive": 3},
    )

    assert summary["total"] == 1
    assert summary["by_category"] == {"latch_inferred": 1}
    assert summary["representatives"][0]["text"].startswith("Latch inferred")


@pytest.mark.parametrize(
    "log_text",
    [
        "",
        "Warnings: 1 unique messages, 1 total\n",
        _REAL_CONTROL_LOG,
        "Warning: Latch inferred for signal `\\q' from process `\\p'.\n",
        "Warning: Wire tri.v:2 is used but has no driver.\n",
    ],
)
def test_evidence_is_empty_without_a_tri_state_drive(log_text):
    assert tri_state_drive_evidence(log_text, None) == ({}, {})
    assert tri_state_drive_evidence(log_text, 0) == ({}, {})


@pytest.mark.parametrize(
    "line",
    [
        # The real, source-prefixed shape Yosys's Verilog frontend emits.
        f"/repo/tri.v:2: {_TRI_STATE_LINE}",
        # The same text bare, should a build emit it without a location.
        _TRI_STATE_LINE,
        # A `file:line.col-line.col:` location prefix is the same warning.
        f"/repo/tri.v:2.14-2.36: {_TRI_STATE_LINE}",
    ],
)
def test_evidence_counts_logged_drives_whatever_prefixes_them(line):
    assert tri_state_drive_evidence(line + "\n", None) == ({}, {})
    assert tri_state_drive_evidence(line + "\n", 1) == ({}, {})
    assert tri_state_drive_evidence(line + "\n", 2) == (
        {"tri_state_drive": TRI_STATE_DRIVE_ADVICE},
        {"tri_state_drive": 1},
    )


def test_advice_explains_implication_and_workaround():
    text = TRI_STATE_DRIVE_ADVICE

    assert "limited support for tri-state logic" in text
    assert "high-impedance behaviour or output enable" in text
    assert "may discard" in text
    assert "assign bus = oe ? data : 8'bz;" in text
    assert "assign bus = data;" in text
    assert "no `oe` control" in text
    assert "no `z` literal" in text
    assert "`bufif`/`notif` primitive" in text
    assert "does not restore it" in text
    assert "Synthesize the logic below the tri-state wrapper" in text
    assert "outside this synthesis run" in text


# --------------------------------------------------------------------------- #
# The dumped elaborated design
# --------------------------------------------------------------------------- #


def test_z_input_mux_count_reads_every_form_and_skips_clean_muxes():
    assert z_input_mux_count(_REAL_MUX_DUMP) == 4


@pytest.mark.parametrize(
    "cell",
    [
        "    connect \\A 8'0000zzzz\n",
        "    connect \\B { \\p 4'xxzz }\n",
    ],
)
def test_z_input_mux_count_sees_partial_and_packed_constants(cell):
    dump = "  cell $mux $m\n" + cell + "  end\n"

    assert z_input_mux_count(dump) == 1


@pytest.mark.parametrize(
    "cell",
    [
        "    connect \\A 4'0x0x\n",
        "    connect \\B \\data\n",
    ],
)
def test_z_input_mux_count_ignores_x_and_wire_inputs(cell):
    dump = "  cell $pmux $m\n" + cell + "  end\n"

    assert z_input_mux_count(dump) == 0


def test_z_input_mux_count_ignores_z_outside_mux_data_inputs():
    dump = (
        "  cell $not $n\n"
        "    connect \\A 1'z\n"
        "  end\n"
        "  cell $mux $m\n"
        "    connect \\Y 1'z\n"
        "  end\n"
        "  cell $mux $clean\n"
        "    connect \\A \\a\n"
        "  end\n"
    )

    assert z_input_mux_count(dump) == 0


def test_read_z_input_mux_count_degrades_to_none(tmp_path):
    assert read_z_input_mux_count(None) is None
    assert read_z_input_mux_count(str(tmp_path / "absent.txt")) is None
    dump_path = _write(tmp_path / "muxes.txt", _REAL_MUX_DUMP)

    assert read_z_input_mux_count(dump_path) == 4
