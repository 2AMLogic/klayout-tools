"""Issue #11618: supply nets and loadless input ports are exempt connectivity,
not SPEF coverage shortfalls.

Executable-Tcl coverage of the shared design-side exemption, report-level
assertions on the post-``read_spef`` driver split, and the issue's three-net,
one-flop fixture on the live engine. The stubs and correlation helpers are
shared with ``test_post_route_sta_spef_design_nets``.
"""

import shutil
import subprocess

import pytest

from helpers.sta_exempt_fixture import write_fixture as _fixture
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools import post_route_sta as sta
from klayout_tools._sta_driver_evidence import (
    DRIVER_SAMPLE_LIMIT,
    SPEF_LOADLESS_INPUT_LINES,
    SPEF_LOADLESS_INPUTS_BEGIN,
    SPEF_LOADLESS_INPUTS_END,
    parse_loadless_inputs,
)
from klayout_tools._sta_request_diag import (
    SPEF_EXEMPT_NETS_BEGIN,
    SPEF_EXEMPT_NETS_END,
    SPEF_SKIP_EXEMPT_NET,
    parse_spef_exempt_net_count,
)
from test_post_route_sta import (
    _ANNOTATED_PATH,
    _LIVE_ONLY,
    _UNANNOTATED_PATH,
    _annotation_from,
    _delay_blocks,
    _listed_stdout,
    _parasitic_block,
    _with_driver_nets,
    run_sta,
)
from test_post_route_sta_spef_design_nets import _net_check, _run_correlation

# -- Post-read_spef driver split -------------------------------------------- #


def _loadless_stdout(ports):
    """The loadless-input evidence block listing ``ports``."""
    return "\n".join(
        [
            SPEF_LOADLESS_INPUTS_BEGIN,
            *[f"KLT_LOADLESS_INPUT {port}" for port in ports],
            SPEF_LOADLESS_INPUTS_END,
        ]
    )


def _listed(unannotated, partial, floating, loadless):
    """``_listed_stdout`` plus the loadless-input block (``None`` omits it)."""
    stdout = _listed_stdout(unannotated, partial, floating)
    return stdout if loadless is None else stdout + "\n" + _loadless_stdout(loadless)


def test_loadless_input_port_does_not_gate_annotation_complete():
    """The reported case: a top-level input with no loads is OpenSTA's one
    unannotated driver, yet nothing on its net needs parasitics. The raw
    count stays visible, the exemption is counted beside the floating one,
    and the completeness verdict no longer refuses."""
    block = _annotation_from(_listed(["unused"], [], [], ["unused"]))

    assert block["annotation_complete"] is True
    assert block["annotation_warning"] is None
    assert block["unannotated_driver_count"] == 1
    assert block["floating_driver_count"] == 0
    assert block["loadless_input_driver_count"] == 1
    assert block["loadless_input_driver_sample"] == ["unused"]
    assert block["unannotated_driver_sample"] == []
    assert block["unannotated_driver_detail"] == []


def test_loadless_input_without_its_evidence_keeps_the_raw_driver_gating():
    """No loadless-input block (a listing that cannot substantiate the
    exemption): the raw driver keeps gating exactly as before, and the new
    fields are null rather than a reassuring zero."""
    block = _annotation_from(_listed(["unused"], [], [], None))

    assert block["annotation_complete"] is False
    assert block["unannotated_driver_count"] == 1
    assert block["loadless_input_driver_count"] is None
    assert block["loadless_input_driver_sample"] is None
    assert block["unannotated_driver_sample"] == ["unused"]
    assert block["unannotated_driver_detail"] == [
        {"pin": "unused", "net_status": None, "net": None}
    ]
    assert "(first: unused)" in block["annotation_warning"]
    assert "net_with_other_pins" not in block["annotation_warning"]


def test_failed_terminal_lookup_reports_unknown_connectivity(tmp_path):
    """The evidence Tcl itself, with `getITermCount` unavailable: the port is
    not exempted, so it gates, and since no query established another pin on
    its net the detail and warning claim none."""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "loadless.tcl"
    script.write_text(
        "\n".join(
            [
                "namespace eval sta {}",
                "proc sta::is_object {obj} {return 1}",
                "proc sta::sta_to_db_net {net} {return dbnet}",
                'proc dbnet {method} {error "no such method"}',
                "proc get_nets {args} {return unused}",
                "proc get_ports {args} {return unused}",
                "proc get_pins {args} {return {}}",
                "proc get_property {obj prop} {return input}",
                "proc get_full_name {obj} {return $obj}",
                *SPEF_LOADLESS_INPUT_LINES,
            ]
        )
    )
    output = subprocess.run(
        [tclsh, str(script)], text=True, capture_output=True, check=True
    )
    assert parse_loadless_inputs(output.stdout) == []

    stdout = _with_driver_nets(_listed_stdout(["unused"], [], []), [])
    block = _annotation_from(stdout + "\n" + output.stdout)

    assert block["annotation_complete"] is False
    assert block["unannotated_driver_count"] == 1
    assert block["unannotated_driver_detail"] == [
        {"pin": "unused", "net_status": None, "net": None}
    ]
    assert "net_with_other_pins" not in block["annotation_warning"]


def test_instance_driver_without_the_driver_net_block_is_unknown():
    block = _annotation_from(_listed_stdout(["u2/X"], [], []))

    assert block["unannotated_driver_detail"] == [
        {"pin": "u2/X", "net_status": None, "net": None}
    ]
    assert "(first: u2/X)" in block["annotation_warning"]


def test_loadless_input_exemption_rests_on_a_trustworthy_pin_listing():
    """A short pin listing cannot attribute the raw count to the loadless
    port, so the raw count keeps gating."""
    block = _annotation_from(
        _parasitic_block("Found 2 unannotated drivers.\n unused")
        + "\n"
        + _loadless_stdout(["unused"])
    )

    assert block["annotation_complete"] is False
    assert block["loadless_input_driver_count"] is None
    assert block["loadless_input_driver_sample"] is None
    assert "2 driver(s)" in block["annotation_warning"]


def test_loadless_input_beside_a_timed_driver_still_gates():
    """A mixed design: the exempt port leaves the verdict and the warning to
    the genuinely uncovered driver, which is the only one in the gating
    sample and detail."""
    stdout = _listed(["unused", "u2/X"], [], [], ["unused"]) + "\n".join(
        [
            "\n",
            sta._DRIVER_NETS_BEGIN,
            "KLT_DRIVER_NET u2/X 1 dangling_n",
            sta._DRIVER_NETS_END,
        ]
    )
    block = _annotation_from(stdout)

    assert block["annotation_complete"] is False
    assert block["unannotated_driver_count"] == 2
    assert block["loadless_input_driver_count"] == 1
    assert block["unannotated_driver_sample"] == ["u2/X"]
    assert block["unannotated_driver_detail"] == [
        {"pin": "u2/X", "net_status": "single_pin_net", "net": "dangling_n"}
    ]
    assert "u2/X" in block["annotation_warning"]
    assert "unused" not in block["annotation_warning"]


def test_loadless_input_evidence_does_not_stand_in_for_floating_evidence():
    """Each exemption rests on its own block: with the floating block absent
    a known loadless port is still exempted, but a floating dummy load is
    not -- the raw count less only the substantiated exemption gates."""
    block = _annotation_from(_listed(["unused", "dum1/X"], [], None, ["unused"]))

    assert block["annotation_complete"] is False
    assert block["floating_driver_count"] is None
    assert block["floating_driver_sample"] is None
    assert block["loadless_input_driver_count"] == 1
    assert block["unannotated_driver_sample"] == ["dum1/X"]
    assert "1 driver(s)" in block["annotation_warning"]


def test_loadless_input_sample_is_capped_like_the_other_driver_samples():
    ports = [f"unused_in[{i}]" for i in range(DRIVER_SAMPLE_LIMIT + 5)]
    block = _annotation_from(_listed(ports, [], [], ports))

    assert block["loadless_input_driver_count"] == len(ports)
    assert block["loadless_input_driver_sample"] == ports[:DRIVER_SAMPLE_LIMIT]
    assert block["annotation_complete"] is True


def test_loadless_input_predicate_walks_nets_and_guards_null_ports():
    """The evidence loop measures net-first (OpenSTA has no port-to-net
    query), applies the design-side predicate (one real input port, no
    instance pin, no OpenDB instance terminal), and never calls
    `get_property` on the NULL a supply pin yields -- the object test
    precedes it in the same short-circuit condition. Measured on OpenROAD
    26Q3: `getTermCount` counts the port's own terminal, `getITermCount`
    does not."""
    tcl = "\n".join(SPEF_LOADLESS_INPUT_LINES)
    assert tcl.startswith(f'puts "{SPEF_LOADLESS_INPUTS_BEGIN}"')
    assert tcl.endswith(f'puts "{SPEF_LOADLESS_INPUTS_END}"')

    assert "foreach klt_net [get_nets -quiet *]" in tcl
    assert "get_nets -quiet -of_objects $klt_port" not in tcl
    guard = tcl.index("sta::is_object $klt_port")
    assert guard < tcl.index("get_property $klt_port direction")
    assert tcl.index("[llength $klt_ports] == 1") < guard
    assert "[llength [get_pins -quiet -of_objects $klt_net]] == 0" in tcl
    assert "getITermCount" in tcl
    assert "getTermCount" not in tcl
    assert tcl.count("catch {") == 1
    emitted = "\n".join(sta._parasitic_annotation_lines())
    assert emitted.index(sta._DRIVER_NETS_END) < emitted.index(
        SPEF_LOADLESS_INPUTS_BEGIN
    )


def test_parse_loadless_inputs_absent_block_is_none():
    assert parse_loadless_inputs("nothing") is None
    assert parse_loadless_inputs(_loadless_stdout(["a", "b"])) == ["a", "b"]
    assert parse_loadless_inputs(_loadless_stdout([])) == []


def test_unlisted_unannotated_drivers_leave_the_loadless_split_unknown():
    """A build without `-report_unannotated` prints only the counts: the raw
    count keeps gating and the loadless fields degrade to null."""
    block = _annotation_from(
        _parasitic_block(
            "Found 2 unannotated drivers.\nFound 0 partially unannotated drivers."
        )
        + "\n"
        + _loadless_stdout([])
    )

    assert block["annotation_complete"] is False
    assert block["unannotated_driver_detail"] is None
    assert block["loadless_input_driver_count"] is None
    assert block["loadless_input_driver_sample"] is None


# -- Design-side exemption: the issue's matrix under executable Tcl ----------- #

_LOADLESS_MATRIX = [
    # An omitted POWER or GROUND net, special or typed through a regular
    # net, leaves the design-side pair; the raw count stays derivable.
    (["loaded", "vdd_supply"], ["loaded"], (1, 1), 1, []),
    (["loaded", "vss_ground"], ["loaded"], (1, 1), 1, []),
    (["loaded", "vss_typed_port"], ["loaded"], (1, 1), 1, []),
    # An omitted loadless input: one input port, no instance terminal.
    (["loaded", "unused_port"], ["loaded"], (1, 1), 1, []),
    # A supply-like name on an ordinary signal stays ordinary.
    (["loaded", "VDD"], ["loaded"], (1, 2), 0, ["VDD"]),
    # The same input once it has an instance sink, or once OpenDB holds a
    # terminal OpenSTA omits, is a connected signal and must fail.
    (["loaded", "connected_port"], ["loaded"], (1, 2), 0, ["connected_port"]),
    (["loaded", "physical_load_port"], ["loaded"], (1, 2), 0, ["physical_load_port"]),
    # An input-to-output feedthrough (two ports) and an INOUT port are not
    # demonstrably loadless inputs; a lone output port has no driver to exempt.
    (["loaded", "feed_port"], ["loaded"], (1, 2), 0, ["feed_port"]),
    (["loaded", "inout_port"], ["loaded"], (1, 2), 0, ["inout_port"]),
    (["loaded", "solo_output_port"], ["loaded"], (1, 2), 0, ["solo_output_port"]),
    # A NULL port on a signal net is ambiguous, not a loadless input:
    # `get_property` would call it an input if the guard were missing.
    (["loaded", "null_port_signal"], ["loaded"], (1, 2), 0, ["null_port_signal"]),
    # The issue's mixed fixture: an exempt net beside a real omission still
    # fails and names only the real omission.
    (
        ["loaded", "unused_port", "connected_port"],
        ["loaded"],
        (1, 2),
        1,
        ["connected_port"],
    ),
    (
        ["loaded", "vdd_supply", "vss_ground", "unused_port"],
        ["loaded", "unused_port"],
        (1, 1),
        3,
        [],
    ),
]


@pytest.mark.parametrize(
    ("nets", "spef", "counts", "exempt", "missing"), _LOADLESS_MATRIX
)
def test_exempt_nets_leave_the_design_side_pair(
    tmp_path, nets, spef, counts, exempt, missing
):
    stdout, by_name, bulk = _run_correlation(tmp_path, nets, spef)
    assert (by_name, bulk) == (0, 1)
    assert _net_check(stdout)[:2] == (len(spef), len(spef))
    run = sta.OpenRoadResult(
        returncode=0,
        stdout="\n".join(
            [
                stdout,
                _delay_blocks(_UNANNOTATED_PATH, _ANNOTATED_PATH),
                _listed([], [], [], []),
            ]
        ),
        stderr="",
        engine_log=None,
    )
    block = sta._spef_annotation_block(run, spef)

    assert (block["design_nets_annotated"], block["design_nets_total"]) == counts
    assert block["design_nets_exempt"] == exempt
    assert block["design_nets_missing_sample"] == missing
    complete = counts[0] == counts[1]
    assert block["annotation_complete"] is complete
    assert (block["annotation_warning"] is None) is complete


def test_exempt_count_block_closes_the_generated_correlation_lines():
    lines = sta._spef_net_check_lines(["a"])
    assert lines[-4:] == [
        f'puts "{sta._SPEF_MISSING_NETS_END}"',
        f'puts "{SPEF_EXEMPT_NETS_BEGIN}"',
        'puts "$klt_design_exempt"',
        f'puts "{SPEF_EXEMPT_NETS_END}"',
    ]
    assert (
        parse_spef_exempt_net_count(
            "\n".join([SPEF_EXEMPT_NETS_BEGIN, "3", SPEF_EXEMPT_NETS_END])
        )
        == 3
    )
    assert parse_spef_exempt_net_count("no block") is None


def test_shared_exemption_initializes_its_own_counter():
    """The fragment spliced by both flows increments ``klt_design_exempt``
    after creating it on first use, so neither consumer needs a preamble and
    an exempt net on an older in-flow script cannot abort it."""
    (guard, incr) = SPEF_SKIP_EXEMPT_NET[-4:-2]
    assert (
        guard
        == "        if {![info exists klt_design_exempt]} {set klt_design_exempt 0}"
    )
    assert incr == "        incr klt_design_exempt"
    in_flow = pnr_sta._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=["_019_"],
    )
    at = in_flow.index("foreach klt_design_net [get_nets -quiet *] {")
    assert in_flow[at + 1 : at + 1 + len(SPEF_SKIP_EXEMPT_NET)] == list(
        SPEF_SKIP_EXEMPT_NET
    )
    assert in_flow[at + 1 + len(SPEF_SKIP_EXEMPT_NET)] == "    incr klt_design_total"


# -- The issue's fixture on the live engine ---------------------------------- #


@_LIVE_ONLY
def test_live_engine_omitted_supply_or_loadless_input_is_complete(tmp_path):
    """A SPEF covering clock, D and Q of a one-flop design is complete with
    an omitted POWER or GROUND net -- special or typed through a regular
    net -- or an omitted loadless input port, each added independently to the
    baseline. The loadless port stays visible as OpenSTA's one raw
    unannotated driver, named in its own exempt sample. Measured on OpenROAD
    26Q3: every variant reports the baseline's setup and hold slack, since
    the omitted nets carry no timing."""
    baseline = run_sta(_fixture(tmp_path, "base"), pdk_variant="sky130A")
    for variant in ("unused", "supply", "ground", "typed_ground"):
        report = run_sta(_fixture(tmp_path, variant), pdk_variant="sky130A")
        annotation = report["spef_annotation"]

        assert (
            annotation["design_nets_annotated"],
            annotation["design_nets_total"],
        ) == (3, 3), variant
        assert annotation["design_nets_exempt"] == 1, variant
        assert annotation["design_nets_missing_sample"] == []
        assert annotation["reader_warning_count"] == 0
        assert annotation["delay_changed"] is True
        assert annotation["annotation_complete"] is True, variant
        assert annotation["annotation_warning"] is None, variant
        loadless = variant == "unused"
        assert annotation["unannotated_driver_count"] == (1 if loadless else 0)
        assert annotation["loadless_input_driver_count"] == (1 if loadless else 0)
        assert annotation["loadless_input_driver_sample"] == (
            ["unused"] if loadless else []
        )
        assert annotation["unannotated_driver_sample"] == []
        assert annotation["floating_driver_count"] == 0
        assert (
            report["worst_slack_ns"],
            report["worst_hold_slack_ns"],
        ) == (baseline["worst_slack_ns"], baseline["worst_hold_slack_ns"]), variant

    annotation = baseline["spef_annotation"]
    assert annotation["design_nets_exempt"] == 0
    assert annotation["annotation_complete"] is True
    assert annotation["loadless_input_driver_count"] == 0


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("variant", "missing", "exempt", "raw_drivers"),
    [
        ("connected", "conn", 0, 1),
        ("supply_named_signal", "VDD", 0, 1),
        ("feedthrough", "feed", 0, 1),
        ("mixed", "conn", 2, 2),
    ],
)
def test_live_engine_omitted_connected_signal_still_fails(
    tmp_path, variant, missing, exempt, raw_drivers
):
    """The same input once it drives an instance load, a signal that merely
    carries a supply-like name, and an input-to-output feedthrough are
    uncovered interconnect: each fails and names the omission. The mixed
    fixture (an exempt supply and a loadless input beside the omission) still
    fails, and its gating sample holds only the connected driver."""
    annotation = run_sta(_fixture(tmp_path, variant), pdk_variant="sky130A")[
        "spef_annotation"
    ]

    assert (annotation["design_nets_annotated"], annotation["design_nets_total"]) == (
        3,
        4,
    )
    assert annotation["design_nets_exempt"] == exempt
    assert annotation["design_nets_missing_sample"] == [missing]
    assert annotation["unannotated_driver_count"] == raw_drivers
    assert annotation["unannotated_driver_sample"] == [missing]
    assert [d["pin"] for d in annotation["unannotated_driver_detail"]] == [missing]
    assert annotation["loadless_input_driver_sample"] == (
        ["unused"] if variant == "mixed" else []
    )
    assert annotation["annotation_complete"] is False
    assert "only 3 of 4 nets" in annotation["annotation_warning"]
    assert "1 driver(s)" in annotation["annotation_warning"]
