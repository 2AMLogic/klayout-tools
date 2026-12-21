"""Tests for the routing completeness block and its abutment rule (issue
#10154): a multi-terminal signal net without a routed wire is connected only
when its terminals form one group through same-layer pin contact.

The ``KLT_WIRELESS_*`` pin-shape records are controlled fixtures: no router
runs in the offline tests, so nothing can close the gap of an open net. The
``needs_openroad`` tests at the end run the production Tcl in ``openroad``.
"""

import re
import shutil
import subprocess

import pytest

from klayout_tools import place_and_route
from klayout_tools import place_and_route_reports as reports
from klayout_tools.place_and_route_completeness import (
    ABUTTED_NETS_TOP_N,
    ROUTING_COMPLETENESS_BEGIN,
    ROUTING_COMPLETENESS_END,
    parse_routing_completeness,
    routing_completeness_lines,
)
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_congestion import (
    _GRT_SPARSE,
    _ITER_METRICS,
    _wrap_route_stdout,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _completeness(nets, *, unavailable=None):
    """Marker block naming each wireless net -- ``(name, terminals)`` with
    terminals ``[(id, [(layer, x1, y1, x2, y2), ...]), ...]`` -- the way
    :func:`routing_completeness_lines` prints it. Every net counts as
    a multi-terminal signal net without a routed wire."""
    lines = [ROUTING_COMPLETENESS_BEGIN]
    for net_id, (name, terminals) in enumerate(nets, 1):
        lines.append(f"KLT_WIRELESS_NET {net_id} {name}")
        for term, shapes in terminals:
            record = " ".join(f"{s[0]} {s[1]} {s[2]} {s[3]} {s[4]}" for s in shapes)
            lines.append(f"KLT_WIRELESS_TERMINAL {net_id} {term} {record}")
    if unavailable is not None:
        lines.append(f"KLT_PIN_SHAPES_UNAVAILABLE {unavailable}")
    lines.append(
        f"KLT_ROUTING_COMPLETENESS signal_nets={len(nets)} unrouted={len(nets)}"
    )
    lines.append(ROUTING_COMPLETENESS_END)
    return "\n".join(lines)


# Placed pin shapes of two terminals that meet by a shared edge, in dbu.
_EDGE_A = ("met1", 0, 100, 200, 200)
_EDGE_B = ("met1", 200, 100, 400, 200)
_FAR = ("met1", 5000, 100, 5200, 200)

# ``(terminals, abutted)`` -- whether the wireless net's terminals form one
# group through same-layer pin contact. Controlled shapes: no router runs,
# so nothing can close a gap during the test.
_PIN_CONTACT_CASES = {
    "shared_edge": ([("I1", [_EDGE_A]), ("I2", [_EDGE_B])], True),
    "overlap": ([("I1", [_EDGE_A]), ("I2", [("met1", 100, 100, 300, 200)])], True),
    "instance_and_port": ([("I1", [_EDGE_A]), ("B1", [_EDGE_B])], True),
    "second_shape_makes_contact": (
        [
            ("I1", [_EDGE_A, ("met2", 50, 100, 150, 200)]),
            ("I2", [("met2", 150, 100, 250, 200)]),
        ],
        True,
    ),
    "chained_third_terminal": (
        [("I1", [_EDGE_A]), ("I2", [_EDGE_B]), ("I3", [("met1", 400, 100, 600, 200)])],
        True,
    ),
    "gap": ([("I1", [_EDGE_A]), ("I2", [("met1", 201, 100, 400, 200)])], False),
    "projection_across_layers": (
        [("I1", [_EDGE_A]), ("I2", [("met2", 200, 100, 400, 200)])],
        False,
    ),
    "isolated_third_terminal": (
        [("I1", [_EDGE_A]), ("I2", [_EDGE_B]), ("I3", [_FAR])],
        False,
    ),
    "terminal_without_shapes": (
        [("I1", [_EDGE_A]), ("I2", [_EDGE_B]), ("I3", [])],
        False,
    ),
    "corner_only": ([("I1", [_EDGE_A]), ("I2", [("met1", 200, 200, 400, 400)])], False),
    # The net line alone, no terminal lines: zero groups is not one group.
    "net_without_terminal_lines": ([], False),
    # Only the second shape of the second terminal touches the first one.
    "later_shape_of_second_terminal": (
        [("I1", [_EDGE_A]), ("I2", [_FAR, _EDGE_B])],
        True,
    ),
    # I1 and I2 meet only through I3, listed last: the merge must join the
    # two groups' roots, not just re-point I3.
    "bridge_terminal_listed_last": (
        [
            ("I1", [_EDGE_A]),
            ("I2", [("met1", 400, 100, 600, 200)]),
            ("I3", [_EDGE_B]),
        ],
        True,
    ),
    # A shape without area holds no metal, even lying on the other's edge.
    "zero_width_shape_on_edge": (
        [("I1", [("met1", 0, 0, 100, 50)]), ("I2", [("met1", 100, 0, 100, 50)])],
        False,
    ),
    "zero_height_shape_inside": (
        [("I1", [_EDGE_A]), ("I2", [("met1", 50, 150, 300, 150)])],
        False,
    ),
    "zero_area_point_on_edge": (
        [("I1", [_EDGE_A]), ("I2", [("met1", 200, 150, 200, 150)])],
        False,
    ),
}


@pytest.mark.parametrize(
    "terminals,abutted",
    list(_PIN_CONTACT_CASES.values()),
    ids=_PIN_CONTACT_CASES.keys(),
)
def test_wireless_net_is_abutted_only_through_same_layer_pin_contact(
    terminals, abutted
):
    result = parse_routing_completeness(_completeness([("n1", terminals)]))
    assert result["signal_net_count"] == 1
    assert result["abutted_net_count"] == int(abutted)
    assert result["abutted_nets"] == (["n1"] if abutted else [])
    assert result["unrouted_net_count"] == int(not abutted)


def test_abutted_nets_are_named_in_engine_order_up_to_the_cap():
    nets = [(f"n{i}", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])]) for i in range(25)]
    result = parse_routing_completeness(_completeness(nets))
    assert result["abutted_net_count"] == 25
    assert result["abutted_nets"] == [f"n{i}" for i in range(ABUTTED_NETS_TOP_N)]
    assert result["unrouted_net_count"] == 0


def test_mixed_block_splits_abutted_from_unrouted_nets():
    nets = [
        ("good", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])]),
        ("gap", [("I1", [_EDGE_A]), ("I2", [("met1", 201, 100, 400, 200)])]),
    ]
    result = parse_routing_completeness(_completeness(nets))
    assert result == {
        "signal_net_count": 2,
        "unrouted_net_count": 1,
        "abutted_net_count": 1,
        "abutted_nets": ["good"],
        "abutment_reason": None,
    }


def test_unreadable_pin_shapes_leave_the_measurement_unavailable():
    result = parse_routing_completeness(
        _completeness(
            [("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])],
            unavailable='invalid command name "getMPins"',
        )
    )
    assert result == {
        "signal_net_count": 1,
        "unrouted_net_count": 1,
        "abutted_net_count": None,
        "abutted_nets": None,
        "abutment_reason": (
            'OpenROAD could not read placed pin shapes: invalid command name "getMPins"'
        ),
    }
    malformed = _completeness([("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])]).replace(
        "met1 200 100 400 200", "met1 200 100 400"
    )
    result = parse_routing_completeness(malformed)
    assert result["unrouted_net_count"] == 1
    assert result["abutted_net_count"] is None
    assert "malformed" in result["abutment_reason"]
    for corrupt in ("met1 200 100 400", "met1 200 100 400 near"):
        malformed = _completeness(
            [("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])]
        ).replace("met1 200 100 400 200", corrupt)
        result = parse_routing_completeness(malformed)
        assert result["abutted_net_count"] is None
        assert "malformed" in result["abutment_reason"]


def test_no_wireless_nets_needs_no_abutment_measurement():
    stdout = "\n".join(
        [
            ROUTING_COMPLETENESS_BEGIN,
            "KLT_ROUTING_COMPLETENESS signal_nets=486 unrouted=0",
            ROUTING_COMPLETENESS_END,
        ]
    )
    result = parse_routing_completeness(stdout)
    assert result["abutted_net_count"] == 0
    assert result["abutted_nets"] == []
    assert result["unrouted_net_count"] == 0


def test_build_congestion_names_unavailable_abutment_with_its_reason():
    block = reports.build_congestion(
        global_route=None,
        completeness=parse_routing_completeness(
            _completeness([("n1", [("I1", [_EDGE_A])])], unavailable="boom")
        ),
        placement=reports.parse_placement_routability(""),
        detailed=reports.detailed_route_convergence({}),
    )
    comp = block["completeness"]
    assert comp["abutted_net_count"] is None and comp["abutted_nets"] is None
    reason = "OpenROAD could not read placed pin shapes: boom"
    assert block["null_reasons"]["completeness.abutted_net_count"] == reason
    assert block["null_reasons"]["completeness.abutted_nets"] == reason


def test_build_congestion_reports_a_measured_abutment_count():
    block = reports.build_congestion(
        global_route=None,
        completeness=parse_routing_completeness(
            _completeness([("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])])
        ),
        placement=reports.parse_placement_routability(""),
        detailed=reports.detailed_route_convergence({}),
    )
    assert block["completeness"] == {
        "signal_net_count": 1,
        "unrouted_net_count": 0,
        "abutted_net_count": 1,
        "abutted_nets": ["n1"],
        "partially_routed_net_count": None,
    }
    assert "completeness.abutted_net_count" not in block["null_reasons"]
    assert "completeness.abutted_nets" not in block["null_reasons"]


def _route_wireless(tmp_path, monkeypatch, wireless: list) -> dict:
    """Route with each wireless net named with its terminals' shapes."""
    request = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _wrap_route_stdout(
        monkeypatch, _GRT_SPARSE + _completeness(wireless), _ITER_METRICS
    )
    return place_and_route.run_place_and_route(request)


_ABUTTING = [("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])]


def test_route_with_one_abutting_wireless_net_is_ok_at_both_levels(
    tmp_path, monkeypatch
):
    """Issue #10154: the only candidate has no wire but its pins share an
    edge, so the route passes and the net still counts as a signal net."""
    result = _route_wireless(tmp_path, monkeypatch, _ABUTTING)
    congestion = result["congestion"]
    assert congestion == result["stages"][-1]["congestion"]
    comp = congestion["completeness"]
    assert comp["signal_net_count"] == 1
    assert comp["unrouted_net_count"] == 0
    assert comp["abutted_net_count"] == 1
    assert comp["abutted_nets"] == ["n1"]
    assert "completeness.abutted_net_count" not in congestion["null_reasons"]
    assert result["status"] == "ok"


@pytest.mark.parametrize(
    "case",
    ["gap", "projection_across_layers", "isolated_third_terminal"],
)
def test_route_with_an_open_wireless_net_fails_at_both_levels(
    tmp_path, monkeypatch, case
):
    """Without a shared edge the wireless net is a genuine open: the route
    fails, with no abutted net counted."""
    terminals, _ = _PIN_CONTACT_CASES[case]
    result = _route_wireless(tmp_path, monkeypatch, [("n1", terminals)])
    congestion = result["congestion"]
    assert congestion == result["stages"][-1]["congestion"]
    assert congestion["completeness"]["signal_net_count"] == 1
    assert congestion["completeness"]["unrouted_net_count"] == 1
    assert congestion["completeness"]["abutted_net_count"] == 0
    assert result["status"] == "failed"


# --- Live OpenROAD coverage of the completeness block (issue #10154) ---------
# The tests above feed the parser controlled shape records. These run the
# production `routing_completeness_lines()` through `openroad` so a break in
# the OpenDB pin-shape reads or the instance transform fails here. They skip
# where the binary is absent (CI has no OpenROAD job).

needs_openroad = pytest.mark.skipif(
    shutil.which("openroad") is None, reason="OpenROAD is unavailable"
)

# `a.out` is a met1 bar reaching the macro's east edge; `b.in` starts on the
# west edge and also stacks a via and a met2 bar, so a pin's cut-layer shape
# must be ignored and a pin has more than one routing-layer shape.
_ABUT_LEF = """VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS DATABASE MICRONS 1000 ; END UNITS
SITE unit CLASS CORE ; SIZE 0.46 BY 2.72 ; END unit
LAYER met1 TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 0.34 ; WIDTH 0.14 ;
  OFFSET 0.17 ; END met1
LAYER via TYPE CUT ; END via
LAYER met2 TYPE ROUTING ; DIRECTION VERTICAL ; PITCH 0.46 ; WIDTH 0.14 ;
  OFFSET 0.23 ; END met2
MACRO a
  CLASS BLOCK ; FOREIGN a 0 0 ; ORIGIN 0 0 ; SIZE 4 BY 4 ;
  PIN out
    DIRECTION OUTPUT ; USE SIGNAL ;
    PORT LAYER met1 ; RECT 0.5 1.0 4.0 1.5 ; END
  END out
END a
MACRO b
  CLASS BLOCK ; FOREIGN b 0 0 ; ORIGIN 0 0 ; SIZE 4 BY 4 ;
  PIN in
    DIRECTION INPUT ; USE SIGNAL ;
    PORT LAYER met1 ; RECT 0.0 1.0 3.5 1.5 ; END
    PORT LAYER via ; RECT 1.0 1.1 1.2 1.3 ; END
    PORT LAYER met2 ; RECT 1.0 1.0 3.0 1.5 ; END
  END in
END b
END LIBRARY
"""

# n1: `a.out` meets `b.in` on met1. n2: a mirrored `b` (`FN`) meets the
# top-level pin `port_in`. n3: a 1.5 um gap. n4: a third terminal far away.
_ABUT_DEF = r"""VERSION 5.8 ;
DIVIDERCHAR "/" ; BUSBITCHARS "[]" ;
DESIGN top ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 40000 20000 ) ;
COMPONENTS 8 ;
- a0 a + PLACED ( 0 0 ) N ;
- b0 b + PLACED ( 4000 0 ) N ;
- b1 b + PLACED ( 12000 0 ) FN ;
- a1 a + PLACED ( 24500 0 ) N ;
- b2 b + PLACED ( 20000 0 ) N ;
- a3 a + PLACED ( 0 12000 ) N ;
- b3 b + PLACED ( 4000 12000 ) N ;
- b4 b + PLACED ( 20000 12000 ) N ;
END COMPONENTS
PINS 1 ;
- port_in + NET n2 + DIRECTION INPUT + USE SIGNAL
  + LAYER met1 ( 0 0 ) ( 2000 500 ) + PLACED ( 16000 1000 ) N ;
END PINS
NETS 4 ;
- n1 ( a0 out ) ( b0 in ) ;
- n2 ( b1 in ) ( PIN port_in ) ;
- n3 ( a1 out ) ( b2 in ) ;
- n4 ( a3 out ) ( b3 in ) ( b4 in ) ;
END NETS
END DESIGN
"""


def _run_completeness(tmp_path, lines) -> str:
    """The engine's stdout after ``lines`` on the fixture above."""
    (tmp_path / "abut.lef").write_text(_ABUT_LEF)
    (tmp_path / "abut.def").write_text(_ABUT_DEF)
    (tmp_path / "completeness.tcl").write_text(
        "\n".join(["read_lef abut.lef", "read_def abut.def", *lines]) + "\n"
    )
    run = subprocess.run(
        ["openroad", "-no_init", "-exit", "completeness.tcl"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
    )
    assert run.returncode == 0, run.stdout
    return run.stdout


def _block(stdout: str) -> str:
    begin, end = (
        stdout.index(ROUTING_COMPLETENESS_BEGIN),
        stdout.index(ROUTING_COMPLETENESS_END),
    )
    return stdout[begin:end]


@needs_openroad
def test_openroad_reports_placed_pin_shapes_for_wireless_nets(tmp_path):
    stdout = _run_completeness(tmp_path, routing_completeness_lines())
    block = _block(stdout)
    assert "KLT_PIN_SHAPES_UNAVAILABLE" not in block, block
    # The mirrored instance's pin is placed through its own transform; the
    # cut-layer shape never appears; the top-level pin is read as placed.
    mirrored = r"KLT_WIRELESS_TERMINAL \d+ I\d+ met1 12500 1000 16000 1500"
    assert re.search(mirrored + r" met2 13000 1000 15000 1500$", block, re.M), block
    assert re.search(
        r"KLT_WIRELESS_TERMINAL \d+ B\d+ met1 16000 1000 18000 1500$", block, re.M
    ), block
    assert " via " not in block
    assert parse_routing_completeness(stdout) == {
        "signal_net_count": 4,
        "unrouted_net_count": 2,
        "abutted_net_count": 2,
        "abutted_nets": ["n2", "n1"],
        "abutment_reason": None,
    }


@needs_openroad
def test_openroad_unreadable_pin_shapes_report_the_measurement_unavailable(tmp_path):
    """An engine whose OpenDB API differs must still finish the stage: the
    block says the shapes could not be read and every wireless net stays
    unrouted."""
    lines = [
        line.replace("getMPins", "getPins")  # not a method of dbMTerm
        for line in routing_completeness_lines()
    ]
    assert lines != routing_completeness_lines()
    stdout = _run_completeness(tmp_path, lines)
    result = parse_routing_completeness(stdout)
    assert result["signal_net_count"] == 4
    assert result["unrouted_net_count"] == 4
    assert result["abutted_net_count"] is None
    assert result["abutted_nets"] is None
    assert result["abutment_reason"].startswith(
        "OpenROAD could not read placed pin shapes: Invalid method"
    )
    assert "\n" not in result["abutment_reason"]
