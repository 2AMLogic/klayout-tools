"""A run that dies on a signal carries its whole stack trace (issue #11572,
`klayout_tools._openroad_io.format_engine_error`).

OpenROAD's crash handler ends the stream with numbered frames --
``<n># <symbol or 0x<address>> in <object>``. The last-three-lines tail that
stands in for a diagnosis named only the outermost frames, those of
``libc``; the ones that name the crashing function were dropped. A signal
death is now read separately; every other failure keeps its message.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from klayout_tools import _openroad_io
from klayout_tools._openroad_io import format_engine_error
from klayout_tools.place_and_route import _engine_error_message


def _completed(returncode=1, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


#: The trace of a real crash (OpenROAD 26Q4-1310-g98c6045c72, gf180mcuD), the
#: symbol of frame 0 made up: a report kept only frames 20-22.
_FRAMES = (
    ["0# sta::GateTableModel::driveResistance in /usr/bin/openroad"]
    + [f"{n}# 0x{0x7F0000000000 + n * 0x1234:012X} in openroad" for n in range(1, 20)]
    + [
        "20# 0x00007F4A2C0B1D80 in /lib/x86_64-linux-gnu/libc.so.6",
        "21# __libc_start_main in /lib/x86_64-linux-gnu/libc.so.6",
        "22# 0x000055D0A1B2C3E0 in openroad",
    ]
)
_TRACE = "Signal 11 received\nStack trace:\n" + "\n".join(_FRAMES) + "\n"
_BANNER = "OpenROAD 26Q4-1310-g98c6045c72 \n[INFO ORD-0030] Using 1 thread(s).\n"
_CRASHED = "openroad {} exited with code {}: "


@pytest.fixture(autouse=True)
def _no_version_probe(monkeypatch):
    monkeypatch.setattr(_openroad_io, "openroad_version", lambda: None)


def test_a_signal_death_carries_every_frame():
    completed = _completed(-11, stdout=_BANNER + _TRACE)

    message = format_engine_error(completed, context="'place' stage")

    assert message == _CRASHED.format("'place' stage", -11) + " ".join(_FRAMES)
    assert "driveResistance" in message  # the function, not only libc's frames


def test_the_engine_version_still_follows_a_crash(monkeypatch):
    monkeypatch.setattr(
        _openroad_io, "openroad_version", lambda: "26Q4-1310-g98c6045c72"
    )

    message = format_engine_error(_completed(-11, stdout=_TRACE), context="sta run")

    assert message.endswith(" -- openroad -version: 26Q4-1310-g98c6045c72")


def test_a_trace_on_stderr_is_found_behind_other_output():
    completed = _completed(
        -11, stdout=_BANNER, stderr="[WARNING ORD-0001] x\n" + _TRACE
    )

    message = format_engine_error(completed, context="'route' stage")

    # Every frame, and no stderr head repeating what the trace shows.
    assert message == _CRASHED.format("'route' stage", -11) + " ".join(_FRAMES)


def test_a_line_printed_through_the_trace_does_not_cut_it():
    stdout = _BANNER + "Signal 11 received\n" + "\n".join(_FRAMES[:12])
    stdout += "\n[INFO DRT-0199] Finished route\n" + "\n".join(_FRAMES[12:]) + "\n"

    message = format_engine_error(_completed(-11, stdout=stdout), context="sta run")

    assert message == _CRASHED.format("sta run", -11) + " ".join(
        [*_FRAMES[:12], "[INFO DRT-0199] Finished route", *_FRAMES[12:]]
    )


def test_a_bracketed_line_does_not_hide_the_trace():
    completed = _completed(
        -11, stderr="[ERROR ORD-0033] Signal 11 received.\n" + _TRACE
    )

    message = format_engine_error(completed, context="sta run")

    assert message == _CRASHED.format("sta run", -11) + " ".join(_FRAMES)


def test_a_signal_death_without_a_trace_keeps_the_three_line_tail():
    # The OOM killer's SIGKILL: whatever the engine had printed so far.
    killed = _completed(-9, stdout="a\nb\nc\nd\n")
    assert format_engine_error(killed, context="sta run") == (
        _CRASHED.format("sta run", -9) + "b c d"
    )
    # One frame-shaped line is not a trace.
    single = _completed(-11, stdout="x\n0# 0x0000 in openroad\n")
    assert format_engine_error(single, context="sta run") == (
        _CRASHED.format("sta run", -11) + "x 0# 0x0000 in openroad"
    )


def test_a_non_signal_failure_keeps_its_message():
    # A shell reports the same crash as exit 139; klt sees the signal, so a
    # plain non-zero exit with frame-shaped lines keeps its three-line tail.
    completed = _completed(139, stdout=_BANNER + _TRACE)

    assert format_engine_error(completed, context="sta run") == (
        _CRASHED.format("sta run", 139) + " ".join(_FRAMES[-3:])
    )


def test_the_place_and_route_wrapper_delegates():
    completed = _completed(-11, stdout=_TRACE)

    message = _engine_error_message("place", completed)

    assert message == _CRASHED.format("'place' stage", -11) + " ".join(_FRAMES)
