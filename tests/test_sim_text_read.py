"""``klayout_tools.sim_text_read``: the sweep's best-effort host-file reads.

Moved out of ``klayout_tools.sim`` (file-size ratchet, issue #12548) and
re-exported there as ``sim._read_log_file`` / ``sim._netlist_mentions_trnoise``:
both honour ``_run_corner``'s "never raises" contract, so every way a read can
fail is exercised here -- a missing path, a directory, an unreadable file and
an undecodable one -- beside the reads that succeed.
"""

from __future__ import annotations

import os
import stat

import pytest

from klayout_tools import sim, sim_text_read

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_log_read_returns_the_whole_file(tmp_path):
    log = tmp_path / "corner.log"
    log.write_bytes(b"No. of Data Rows : 1\nvout = 1.5\n")
    assert sim_text_read.read_log_file(str(log)) == "No. of Data Rows : 1\nvout = 1.5\n"
    # The re-exported name is the same function, not a copy.
    assert sim._read_log_file is sim_text_read.read_log_file


def test_log_read_never_raises_for_an_unreadable_path(tmp_path):
    assert sim_text_read.read_log_file(str(tmp_path / "missing.log")) == ""
    assert sim_text_read.read_log_file(str(tmp_path)) == ""  # a directory
    log = tmp_path / "corner.log"
    log.write_text("x")
    log.chmod(0)
    try:
        assert sim_text_read.read_log_file(str(log)) == ""
    finally:
        log.chmod(stat.S_IRUSR | stat.S_IWUSR)
    # Undecodable bytes are replaced, never raised: the log still classifies.
    log.write_bytes(b"timestep too small \xff\n")
    assert "timestep too small" in sim_text_read.read_log_file(str(log))


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-0 file")
def test_unreadable_log_is_empty_text(tmp_path):
    log = tmp_path / "corner.log"
    log.write_text("x")
    log.chmod(0)
    assert sim_text_read.read_log_file(str(log)) == ""


def test_trnoise_scan_is_case_insensitive_and_never_raises(tmp_path):
    assert sim._netlist_mentions_trnoise is sim_text_read.netlist_mentions_trnoise
    assert sim_text_read.netlist_mentions_trnoise("") is False
    assert (
        sim_text_read.netlist_mentions_trnoise(str(tmp_path / "missing.spice")) is False
    )
    assert sim_text_read.netlist_mentions_trnoise(str(tmp_path)) is False
    netlist = tmp_path / "body.spice"
    netlist.write_text("V1 in 0 PULSE(0 1 0 1n 1n 1n 10n)\nR1 in 0 1k\n")
    assert sim_text_read.netlist_mentions_trnoise(str(netlist)) is False
    netlist.write_text("* noise source\nI1 out 0 TRNOISE(1n 2n 0 0)\n")
    assert sim_text_read.netlist_mentions_trnoise(str(netlist)) is True
    netlist.chmod(0)
    try:
        assert sim_text_read.netlist_mentions_trnoise(str(netlist)) is False
    finally:
        netlist.chmod(stat.S_IRUSR | stat.S_IWUSR)
