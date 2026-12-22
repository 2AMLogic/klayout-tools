"""``StderrRecord``: the whole stderr in the log, only its end in memory
(issue #10150)."""

from __future__ import annotations

import io
import sys

import pytest

from klayout_tools import pex_measure_stderr
from klayout_tools.pex_measure_command import STDERR_LOG_NAME


def _record(tmp_path, monkeypatch, **kwargs) -> pex_measure_stderr.StderrRecord:
    """A record whose forwarded lines go to a string sink, its log open."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    record = pex_measure_stderr.StderrRecord(str(tmp_path / STDERR_LOG_NAME), **kwargs)
    record.open(pex_measure_stderr.StderrForwarder("schematic"))
    return record


def test_record_keeps_only_the_end_in_memory_and_the_whole_log(tmp_path, monkeypatch):
    """Far more stderr than the in-memory bound: what stays in memory is
    bounded by it, and the log holds every byte (issue #10150)."""
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    limit = 4096
    lines = [f"line {i:04d} " + "z" * 200 for i in range(1000)]
    payload = "".join(line + "\n" for line in lines).encode()
    record = pex_measure_stderr.StderrRecord(
        str(tmp_path / STDERR_LOG_NAME), limit=limit
    )
    pex_measure_stderr.tee_stderr(
        io.BufferedReader(io.BytesIO(payload)),
        pex_measure_stderr.StderrForwarder("schematic"),
        record,
    )

    assert len(payload) > 50 * limit
    assert 0 < len(record.retained) <= limit
    assert payload.endswith(record.retained)
    assert (tmp_path / STDERR_LOG_NAME).read_bytes() == payload
    assert record.last_lines(10) == lines[-10:]


#: Twelve lines that together overflow a small bound, so the last ten cannot
#: all have come from memory.
_TWELVE_LINES = [f"line {i:02d} " + "y" * 500 for i in range(12)]


def test_record_reads_a_tail_too_long_for_its_bound_back_from_the_log(
    tmp_path, monkeypatch
):
    record = _record(tmp_path, monkeypatch, limit=1024)
    for line in _TWELVE_LINES:
        record.write((line + "\n").encode())
    record.close()

    assert len(b"".join((line + "\n").encode() for line in _TWELVE_LINES)) > 4 * 1024
    assert len(record.retained) <= 1024
    assert record.last_lines(10) == _TWELVE_LINES[-10:]


def test_record_falls_back_to_what_it_retained_once_the_log_fails(
    tmp_path, monkeypatch
):
    """With no complete log to read, the tail is what was retained, without
    the line the bound cut through."""
    monkeypatch.setattr(pex_measure_stderr, "_write_log", lambda log, chunk: None)
    record = _record(tmp_path, monkeypatch, limit=20)
    for line in (b"first line\n", b"second line\n", b"last line\n"):
        record.write(line)
    record.close()

    assert record.retained == b"cond line\nlast line\n"
    assert record.last_lines(10) == ["last line"]


@pytest.mark.parametrize(
    ("separator", "kept"),
    [
        (b"\n", 0),
        (b"\r\n", 0),
        (b"\r", 0),
        (b"\x0b", 0),
        (b"\xc2\x85", 0),
        (b"\xe2\x80\xa8", 0),
        (b"\r\n", 1),
        (b"\xc2\x85", 1),
        (b"\xe2\x80\xa8", 1),
        (b"\xe2\x80\xa8", 2),
    ],
)
@pytest.mark.parametrize("chunk_size", [1, 100])
def test_record_fallback_keeps_a_complete_line_at_the_bound(
    tmp_path, monkeypatch, separator, kept, chunk_size
):
    monkeypatch.setattr(pex_measure_stderr, "_write_log", lambda log, chunk: None)
    suffix = b"".join(f"{i}\n".encode() for i in range(10))
    retained = separator[len(separator) - kept :] + suffix
    record = _record(tmp_path, monkeypatch, limit=len(retained))
    payload = b"old" + separator + suffix
    for start in range(0, len(payload), chunk_size):
        record.write(payload[start : start + chunk_size])
    record.close()

    assert record.retained == retained
    assert record.last_lines(10) == [str(i) for i in range(10)]


def test_record_log_readback_discards_a_cut_utf8_line(tmp_path, monkeypatch):
    record = _record(tmp_path, monkeypatch, limit=len(b"\x82\xac\nsecond\n"))
    record.write("first €\nsecond\n".encode())
    record.close()

    assert record.last_lines(2) == ["first €", "second"]
