"""What the fence audit (issue #11303) sees of a design's connectivity: every
terminal, top-level ports, escaped names and whole models only; then its Tcl
procs under ``tclsh`` with a fake OpenDB: what ``klt_fence_bind`` adds to a
fence's group after ``klt_fence_record``, and that the model
``klt_fence_dump`` writes reads back as the same answer."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from klayout_tools.place_and_route_fence_audit import (
    escaped_repeaters,
    fence_audit_lines,
    read_fence_audit,
)
from klayout_tools.place_and_route_request import _validate_instance_groups
from test_place_and_route_fence_audit import (
    LINKED,
    _cell,
    _design,
    _dump,
    _escaped,
    _fence,
)

_FENCE = _validate_instance_groups(
    [
        {
            "name": "tile",
            "instances": ["tile/*"],
            "region_um": [0, 0, 10, 10],
            "enforce_region": True,
        }
    ]
)[0]

_FAKE_DB = """\
namespace eval ord { proc get_db_block {} { return block } }
proc fake {name args} {
    set ::db($name) $args
    interp alias {} $name {} object $name
}
proc object {name method args} {
    if {$method eq "addInst"} {
        set inst [lindex $args 0]
        dict lappend ::db($name) getInsts $inst
        dict set ::db($inst) getGroup $name
        return
    }
    return [dict get $::db($name) $method]
}
"""

_MEMBER = "tile/g\\[0\\]"  # OpenDB's spelling of the linked `tile/g[0]`

#: ``(name, inserted, {pin: (io, net)})``; the linked ``tile/`` cells are
#: members. ``inserted`` cells appear only after the installation record.
_CELLS = [
    (_MEMBER, False, {"Q": ("OUTPUT", "q"), "Q_N": ("OUTPUT", "q_n")}),
    ("tile/nand", False, {"A": ("INPUT", "other"), "B": ("INPUT", "n_b")}),
    ("tile/load", False, {"A": ("INPUT", "n_shared")}),
    ("tile/load2", False, {"A": ("INPUT", "n_chain")}),
    ("tile/load3", False, {"A": ("INPUT", "n_bidir")}),
    ("macro", False, {"DQ": ("INOUT", "n_bidir")}),
    ("r_pin_b", True, {"A": ("INPUT", "in"), "X": ("OUTPUT", "n_b")}),
    ("r_second_q", True, {"A": ("INPUT", "q_n"), "X": ("OUTPUT", "n_far")}),
    # A member and an output port load these, directly or through a chain.
    ("r_port", True, {"A": ("INPUT", "in"), "X": ("OUTPUT", "n_shared")}),
    ("r_head", True, {"A": ("INPUT", "in"), "X": ("OUTPUT", "n_mid")}),
    ("r_tail", True, {"A": ("INPUT", "n_mid"), "X": ("OUTPUT", "n_chain")}),
    # A member and a macro's bidirectional pin outside the fence load this.
    ("r_bidir", True, {"A": ("INPUT", "in"), "X": ("OUTPUT", "n_bidir")}),
    # Two inputs and no connected output: not a repeater.
    ("two_inputs", True, {"A": ("INPUT", "q"), "B": ("INPUT", "q")}),
]
_PORTS = [
    ("in", "INPUT", "in"),
    ("out", "OUTPUT", "n_shared"),
    ("out2", "OUTPUT", "n_chain"),
]


def _fake_design() -> tuple[str, str]:
    """The fake OpenDB as the fences are installed (the linked cells), and
    the Tcl that then inserts the repairs' cells and connects every net."""
    lines = [_FAKE_DB]
    linked: list[str] = []
    insts: list[str] = []
    members: list[str] = []
    net_iterms: dict[str, list[str]] = {}
    for index, (name, inserted, pins) in enumerate(_CELLS):
        inst = f"i{index}"
        insts.append(inst)
        if not inserted:
            linked.append(inst)
        group = "NULL"
        if name.startswith("tile/"):
            members.append(inst)
            group = "klt_fence_0"
        iterms = []
        for pin, (io, net) in pins.items():
            iterm = f"{inst}_{pin}"
            iterms.append(iterm)
            net_iterms.setdefault(net, []).append(iterm)
            lines.append(f"fake mterm_{iterm} getName {pin}")
            lines.append(
                f"fake {iterm} getNet net_{net} getSigType SIGNAL getIoType {io} "
                f"getInst {inst} getMTerm mterm_{iterm}"
            )
        lines.append(f"fake master_{inst} getName cell")
        lines.append(
            f"fake {inst} getName {{{name}}} "
            f"getGroup {group} getMaster master_{inst} "
            f"getLocation {{20000 1000}} isPlaced 1 getITerms {{{' '.join(iterms)}}}"
        )
    net_bterms: dict[str, list[str]] = {}
    for name, io, net in _PORTS:
        net_bterms.setdefault(net, []).append(f"port_{name}")
        lines.append(f"fake port_{name} getName {name} getIoType {io} getNet net_{net}")
    for net, iterms in net_iterms.items():
        lines.append(
            f"fake net_{net} getName {net} getITerms {{{' '.join(iterms)}}} "
            f"getBTerms {{{' '.join(net_bterms.get(net, []))}}}"
        )
    nets = " ".join(f"net_{net}" for net in net_iterms)
    bterms = " ".join(f"port_{name}" for name, _, _ in _PORTS)
    lines += [
        f"fake klt_fence_0 getName klt_fence_0 getInsts {{{' '.join(members)}}}",
        "fake region getRegionType EXCLUSIVE getGroups klt_fence_0",
        f"fake block getInsts {{{' '.join(linked)}}}",
    ]
    repaired = (
        f"fake block getInsts {{{' '.join(insts)}}} getNets {{{nets}}} "
        f"getBTerms {{{bterms}}} getRegions region getDbUnitsPerMicron 1000"
    )
    return "\n".join(lines), repaired


def test_an_external_port_is_traced_through_a_repeater_chain(tmp_path):
    # ``c2`` drives a member and an output port: neither link of the chain has
    # only member loads.
    by = {
        e["name"]: e
        for e in _escaped(tmp_path, _design(), ports=[("out", "OUTPUT", "n10")])
    }
    assert [(by[n]["qualified_by"], by[n]["loads"]) for n in ("c1", "c2")] == [
        (["driver"], ["tile/load_b"])
    ] * 2


@pytest.mark.parametrize("order", [("A", "B"), ("B", "A")], ids=["a_b", "b_a"])
def test_every_connected_terminal_is_traced(tmp_path, order):
    # ``r_in`` is the sole driver of the NAND's B input, ``r_out`` is driven by
    # the flop's second output; neither depends on the order of the records.
    member = dict(linked=LINKED, group="klt_fence_0", at=(1000, 1000))
    inputs = {"A": ("INPUT", "other"), "B": ("INPUT", "n_in")}
    outputs = {"A": ("Q", ("OUTPUT", "q")), "B": ("Q_N", ("OUTPUT", "q_n"))}
    cells = [
        _cell("tile/nand", "nand2", **member, **{pin: inputs[pin] for pin in order}),
        _cell("tile/flop", "dfxbp", **member, **dict(outputs[pin] for pin in order)),
        _cell("r_in", A=("INPUT", "in"), X=("OUTPUT", "n_in")),
        _cell("r_out", A=("INPUT", "q_n"), X=("OUTPUT", "n_out")),
    ]
    assert [(e["name"], e["qualified_by"]) for e in _escaped(tmp_path, cells)] == [
        ("r_in", ["loads"]),
        ("r_out", ["driver"]),
    ]


@pytest.mark.parametrize("pattern", ["tile/g[0]", "tile/g*"], ids=["exact", "glob"])
def test_an_escaped_database_name_is_still_a_member(tmp_path, pattern):
    # OpenDB spells the linked bus instance ``tile/g\[0\]``; the request does not.
    cells = [
        _cell(
            "{tile/g\\[0\\]}",  # braced, as Tcl's `list` writes it
            "dfrtp",
            (1000, 1000),
            LINKED,
            "klt_fence_0",
            Q=("OUTPUT", "q"),
        ),
        _cell("r_esc", A=("INPUT", "q"), X=("OUTPUT", "n")),
    ]
    ports = [("out", "OUTPUT", "n")]
    group = _fence(instances=[pattern])
    (entry,) = _escaped(tmp_path, cells, group, ports)
    assert (entry["name"], entry["qualified_by"]) == ("r_esc", ["driver"])
    assert entry["driver"] == "tile/g\\[0\\]"


def test_a_truncated_model_is_not_evidence(tmp_path):
    whole = _dump(_design(), [("out", "OUTPUT", "n2")])
    path = tmp_path / "place.txt"
    lines = whole.splitlines()
    for kept in range(len(lines)):
        path.write_text("\n".join(lines[:kept]) + "\n")
        assert read_fence_audit(str(path)) is None, kept
    path.write_text(whole[:-2])  # a cut inside the end record's count
    assert read_fence_audit(str(path)) is None
    path.write_text(whole)
    assert read_fence_audit(str(path)) is not None


def test_binder_and_reader_agree_on_the_qualifying_repeaters(tmp_path):
    tclsh = shutil.which("tclsh")
    if not tclsh:
        pytest.skip("requires tclsh")
    record = fence_audit_lines("floorplan", [_FENCE], str(tmp_path), "top")
    audit = fence_audit_lines("place", [_FENCE], str(tmp_path), "top")
    installed, repaired = _fake_design()
    script = tmp_path / "audit.tcl"
    script.write_text(
        "\n".join(
            [
                installed,
                *record.before_def,
                repaired,
                *audit.declarations,
                *audit.before_legalization,
                *audit.before_def,
            ]
        )
    )
    run = subprocess.run([tclsh, script], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr

    model = read_fence_audit(str(tmp_path / "top_place_fence_audit.txt"))
    assert model is not None
    bound = sorted(
        name
        for name, cell in model.instances.items()
        if not cell.linked and cell.group == "klt_fence_0"
    )
    assert bound == ["r_pin_b", "r_second_q"]
    assert [e["name"] for e in escaped_repeaters(model, _FENCE)] == bound
