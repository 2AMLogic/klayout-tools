"""The pin-existence check behind ``constraints.power_activity_pins``
(issues #9590, #9601): it is bounded to the requested names.

``_pin_override_lines`` used to enumerate every pin of the design
(``get_pins -hierarchical *``) once per corner session to validate the few
names a request gives. Measured on openroad 26Q3-1510 (a flat sky130 netlist,
one single-threaded session) that was 1.1 s at 250k pins and 3.6 s at 750k pins
(13-17 % of a load/link/``report_power_metric`` probe session), while a
``get_pins -quiet <name>`` per name stays under 5 ms for hundreds of names at
any size.

The check is now a per-name ``get_pins -quiet`` accepted only when it returns
exactly one pin *whose full name is the requested string*, and anything it does
not accept is decided exactly as before, against the full-name enumeration
built lazily. The fallback is not optional: measured against the real engine,
``get_pins`` reads a name starting with ``-`` as an option (``STA-0562``, a raw
engine error instead of ``[ERROR KLT-POWER-PINS]``) and treats ``*``/``?`` in a
real instance name as wildcards, so a bounded lookup alone would crash on, or
wrongly reject, pins the exact lookup accepts.

The hermetic half runs the generated Tcl in ``tclsh`` against a stub design
that logs every ``get_pins`` call, so "never enumerates when every name
resolves" is checked, not inferred from the text. The live half
(``-m live_openroad``) pins the same cases against the real engine.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import _power_activity
from klayout_tools._tcl import tcl_literal
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _propagated_constraints,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TCLSH = shutil.which("tclsh")

#: Full names of the stub design's pins. ``x*y`` and ``xay`` collide under
#: glob matching; ``-dash`` is a real instance whose name leads with ``-``.
_DESIGN = [
    "inv_a/Y",
    "inv_b/Y",
    "ff_a/Q",
    "-dash/Y",
    "x*y/Y",
    "xay/Y",
]

# The engine facts the stub reproduces (measured on openroad 26Q3-1510):
# ``get_pins`` takes a glob, reads a leading ``-`` as an option, and
# ``-hierarchical *`` lists every pin. Every call is logged to stdout.
_STUB = r"""
proc get_full_name {pin} { return [string range $pin 4 end-1] }
proc get_pins {args} {
    set hier 0
    set patterns {}
    foreach arg $args {
        if {$arg eq "-hierarchical"} {
            set hier 1
        } elseif {$arg eq "-quiet"} {
        } elseif {[string index $arg 0] eq "-"} {
            puts "OPTION_ERROR $arg"
            error "\[ERROR STA-0562\] get_pins $arg is not a known keyword or flag."
        } else {
            lappend patterns $arg
        }
    }
    puts "GET_PINS hier=$hier patterns=$patterns"
    set found {}
    foreach full $::DESIGN {
        foreach pattern $patterns {
            if {[string match $pattern $full]} {
                lappend found "pin<$full>"
                break
            }
        }
    }
    return $found
}
proc set_power_activity {args} { puts "SET_POWER_ACTIVITY $args" }
"""

_ENTRY = {"activity": 2.0}


def _run(names: list[str], tmp_path: Path) -> dict[str, Any]:
    """Run the generated check against the stub design in ``tclsh``."""
    lines = _power_activity.power_activity_lines({"pins": [{"pins": names, **_ENTRY}]})
    design = " ".join(tcl_literal(full) for full in _DESIGN)
    script = tmp_path / "check.tcl"
    script.write_text(
        f"set ::DESIGN [list {design}]\n{_STUB}\n" + "\n".join(lines) + "\n"
    )
    proc = subprocess.run(
        [str(_TCLSH), str(script)], text=True, capture_output=True, check=False
    )
    calls = [x for x in proc.stdout.splitlines() if x.startswith("GET_PINS")]
    return {
        "returncode": proc.returncode,
        "stderr": proc.stderr,
        # get_pins was handed a name it would read as an option (the real
        # engine prints [ERROR STA-0562] for it even inside a catch)
        "option_errors": [
            x for x in proc.stdout.splitlines() if x.startswith("OPTION_ERROR")
        ],
        "enumerations": calls.count("GET_PINS hier=1 patterns=*"),
        "lookups": sum("hier=0" in call for call in calls),
        "overrides": [
            x for x in proc.stdout.splitlines() if x.startswith("SET_POWER_ACTIVITY")
        ],
    }


needs_tclsh = pytest.mark.skipif(_TCLSH is None, reason="requires a Tcl interpreter")


# -- bounded: a request whose names all resolve never enumerates the design ---#


@needs_tclsh
@pytest.mark.parametrize(
    "names",
    [
        ["inv_a/Y"],
        ["inv_a/Y", "ff_a/Q", "inv_b/Y"],
    ],
)
def test_resolved_names_never_enumerate_the_design(names, tmp_path):
    out = _run(names, tmp_path)

    assert out["returncode"] == 0, out["stderr"]
    assert out["enumerations"] == 0
    assert out["lookups"] == len(names)
    # The resolved pin objects, not the names, go to -pins, in request order
    # (Tcl braces a list of several words, not a single one).
    pins = " ".join(f"pin<{name}>" for name in names)
    pins = f"{{{pins}}}" if len(names) > 1 else pins
    assert out["overrides"] == [f"SET_POWER_ACTIVITY -pins {pins} -activity 2.0"]


# -- parity: everything the lookup does not accept is decided exactly as the
#    enumeration decided it ----------------------------------------------------#


@needs_tclsh
@pytest.mark.parametrize(
    ("names", "missing"),
    [
        # glob matching several pins, a glob matching exactly one pin (full
        # name differs), a top-level port, a nonexistent pin
        (["inv_*/Y"], ["inv_*/Y"]),
        (["ff_*/Q"], ["ff_*/Q"]),
        (["a"], ["a"]),
        (["nope/Y"], ["nope/Y"]),
        # every miss is named, in request order, beside an accepted pin
        (["inv_a/Y", "inv_*/Y", "a", "nope/Y"], ["inv_*/Y", "a", "nope/Y"]),
        # a leading '-' is an option to get_pins: still the same clean error
        (["-foo/Y"], ["-foo/Y"]),
        (["-hierarchical"], ["-hierarchical"]),
    ],
)
def test_misses_are_rejected_with_the_pin_error(names, missing, tmp_path):
    out = _run(names, tmp_path)

    assert out["returncode"] == 1
    assert "[ERROR KLT-POWER-PINS]" in out["stderr"]
    assert f"no instance pin named exactly {', '.join(missing)} in the" in out["stderr"]
    assert "STA-0562" not in out["stderr"]
    assert out["option_errors"] == []
    assert out["lookups"] == len([n for n in names if not n.startswith("-")])
    assert out["overrides"] == []
    # Built once however many names missed.
    assert out["enumerations"] == 1


@needs_tclsh
@pytest.mark.parametrize("name", ["-dash/Y", "x*y/Y"])
def test_real_pins_the_lookup_cannot_probe_are_still_accepted(name, tmp_path):
    """A real pin named with a leading '-' (get_pins would raise) or with a
    wildcard that matches a sibling too (two hits) is accepted, as the exact
    enumeration always accepted it."""
    out = _run(["inv_a/Y", name], tmp_path)

    assert out["returncode"] == 0, out["stderr"]
    assert out["enumerations"] == 1
    assert out["option_errors"] == []
    assert out["overrides"] == [
        f"SET_POWER_ACTIVITY -pins {{pin<inv_a/Y> pin<{name}>}} -activity 2.0"
    ]


# -- script shape --------------------------------------------------------------#


def test_the_bounded_lookup_precedes_the_enumeration():
    lines = _power_activity.power_activity_lines(
        {"pins": [{"pins": ["u1/Y"], **_ENTRY}]}
    )
    text = "\n".join(lines)

    assert "get_pins -quiet $klt_power_name" in text
    assert text.index("get_pins -quiet $klt_power_name") < text.index(
        "get_pins -hierarchical *"
    )
    # The enumeration is only reachable for a name the lookup did not accept.
    assert "if {![info exists klt_power_all]} {" in [x.strip() for x in lines]


def test_no_request_still_emits_nothing():
    assert _power_activity.power_activity_lines(None) == []
    assert _power_activity.power_activity_lines({"activity": 0.1}) == [
        "set_power_activity -global -activity 0.1"
    ]


# -- live engine ---------------------------------------------------------------#

#: Instance names that stress a pattern lookup: escaped identifiers holding
#: ``[ ] . / ? *`` and a leading ``-``, and ``qaz``, which the wildcard
#: ``q?z`` also matches.
_TRICKY_NETLIST = """\
module top (clk, a, q);
  input clk, a;
  output q;
  wire n0, n1, n2, n3, n4, n5, n6, nq;
  sky130_fd_sc_hd__inv_2 \\-dash  (.A(a), .Y(n0));
  sky130_fd_sc_hd__inv_2 \\q?z  (.A(a), .Y(n1));
  sky130_fd_sc_hd__inv_2 qaz (.A(a), .Y(n2));
  sky130_fd_sc_hd__inv_2 \\u[1]  (.A(a), .Y(n3));
  sky130_fd_sc_hd__inv_2 u1 (.A(a), .Y(n4));
  sky130_fd_sc_hd__inv_2 \\ab/cd  (.A(a), .Y(n5));
  sky130_fd_sc_hd__inv_2 \\x*y  (.A(a), .Y(n6));
  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(clk), .D(n0), .Q(q));
endmodule
"""


def _live_tricky(tmp_path, name: str, pins: list[str]) -> dict[str, Any]:
    case_dir = tmp_path / name
    case_dir.mkdir()
    _write(case_dir / "top.v", _TRICKY_NETLIST)
    request = {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _propagated_constraints(
            power_activity_pins=[{"pins": pins, "activity": 1.0}]
        ),
    }
    request_path = _write_request(case_dir / "request.json", request)
    return run_sta(request_path, pdk_variant="sky130A")


@_LIVE_ONLY
def test_live_engine_accepts_exact_names_a_pattern_lookup_cannot_probe(tmp_path):
    pins = ["-dash/Y", "q?z/Y", "x*y/Y", "u[1]/Y", "ab/cd/Y"]
    report = _live_tricky(tmp_path, "accepted", pins)

    assert report["power_basis"]["pin_overrides"] == {"count": 5, "pins": pins}
    assert report["estimated_power_mw"] is not None


@_LIVE_ONLY
def test_live_engine_rejects_every_miss_with_the_pin_error(tmp_path):
    """``-foo/Y`` is an option to ``get_pins`` (``STA-0562``), ``qa?/Y``
    matches exactly one pin whose full name differs, ``*`` matches many."""
    misses = ["-foo/Y", "qa?/Y", "u*/Y", "a", "nope/Y"]
    with pytest.raises(PostRouteStaError) as excinfo:
        _live_tricky(tmp_path, "rejected", ["u1/Y", *misses])

    message = str(excinfo.value)
    assert "KLT-POWER-PINS" in message
    assert "no instance pin named exactly " + ", ".join(misses) in message
    assert "STA-0562" not in message
