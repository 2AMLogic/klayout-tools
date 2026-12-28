"""Run the generated design/SPEF net-correlation check against net connectivity."""

import shutil
import subprocess

import pytest

from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools import post_route_sta as sta
from klayout_tools._paths import count_spef_nets_annotated, tcl_net_list
from klayout_tools._sta_request_diag import SPEF_SKIP_EXEMPT_NET
from klayout_tools.place_and_route import (
    _SPEF_NET_CHECK_BEGIN,
    _SPEF_NET_CHECK_END,
    _SPEF_NET_CHECK_RE,
)
from test_post_route_sta import (
    _ANNOTATED_PATH,
    _UNANNOTATED_PATH,
    _delay_blocks,
    _listed_stdout,
)

# Connectivity stubs, measured against OpenROAD 26Q3 on the issue's fixture
# (sky130_fd_sc_hd__dfrtp_1): a loadless input has no OpenSTA pin and only
# its own port terminal; `getTermCount` counts that terminal (1) while
# `getITermCount` does not (0); a supply net OpenSTA does not model yields a
# literal NULL from `get_ports -of_objects`, which `sta::is_object` rejects;
# a supply's signal type comes from OpenDB's `getSigType`.
_TCL = """
set klt_by_name_queries 0
set klt_bulk_queries 0
proc get_nets {quiet pattern} {
    global nets klt_by_name_queries klt_bulk_queries
    if {$pattern eq "*"} {
        incr klt_bulk_queries
        return $nets
    }
    incr klt_by_name_queries
    if {$pattern in $nets} {return [list $pattern]}
    return {}
}
proc get_full_name {net} {return $net}
namespace eval sta {}
proc sta::is_object {obj} {
    if {$obj eq "NULL"} {return 0}
    return 1
}
proc sta::sta_to_db_net {net} {
    if {$net eq "unknown_db"} {error "net lookup failed"}
    interp alias {} dbnet_$net {} term_count $net
    return dbnet_$net
}
proc term_count {net method} {
    switch -exact -- $method {
        getTermCount {return [expr {$net in {physical_only empty_port} ? 1 : 0}]}
        getITermCount {return [expr {$net in {physical_load_port} ? 1 : 0}]}
        getSigType {
            if {$net in {vdd_supply}} {return POWER}
            if {$net in {vss_ground vss_typed_port}} {return GROUND}
            return SIGNAL
        }
        default {error "unexpected method"}
    }
}
proc get_pins {quiet option net} {
    switch -exact -- $net {
        loaded - missed - VDD {return {driver sink}}
        unknown_pins {error "pin lookup failed"}
        sink_only - connected_port {return sink}
        empty - empty_port - empty_unknown_ports -
        physical_only - unknown_db - unused_port - vdd_supply -
        vss_ground - vss_typed_port - physical_load_port - null_port_signal -
        solo_output_port {return {}}
        unknown_dir {return broken}
        default {return driver}
    }
}
proc get_property {pin prop} {
    if {$pin eq "broken"} {error "unknown direction"}
    if {$pin eq "driver"} {return output}
    if {$pin in {out_port different_output_port_name}} {return output}
    if {$pin eq "inout_port"} {return inout}
    return input
}
proc get_ports {quiet option net} {
    if {$net in {port_net empty_port}} {return different_output_port_name}
    if {$net in {unknown_ports empty_unknown_ports}} {error "port lookup failed"}
    if {$net in {unused_port connected_port physical_load_port vss_typed_port}} {
        return in_port
    }
    if {$net eq "solo_output_port"} {return out_port}
    if {$net eq "feed_port"} {return {in_port out_port}}
    if {$net eq "inout_port"} {return inout_port}
    if {$net in {vdd_supply null_port_signal}} {return NULL}
    return {}
}
"""


@pytest.mark.parametrize(
    ("nets", "spef", "counts", "exempt", "missing"),
    [
        (["loaded", "u/bus[0]"], ["loaded"], (1, 1), 1, []),
        (["loaded", "empty"], ["loaded"], (1, 1), 1, []),
        (["empty"], [], (0, 0), 1, []),
        (
            ["physical_only", "unknown_db"],
            [],
            (0, 2),
            0,
            ["physical_only", "unknown_db"],
        ),
        (
            ["empty_port", "empty_unknown_ports"],
            [],
            (0, 2),
            0,
            ["empty_port", "empty_unknown_ports"],
        ),
        (["loaded", "u/bus[0]"], ["loaded", "u/bus[0]"], (1, 1), 1, []),
        (
            ["loaded", "u/bus[0]", "missed", "port_net"],
            ["loaded"],
            (1, 3),
            1,
            ["missed", "port_net"],
        ),
        (["u/bus[0]"], ["u/bus[0]"], (0, 0), 1, []),
        (
            [
                "loaded",
                "unknown_pins",
                "unknown_dir",
                "unknown_ports",
                "sink_only",
                "empty",
            ],
            ["loaded"],
            (1, 5),
            1,
            ["unknown_pins", "unknown_dir", "unknown_ports", "sink_only"],
        ),
    ],
)
def test_design_counts_and_missing_sample(
    tmp_path, nets, spef, counts, exempt, missing
):
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "correlate.tcl"
    script.write_text(
        _TCL
        + "\nset nets {"
        + " ".join(nets)
        + "}\n"
        + "\n".join(sta._spef_net_check_lines(spef))
    )
    output = subprocess.run(
        [tclsh, str(script)], text=True, capture_output=True, check=True
    )
    stdout = "\n".join(
        [
            output.stdout,
            _delay_blocks(_UNANNOTATED_PATH, _ANNOTATED_PATH),
            _listed_stdout([], [], []),
        ]
    )
    run = sta.OpenRoadResult(returncode=0, stdout=stdout, stderr="", engine_log=None)
    block = sta._spef_annotation_block(run, spef)
    assert (block["design_nets_annotated"], block["design_nets_total"]) == counts
    assert block["design_nets_exempt"] == exempt
    assert block["design_nets_missing_sample"] == missing
    assert (block["nets_annotated"], block["nets_total"]) == (len(spef), len(spef))
    complete = counts[1] > 0 and counts[0] == counts[1]
    assert block["annotation_complete"] is complete
    assert (block["annotation_warning"] is None) is complete


def _run_correlation(tmp_path, nets, spef, *, extra_tcl=""):
    """Run the standalone correlation Tcl on a stubbed net table; return
    ``(stdout, per_name_queries, bulk_queries)`` -- the last two from the
    instrumented ``get_nets`` stub, which reports its counts on stderr."""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "correlate.tcl"
    script.write_text(
        _TCL
        + "\nset nets {"
        + " ".join(nets)
        + "}\n"
        + extra_tcl
        + "\n"
        + "\n".join(sta._spef_net_check_lines(spef))
        + '\nputs stderr "QUERIES $klt_by_name_queries $klt_bulk_queries"\n'
    )
    output = subprocess.run(
        [tclsh, str(script)], text=True, capture_output=True, check=True
    )
    by_name, bulk = map(int, output.stderr.strip().split()[1:])
    return output.stdout, by_name, bulk


_DANGLING_ONLY = (
    "proc get_pins {quiet option net} {\n"
    '    if {$net eq "dangling"} {return driver}\n'
    "    return {driver sink}\n"
    "}\n"
)


def _net_check(stdout: str) -> tuple[int, int, int, int]:
    parsed = count_spef_nets_annotated(
        stdout,
        begin=sta._SPEF_NET_CHECK_BEGIN,
        end=sta._SPEF_NET_CHECK_END,
        pattern=sta._SPEF_NET_CHECK_RE,
    )
    assert parsed is not None
    return parsed


@pytest.mark.parametrize("size", [1_000, 80_000])
def test_spef_side_lookup_stays_one_bulk_query_as_names_grow(tmp_path, size):
    """Issue #11351: the SPEF-side count must not search OpenSTA once per
    SPEF name -- a caller reported that loop keeping the first corner of a
    660,000-instance DEF from reaching ``read_spef`` for tens of minutes.
    The query counts are the regression signal: one bulk ``get_nets -quiet
    *`` and zero per-name queries at every size, with all four counts still
    exact."""
    flat = size - 4
    nets = [f"n{i}" for i in range(flat)] + [
        "bus[3]",
        "u_sub/n1",
        "dangling",
        "design_only",
    ]
    spef = [f"n{i}" for i in range(flat)] + [
        "bus[3]",
        "u_sub/n1",
        "dangling",
        "spef_only",
    ]
    stdout, by_name, bulk = _run_correlation(
        tmp_path, nets, spef, extra_tcl=_DANGLING_ONLY
    )
    assert (by_name, bulk) == (0, 1)
    assert _net_check(stdout) == (size - 1, size, size - 2, size - 1)


def test_name_mapped_spef_names_correlate_against_known_nets(tmp_path):
    """Issue #11351: both count pairs and the missing-net sample, checked
    against known matched and unmatched names recovered from a normalized
    ``*NAME_MAP`` SPEF -- a flat name, a literal bus name, a hierarchical
    name, a linked net the SPEF names but the design-side eligibility test
    excludes (driver-only), a SPEF-only name and a design-only name."""
    spef_path = tmp_path / "top.spef"
    spef_path.write_text(
        '*SPEF "IEEE 1481-1998"\n*DESIGN "top"\n*DIVIDER /\n*DELIMITER :\n*NAME_MAP\n'
        "*1 clk\n*2 u_sub\\/n1\n*3 bus\\[3\\]\n*4 dangling\n*PORTS\n"
        "*D_NET *1 0.01\n*END\n*D_NET *2 0.02\n*END\n*D_NET *3 0.03\n*END\n"
        "*D_NET *4 0.04\n*END\n*D_NET spef_only 0.05\n*END\n",
        encoding="utf-8",
    )
    spef = sta._spef_net_names(str(spef_path))
    assert spef == ["bus[3]", "clk", "dangling", "spef_only", "u_sub/n1"]
    nets = ["clk", "bus[3]", "u_sub/n1", "dangling", "design_only"]
    stdout, by_name, bulk = _run_correlation(
        tmp_path, nets, spef, extra_tcl=_DANGLING_ONLY
    )
    assert (by_name, bulk) == (0, 1)
    assert _net_check(stdout) == (4, 5, 3, 4)
    run = sta.OpenRoadResult(
        returncode=0,
        stdout="\n".join(
            [
                stdout,
                _delay_blocks(_UNANNOTATED_PATH, _ANNOTATED_PATH),
                _listed_stdout([], [], []),
            ]
        ),
        stderr="",
        engine_log=None,
    )
    block = sta._spef_annotation_block(run, spef)
    assert (block["nets_annotated"], block["nets_total"]) == (4, 5)
    assert (block["design_nets_annotated"], block["design_nets_total"]) == (3, 4)
    assert block["design_nets_missing_sample"] == ["design_only"]
    assert block["annotation_complete"] is False


@pytest.mark.parametrize(
    "names",
    [
        ["clk"],
        ["bus[3]"],
        ["u_sub/n1"],
        ["u_sub/bus[3]"],
        ["clk", "bus[3]", "u_sub/n1", "u_sub/bus[3]"],
    ],
)
def test_bulk_enumeration_resolves_names_like_per_name_lookup(tmp_path, names):
    """Issue #11351: one bulk enumeration keyed by ``get_full_name`` must
    find exactly the SPEF names a per-name lookup finds, for flat, bus and
    hierarchical spellings. The per-name reference is computed in the same
    interpreter, over the same net table, before the generated block runs."""
    spef = [*names, "spef_only"]
    reference = (
        "set klt_by_name 0\n"
        "foreach klt_spef_net [list " + tcl_net_list(spef) + "] {\n"
        "    if {[llength [get_nets -quiet $klt_spef_net]] > 0} {\n"
        "        incr klt_by_name\n"
        "    }\n"
        "}\n"
        'puts "REFERENCE $klt_by_name"\n'
    )
    stdout, _by_name, bulk = _run_correlation(
        tmp_path,
        [*names, "design_only"],
        spef,
        extra_tcl=_DANGLING_ONLY + reference,
    )
    assert bulk == 1
    by_name = int(stdout.splitlines()[0].split()[1])
    assert by_name == len(names)
    assert _net_check(stdout) == (by_name, len(spef), by_name, len(spef))


def test_in_flow_loop_splices_the_shared_exemption():
    """Issue #7267: the in-flow design-side loop splices the same
    ``SPEF_SKIP_EXEMPT_NET`` fragment standalone ``klt sta`` uses, defined
    once in ``_sta_request_diag`` -- not a second hand-maintained copy. The
    fragment initializes its own counter (issue #11618), so the in-flow script
    carries no preamble for it."""
    lines = pnr_sta._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=["_019_"],
    )
    at = lines.index("foreach klt_design_net [get_nets -quiet *] {")
    assert "set klt_design_exempt" not in lines[:at]
    assert "info exists klt_design_exempt" in SPEF_SKIP_EXEMPT_NET[-4]
    end = at + 1 + len(SPEF_SKIP_EXEMPT_NET)
    assert lines[at + 1 : end] == list(SPEF_SKIP_EXEMPT_NET)
    assert lines[end] == "    incr klt_design_total"


def test_standalone_loop_caches_every_linked_net_before_the_shared_skip():
    """The standalone ``klt sta`` loop splices the same
    ``SPEF_SKIP_EXEMPT_NET`` fragment, but only after every linked net's
    ``get_full_name`` has entered the cache the SPEF-side count reads, so an
    exempt net the SPEF names still counts there (issue #11351). No
    per-name ``get_nets`` search remains in the generated block."""
    lines = sta._spef_net_check_lines(["a"])
    at = lines.index("foreach klt_design_net [get_nets -quiet *] {")
    assert "set klt_design_exempt 0" in lines[:at]
    assert lines[at + 1 : at + 3] == [
        "    set klt_design_name [get_full_name $klt_design_net]",
        "    set klt_design_have($klt_design_name) 1",
    ]
    end = at + 3 + len(SPEF_SKIP_EXEMPT_NET)
    assert lines[at + 3 : end] == list(SPEF_SKIP_EXEMPT_NET)
    assert lines[end] == "    incr klt_design_total"
    assert not any("get_nets -quiet $klt_spef_net" in line for line in lines)
    assert sum("get_nets -quiet *" in line for line in lines) == 1
    spef_count = lines.index("set klt_spef_annotated 0")
    assert lines[spef_count - 1] == "}"
    assert (
        lines[spef_count + 2]
        == "    if {[info exists klt_design_have($klt_spef_net)]} {"
    )


@pytest.mark.parametrize(
    ("nets", "spef", "counts", "complete"),
    [
        # The #7267 shape: a dangling driver-only net the SPEF omits no
        # longer holds the in-flow verdict at false.
        (["loaded", "dangling"], ["loaded"], (1, 1), True),
        # Driver-only nets leave both design-side counters, named or not.
        (["loaded", "u/bus[0]"], ["loaded", "u/bus[0]"], (1, 1), True),
        (["loaded", "empty"], ["loaded"], (1, 1), True),
        (["empty"], [], (0, 0), False),
        (["physical_only", "unknown_db"], [], (0, 2), False),
        (["empty_port", "empty_unknown_ports"], [], (0, 2), False),
        (["loaded", "missed"], ["loaded"], (1, 2), False),
        (["loaded", "port_net"], ["loaded"], (1, 2), False),
        (["u/bus[0]"], ["u/bus[0]"], (0, 0), False),
        # Issue #11618, in-flow: an omitted supply or loadless input no
        # longer holds the in-flow verdict at false, and a supply-like name
        # on a signal, or the input once it has a sink, still does.
        (["loaded", "vdd_supply"], ["loaded"], (1, 1), True),
        (["loaded", "vss_ground"], ["loaded"], (1, 1), True),
        (["loaded", "unused_port"], ["loaded"], (1, 1), True),
        (["loaded", "VDD"], ["loaded"], (1, 2), False),
        (["loaded", "connected_port"], ["loaded"], (1, 2), False),
        (
            [
                "loaded",
                "unknown_pins",
                "unknown_dir",
                "unknown_ports",
                "sink_only",
                "empty",
            ],
            ["loaded"],
            (1, 5),
            False,
        ),
    ],
)
def test_in_flow_design_counts_skip_driver_only(tmp_path, nets, spef, counts, complete):
    """Issue #7267: the in-flow P&R timing report's own design-side
    correlation lines -- sliced out of ``_spef_sta_script_lines`` (the
    stubs define none of the surrounding OpenSTA session's commands) -- run
    under the same connectivity stubs as the standalone check above, then
    parsed with the markers and verdict rule ``_post_route_spef_metrics``
    itself uses."""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    lines = pnr_sta._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=spef,
    )
    start = next(
        i for i, line in enumerate(lines) if line.startswith("set klt_spef_nets ")
    )
    stop = lines.index(f'puts "{_SPEF_NET_CHECK_END}"')
    script = tmp_path / "in_flow_correlate.tcl"
    script.write_text(
        _TCL
        + "\nset nets {"
        + " ".join(nets)
        + "}\n"
        + "\n".join(lines[start : stop + 1])
    )
    output = subprocess.run(
        [tclsh, str(script)], text=True, capture_output=True, check=True
    )
    parsed = count_spef_nets_annotated(
        output.stdout,
        begin=_SPEF_NET_CHECK_BEGIN,
        end=_SPEF_NET_CHECK_END,
        pattern=_SPEF_NET_CHECK_RE,
    )
    assert parsed is not None
    nets_annotated, nets_total, design_annotated, design_total = parsed
    assert (design_annotated, design_total) == counts
    assert (nets_annotated, nets_total) == (len(spef), len(spef))
    assert (design_total > 0 and design_annotated == design_total) is complete


def test_discarded_net_count_uses_full_reader_output_and_excludes_instances():
    warnings = ["[WARNING STA-1650] file.spef line 2, net bus[1] not found."] * 6
    stdout = "\n".join([sta._SPEF_READ_BEGIN, *warnings, sta._SPEF_READ_END])
    stderr = (
        "[WARNING STA-1648] file.spef line 3, instance gate:A not found.\n"
        "[WARNING STA-1650] file.spef line 4, net mod|bus[2] not found."
    )
    run = sta.OpenRoadResult(
        returncode=0, stdout=stdout, stderr=stderr, engine_log=None
    )
    block = sta._spef_annotation_block(run, ["bus[1]"])
    assert block["reader_warning_count"] == 8
    assert block["reader_warning_sample"] == warnings[:5]
    assert "2 distinct unresolved net name(s)" in block["annotation_warning"]
    assert "design_nets_annotated counts name matches" in block["annotation_warning"]
    assert block["annotation_complete"] is False
