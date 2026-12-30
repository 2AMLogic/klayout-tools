"""``klayout-runset`` engine test fixtures shared by
``tests/test_lvs_klayout_runset.py`` and
``tests/test_lvs_klayout_runset_pins.py`` (issue #5664).

The two test modules split from one file and carried (or would have carried)
byte-identical copies of this preamble; the builders moved here verbatim,
names included -- the existing call sites keep working unchanged. The fake
"runset" is mocked at the ``subprocess.run`` boundary and writes a *real*
``.lvsdb`` (built with the pip ``klayout.db`` API) so the
verdict-from-database path is exercised end to end. A real-binary smoke test
is skipped when ``klayout`` is not on PATH.
"""

import json
import os
import subprocess

import klayout.db as kdb

SPICE_ONE = ".subckt TOP\nM1 c b a d NMOS L=0.2u W=0.4u\n.ends\n"

#: A reference *with* pins (a ``.subckt`` port list): the layout side of the
#: fixture never carries pin labels, so every reference pin pair comes back
#: ``layout=None`` -- exactly the foundry device-recognition shape.
SPICE_PINNED = ".subckt TOP D G S B\nM1 D G S B NMOS L=0.2u W=0.4u\n.ends\n"

#: Same pins, but a compare that genuinely fails (an extra reference device),
#: so the circuit pair is not Match even though its pin pairs are.
SPICE_PINNED_EXTRA_DEVICE = (
    ".subckt TOP D G S B\nM1 D G S B NMOS L=0.2u W=0.4u\n"
    "M2 D G S B NMOS L=0.2u W=0.4u\n.ends\n"
)


def make_gds(path: str, n_dev: int) -> None:
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("TOP")
    act, poly, bulk = ly.layer(1, 0), ly.layer(2, 0), ly.layer(9, 0)
    top.shapes(bulk).insert(kdb.Box(-1000, -1000, 100000, 2000))
    for i in range(n_dev):
        x = i * 2000
        top.shapes(act).insert(kdb.Box(x, 0, x + 1000, 400))
        top.shapes(poly).insert(kdb.Box(x + 400, -100, x + 600, 500))
    ly.write(path)


def write_lvsdb(
    gds: str,
    schem: str,
    out: str,
    extract: bool = True,
    compare: bool = True,
    configure_netlists=None,
    reference_reader=None,
) -> None:
    ly = kdb.Layout()
    ly.read(gds)
    l2n = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(ly, ly.top_cell(), []))
    act = l2n.make_layer(ly.layer(1, 0), "act")
    poly = l2n.make_layer(ly.layer(2, 0), "poly")
    bulk = l2n.make_layer(ly.layer(9, 0), "bulk")
    gate, sd = act & poly, act - poly
    if extract:
        l2n.extract_devices(
            kdb.DeviceExtractorMOS4Transistor("NMOS"),
            {"SD": sd, "G": gate, "tG": poly, "W": bulk},
        )
    l2n.connect(sd)
    l2n.connect(poly)
    l2n.connect(gate)
    l2n.connect(bulk)
    l2n.extract_netlist()
    ref = kdb.Netlist()
    # The stock reader needs a C-card value the deck's reader doesn't (#4817).
    patched = schem + ".stock.sp"
    with open(schem) as src, open(patched, "w") as dst:
        dst.write(src.read().replace(" sky130_fd_pr__model", " 0 sky130_fd_pr__model"))
    ref.read(patched, reference_reader or kdb.NetlistSpiceReader())
    if configure_netlists is not None:
        configure_netlists(l2n.netlist(), ref)
    l2n.reference = ref
    if compare:
        l2n.compare(kdb.NetlistComparer())
    l2n.write(out)


def install_fake_klayout(monkeypatch, tmp_path) -> dict:
    """Replace the subprocess boundary; the returned ``state`` dict controls
    the fake runset. Called by each consumer module's ``fake_klayout``
    fixture."""
    state = {
        "returncode": 0,
        "write_db": True,
        "extract": True,
        "compare": True,
        "stdout": "",
        "netlist_options": {},
        # Issue #11984: the top-level pin anchor wrapper's record
        # (``{"anchored": [[circuit, pin], ...], "unbound": [[circuit, pin,
        # reason], ...]}``), written into the run directory when the deck
        # runs behind ``compare_overlay.lvs``; ``None`` writes nothing.
        "pin_anchors": None,
    }
    fake_bin = tmp_path / "klayout"
    fake_bin.write_text("#!/bin/sh\n")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", str(fake_bin))
    real_run = subprocess.run

    def fake_run(cmd, *a, **kw):
        if cmd[0] != str(fake_bin):
            return real_run(cmd, *a, **kw)
        if cmd[1:] == ["-v"]:
            return subprocess.CompletedProcess(cmd, 0, "KLayout 0.30.12\n", "")
        args = dict(c.split("=", 1) for c in cmd if "=" in c and c != "-rd")
        state["cmd"] = cmd
        if state["write_db"]:
            write_lvsdb(
                args["input"],
                args["schematic"],
                args["report"],
                state["extract"],
                state["compare"],
                **state["netlist_options"],
            )
        record = state.get("pin_anchors")
        if record is not None and cmd[cmd.index("-r") + 1].endswith(
            "compare_overlay.lvs"
        ):
            with open(os.path.join(kw["cwd"], "top_level_pin_anchors.json"), "w") as h:
                json.dump(record, h)
        # The driver exits 0 even when the netlists do not match.
        return subprocess.CompletedProcess(
            cmd, state["returncode"], state["stdout"], ""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    return state


def request(tmp_path, n_dev, spice=SPICE_ONE, **extra):
    gds = tmp_path / "l.gds"
    make_gds(str(gds), n_dev)
    sp = tmp_path / "ref.sp"
    sp.write_text(spice)
    deck = tmp_path / "pdk.lvs"
    deck.write_text("# runset\n")
    request = {
        "engine": "klayout-runset",
        "layout": {"file": str(gds)},
        "reference": {"netlist": str(sp)},
        "deck_file": str(deck),
        **extra,
    }
    return json.dumps(request)


def assert_nmos_reference_census(report, *, expected_layout):
    """The fixture reference contains one plain NMOS card."""
    assert report["device_census"] == {
        "layout": expected_layout,
        "reference": {"NMOS": 1},
        "reference_source": {"NMOS": 1},
        "reference_source_subcircuits": {},
    }


# --- Issue #11284: a gate-level Verilog reference against a runset that
# --- keeps named cells (and their supply pins) as subcircuits.

#: A signal-only top: one inverter, no power ports (OpenROAD writes no
#: ``-include_pwr_gnd`` netlist), in the non-ANSI style the converter reads.
GATE_LEVEL_VERILOG = """module top (a, y);
  input a;
  output y;
  INV u_inv (.A(a), .Y(y));
endmodule
"""

#: The same design with one signal connection changed: the inverter's output
#: lands on its input net, a net the layout does not have.
GATE_LEVEL_VERILOG_CHANGED = GATE_LEVEL_VERILOG.replace(".Y(y)", ".Y(a)")

#: The cell's full pin order, supply pins included: the Verilog carries the
#: signal subset, the layout's extracted cell every pin.
GATE_LEVEL_PIN_ORDERS = ".subckt INV A Y VPWR VGND\n.ends\n"


def shape_abstract_cell(layout, reference, wrong_rail=False, cell="INV"):
    """``fake_klayout["netlist_options"]["configure_netlists"]``: give the
    extracted netlist a named ``INV`` circuit with supply pins and one
    instance, the shape a runset that keeps cells hierarchical produces.
    ``wrong_rail`` lands the instance's ``VPWR`` on ``VGND``; ``cell`` names
    the circuit something else (a library cell spelled as SPICE reads it)."""
    top = layout.top_circuit()
    cell_circuit = kdb.Circuit()
    cell_circuit.name = cell
    layout.add(cell_circuit)
    pins = {}
    for name in ("A", "Y", "VPWR", "VGND"):
        pins[name] = cell_circuit.create_pin(name)
        cell_circuit.connect_pin(pins[name], cell_circuit.create_net(name))
    nets = {name: top.create_net(name) for name in ("a", "y", "VPWR", "VGND")}
    for name in ("a", "y"):
        top.connect_pin(top.create_pin(name), nets[name])
    sub = top.create_subcircuit(cell_circuit, "U_INV")
    sub.connect_pin(pins["A"], nets["a"])
    sub.connect_pin(pins["Y"], nets["y"])
    sub.connect_pin(pins["VPWR"], nets["VGND" if wrong_rail else "VPWR"])
    sub.connect_pin(pins["VGND"], nets["VGND"])


def gate_level_request(tmp_path, *, verilog=GATE_LEVEL_VERILOG, **extra) -> str:
    """A ``klayout-runset`` request whose reference is ``top.v`` (issue
    #11284), the cell pin order read from ``cells.sp``."""
    gds = tmp_path / "l.gds"
    make_gds(str(gds), 1)
    (tmp_path / "top.v").write_text(verilog)
    (tmp_path / "cells.sp").write_text(GATE_LEVEL_PIN_ORDERS)
    deck = tmp_path / "pdk.lvs"
    deck.write_text("# runset\n")
    return json.dumps(
        {
            "engine": "klayout-runset",
            "layout": {"file": str(gds)},
            "reference": {
                "netlist": str(tmp_path / "top.v"),
                "form": "gate-level-verilog",
                "pin_order_files": [str(tmp_path / "cells.sp")],
            },
            "deck_file": str(deck),
            **extra,
        }
    )
