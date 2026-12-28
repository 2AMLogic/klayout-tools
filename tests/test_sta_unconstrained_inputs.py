"""The ``unconstrained_inputs`` record of `klt sta`'s constraint completeness
(issue #11277).

An input port with no input delay is never a timing startpoint, so its paths
are untimed while the engine's own two checks -- unconstrained endpoints and
unclocked registers -- can stay at zero. The third record counts the inputs
that lack an arrival, per bound: the session inventories ``[all_inputs]`` and
Python, which emitted every ``set_input_delay`` line, judges each port
against the request. These tests cover the policy, the inventory's Tcl and
its record parser through ``tclsh``.
"""

from __future__ import annotations

import inspect
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from klayout_tools import post_route_sta as sta
from klayout_tools.post_route_sta_completeness import _parse_constraint_completeness
from klayout_tools.post_route_sta_input_arrivals import (
    INVENTORY_CHECK,
    input_arrivals,
    inventory_lines,
)

_LIMIT = sta._COMPLETENESS_SAMPLE_LIMIT


# -- the policy: which inventoried ports lack an arrival --------------------- #


def _constraints(**fields) -> SimpleNamespace:
    """The four constraint values :func:`input_arrivals` reads, as given."""
    return SimpleNamespace(
        **{
            "input_delay_ns": None,
            "input_delays": None,
            "false_path_from": None,
            "false_path_edges": None,
            **fields,
        }
    )


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        pytest.param(None, ("min", "max"), id="no_delay"),
        pytest.param({"min_ns": 0.1}, ("max",), id="min_only"),
        pytest.param({"max_ns": 0.2}, ("min",), id="max_only"),
        pytest.param({"min_ns": 0.1, "max_ns": 0.2}, (), id="both"),
    ],
)
def test_the_issue_table_per_bound(entry, expected):
    """No entry reports both bounds; a one-bound entry only the other one."""
    inputs = input_arrivals(
        "clk", None, _constraints(input_delays={"d_in": entry} if entry else None)
    )
    assert inputs.missing("d_in") == expected


def test_the_scalar_default_reaches_every_unmapped_port_and_no_mapped_one():
    inputs = input_arrivals(
        "clk",
        None,
        _constraints(
            input_delay_ns=0.1,
            input_delays={"b[0]": {"min_ns": 0.2}, "io": {"max_ns": 0}},
        ),
    )
    assert inputs.missing("b[0]") == ("max",)
    assert inputs.missing("b[1]") == ()
    assert inputs.missing("io") == ("min",)
    assert inputs.missing("never_mentioned") == ()
    without_default = input_arrivals(
        "clk", None, _constraints(input_delays={"b[0]": {"min_ns": 0.2}})
    )
    assert without_default.missing("b[0]") == ("max",)
    assert without_default.missing("b[1]") == ("min", "max")


@pytest.mark.parametrize("clock", ["clk2", "ext", "klt_gen_clk_0"])
def test_an_entry_on_any_declared_clock_counts_as_an_arrival(clock):
    inputs = input_arrivals(
        "clk",
        None,
        _constraints(
            input_delays={"d": {"min_ns": 0.1, "max_ns": 0.2, "clock": clock}}
        ),
    )
    assert inputs.missing("d") == ()


def test_a_derived_entry_counts_for_both_bounds():
    inputs = input_arrivals(
        "clk",
        None,
        _constraints(input_delays={"d": {"after_port": "q", "delay_ns": 0.3}}),
    )
    assert inputs.missing("d") == ()


def test_every_port_a_clock_is_defined_on_is_excluded():
    extras = {
        "clocks": [{"port": "clk2", "period_ns": 20.0}],
        "generated_clocks": [{"source": "clk", "port": "clk_fwd"}],
    }
    inputs = input_arrivals(
        "clk", extras, _constraints(input_delays={"clk2": {"min_ns": 0}})
    )
    for port in ("clk", "clk2", "clk_fwd"):
        assert inputs.missing(port) == ()
    assert inputs.missing("d") == ("min", "max")
    plain = input_arrivals("clk", None, _constraints())
    assert plain.missing("clk2") == ("min", "max")
    assert plain.missing("clk_fwd") == ("min", "max")


def test_fully_cut_ports_are_excluded_and_a_one_edge_cut_is_not():
    edges = [
        {"port": "rst_n", "edge": "rise"},
        {"port": "d_in", "edge": "fall"},
        {"port": "d_in", "edge": "rise"},
    ]
    inputs = input_arrivals(
        "clk", None, _constraints(false_path_from=["cfg"], false_path_edges=edges)
    )
    assert inputs.missing("cfg") == ()
    assert inputs.missing("d_in") == ()
    assert inputs.missing("rst_n") == ("min", "max")


# -- the inventory's Tcl and its record -------------------------------------- #


def _session(ports: list[str] | None, *, check_pins: list[str] | None = None) -> str:
    """The shipped completeness Tcl run in ``tclsh`` against a fake engine
    whose ``all_inputs`` is ``ports`` (``None``: the command is missing) and
    whose ``check_timing_cmd`` is clean unless ``check_pins`` is given, which
    it lists under the endpoints check."""
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("tclsh unavailable")
    literal = " ".join(f"{{{pin}}}" for pin in check_pins or [])
    prelude = [
        "namespace eval sta {}",
        "proc sta::check_timing_cmd {args} {",
        "    if {[lindex $args 3]} { return {} }",
        "    return [list [list {Warning: unconstrained endpoints.} " + literal + "]]",
        "}",
    ]
    if ports is not None:
        prelude += [
            "proc all_inputs {} { return [list "
            + " ".join(f"{{{p}}}" for p in ports)
            + "] }",
            "proc get_full_name {port} { return $port }",
        ]
    result = subprocess.run(
        [tcl],
        input="\n".join(prelude + sta._constraint_completeness_lines()),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


_UNDELAYED = input_arrivals("clk", None, _constraints())
_DEFAULT = input_arrivals("clk", None, _constraints(input_delay_ns=0.1))
_OK = {"status": "ok", "truncated": False, "reason": None}


def _both(*ports: str) -> list[dict]:
    return [{"port": port, "bounds": ["min", "max"]} for port in ports]


def test_the_inventory_precedes_the_engine_checks_and_names_every_input():
    lines = sta._constraint_completeness_lines()
    inventory = inventory_lines()
    assert lines[1 : 1 + len(inventory)] == inventory
    assert lines.index("    set klt_cc_inputs [all_inputs]") < lines.index(
        "        foreach klt_cc_record [sta::check_timing_cmd {*}$klt_cc_flags] {"
    )
    out = _session(["clk", "d_in", "b[1]", "b[0]"])
    assert [line for line in out.splitlines() if f"\t{INVENTORY_CHECK}\t" in line] == [
        f"CHECK\t{INVENTORY_CHECK}\t4",
        f"ITEM\t{INVENTORY_CHECK}\t636c6b",
        f"ITEM\t{INVENTORY_CHECK}\t645f696e",
        f"ITEM\t{INVENTORY_CHECK}\t625b315d",
        f"ITEM\t{INVENTORY_CHECK}\t625b305d",
    ]
    parsed = _parse_constraint_completeness(out, _UNDELAYED)
    assert parsed["unconstrained_inputs"] == {
        **_OK,
        "count": 3,
        "sample": _both("d_in", "b[1]", "b[0]"),
    }
    assert parsed["status"] == "incomplete"


def test_the_inventory_is_not_capped_and_the_sample_is():
    ports = ["clk"] + [f"in{i:02d}" for i in range(25)]
    out = _session(ports)
    assert out.count(f"ITEM\t{INVENTORY_CHECK}\t") == 26
    check = _parse_constraint_completeness(out, _UNDELAYED)["unconstrained_inputs"]
    assert check["count"] == 25
    assert check["truncated"] is True
    assert check["sample"] == _both(*ports[1 : 1 + _LIMIT])


def test_the_roll_up_is_complete_only_when_the_inputs_are_constrained():
    out = _session(["clk", "d"])
    assert _parse_constraint_completeness(out, _UNDELAYED)["status"] == "incomplete"
    assert _parse_constraint_completeness(out, _DEFAULT)["status"] == "complete"


@pytest.mark.parametrize(
    ("ports", "rows", "reason"),
    [
        pytest.param(
            None, None, f"engine {INVENTORY_CHECK} query failed", id="no_all_inputs"
        ),
        pytest.param(["clk"], [], f"no {INVENTORY_CHECK} total", id="no_total"),
        pytest.param(
            ["clk"],
            [f"CHECK\t{INVENTORY_CHECK}\t2"],
            "inventory has 0 port(s) for a total of 2",
            id="total_without_ports",
        ),
        pytest.param(
            ["clk"],
            [f"CHECK\t{INVENTORY_CHECK}\t0", f"CHECK\t{INVENTORY_CHECK}\t1"],
            f"duplicate {INVENTORY_CHECK} totals",
            id="duplicate",
        ),
        pytest.param(
            ["clk"],
            [f"CHECK\t{INVENTORY_CHECK}\tn"],
            f"malformed {INVENTORY_CHECK} total",
            id="non_integer",
        ),
        pytest.param(
            ["clk"],
            [f"CHECK\t{INVENTORY_CHECK}\t2", f"ITEM\t{INVENTORY_CHECK}\t636c6b"],
            "inventory has 1 port(s) for a total of 2",
            id="short",
        ),
    ],
)
def test_an_unusable_inventory_is_unavailable_never_zero(ports, rows, reason):
    """The fake engine's own inventory rows are replaced by ``rows`` -- each
    a check that did not run, so ``count`` is null and the roll-up reads
    unknown rather than a clean zero."""
    out = _session(ports)
    if rows is not None:
        kept = [
            line
            for line in out.splitlines()
            if f"\t{INVENTORY_CHECK}\t" not in line and line != sta._COMPLETENESS_BEGIN
        ]
        out = "\n".join([sta._COMPLETENESS_BEGIN, *rows, *kept]) + "\n"
    check = _parse_constraint_completeness(out, _UNDELAYED)["unconstrained_inputs"]
    assert check == {
        "status": "unavailable",
        "count": None,
        "sample": [],
        "truncated": None,
        "reason": check["reason"],
    }
    assert reason in check["reason"]
    assert _parse_constraint_completeness(out, _UNDELAYED)["status"] == "unknown"


def test_a_failed_inventory_does_not_hide_a_gap_the_engine_found():
    parsed = _parse_constraint_completeness(
        _session(None, check_pins=["ff/D"]), _UNDELAYED
    )
    assert parsed["unconstrained_inputs"]["status"] == "unavailable"
    assert parsed["status"] == "incomplete"


def test_without_the_request_policy_the_record_is_unavailable():
    out = _session(["clk", "d"])
    parsed = _parse_constraint_completeness(out)
    check = parsed["unconstrained_inputs"]
    assert check["status"] == "unavailable" and check["count"] is None
    assert "supplied" in check["reason"]
    assert parsed["status"] == "unknown"


def test_an_absent_block_leaves_the_record_unavailable_like_the_others():
    parsed = _parse_constraint_completeness("no markers here", _DEFAULT)
    check = parsed["unconstrained_inputs"]
    assert check["status"] == "unavailable" and check["count"] is None
    assert "absent" in check["reason"]
    assert parsed["status"] == "unknown"


@pytest.mark.parametrize("other", ["a\tb", "a\nb", "entrée[1]", sta._COMPLETENESS_END])
def test_the_inventory_preserves_distinct_port_names_through_lookup(other):
    inputs = input_arrivals(
        "clk", None, _constraints(input_delays={"a b": {"min_ns": 0.1, "max_ns": 0.2}})
    )
    parsed = _parse_constraint_completeness(_session(["a b", other]), inputs)
    assert parsed["status"] == "incomplete"
    assert parsed["unconstrained_inputs"] == {**_OK, "count": 1, "sample": _both(other)}


def test_duplicate_inventory_names_cannot_certify_a_complete_design():
    parsed = _parse_constraint_completeness(_session(["clk", "clk"]), _DEFAULT)
    check = parsed["unconstrained_inputs"]
    assert parsed["status"] == "unknown"
    assert check["status"] == "unavailable" and check["count"] is None
    assert "duplicate" in check["reason"]


@pytest.mark.parametrize("payload", ["", "f", "zz", "61 62", "ff"])
def test_malformed_port_encoding_makes_the_inventory_unavailable(payload):
    out = _session(["clk"]).replace(
        f"ITEM\t{INVENTORY_CHECK}\t636c6b", f"ITEM\t{INVENTORY_CHECK}\t{payload}"
    )
    parsed = _parse_constraint_completeness(out, _DEFAULT)
    assert parsed["status"] == "unknown"
    check = parsed["unconstrained_inputs"]
    assert check["status"] == "unavailable" and check["count"] is None


def test_a_legacy_inventory_cannot_be_mistaken_for_encoded_names():
    out = _session(["a b"]).replace(INVENTORY_CHECK, "input_ports")
    parsed = _parse_constraint_completeness(out, _DEFAULT)
    assert parsed["status"] == "unknown"
    assert parsed["unconstrained_inputs"]["count"] is None


def test_stray_engine_lines_never_become_a_port():
    out = _session(["clk", "d"]).replace(
        f"CHECK\t{INVENTORY_CHECK}\t2",
        f"[WARNING STA-0441] something\nCHECK\t{INVENTORY_CHECK}\t2\n"
        "ITEM\tunconstrained_endpoints\td",
    )
    check = _parse_constraint_completeness(out, _UNDELAYED)["unconstrained_inputs"]
    assert check["sample"] == _both("d")


def test_the_inventory_tcl_takes_nothing_from_the_request():
    """The session script stays a function of the clock ports alone: the
    request's delays never reach the Tcl, so no replay depends on them."""
    assert list(inspect.signature(sta._constraint_completeness_lines).parameters) == [
        "clock_ports"
    ]
    assert "delay" not in "\n".join(inventory_lines())
    assert "klt_ports_by_name" not in "\n".join(inventory_lines())
