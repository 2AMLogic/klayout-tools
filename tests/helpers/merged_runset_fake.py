"""The faked ``klayout`` runset behind the merged ``klt pex`` route tests.

``tests/test_pex_net_correspondence.py`` and
``tests/test_pex_merged_terminals_route.py`` stub the runset subprocess and
write a *real* ``.lvsdb`` with the pip ``klayout.db`` API over the repo's own
sg13cmos5l inverter layouts, while the curated leg runs for real in-process --
so the join, the merged netlist writer and the envelope fields are exercised
end to end with no PDK install. The knobs of :func:`write_lvsdb` deliberately
disagree with the curated deck, which is what the disagreement reporting is
asserted on (issue #6606's Test Plan: "a deliberately-split net");
``join_poly`` instead makes the stand-in agree with a real runset about the
gate (issue #11528).
"""

from __future__ import annotations

import shutil
import subprocess

import klayout.db as kdb

#: The fixture's own layers (see ``_make_sg13cmos5l_inverter_layout``):
#: activ 1/0, gatpoly 5/0, cont 6/0, metal1 8/0, nwell 31/0, labels 8/2.
ACTIV, GATPOLY, CONT, METAL1 = (1, 0), (5, 0), (6, 0), (8, 0)


def write_lvsdb(
    gds: str,
    schem: str,
    out: str,
    *,
    isolate_metals: bool = False,
    bridge_terminals: bool = False,
    net_labels: dict | None = None,
    join_poly: bool = False,
    shaved_poly: bool = False,
) -> None:
    """Stand in for the PDK runset on the cmos5l inverter fixture.

    ``isolate_metals`` drops every metal1 join (cont no longer bridges
    activ to metal1), so each electrical net the curated deck sees becomes
    two runset clusters -- a **merge** disagreement per labelled net.
    ``bridge_terminals`` additionally connects diffusion to the gate
    (something no engine should do), so one runset cluster spans several
    curated nets -- a **split** disagreement. ``join_poly`` connects the
    gate poly through its contact, as a real runset does; without it the
    gate metal is its own cluster and the runset devices' gate terminals
    sit on a cluster the curated net never matches. The correspondence
    probes that metal-less poly bar on poly (issue #11841), so a runset
    that leaves it apart has its gate net reported as a merge of the two.
    ``shaved_poly`` stores the poly as a derived layer a grid unit smaller
    all round: inside the source's poly mask without reproducing its
    islands, so the correspondence cannot identify it and probes no poly.
    """
    ly = kdb.Layout()
    ly.read(gds)
    l2n = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(ly, ly.top_cell(), []))
    activ = l2n.make_layer(ly.layer(*ACTIV), "activ")
    poly = l2n.make_layer(ly.layer(*GATPOLY), "gatpoly")
    if shaved_poly:
        poly = poly.sized(-1)
        l2n.register(poly, "gatpoly_shaved")
    cont = l2n.make_layer(ly.layer(*CONT), "cont")
    metal1 = l2n.make_layer(ly.layer(*METAL1), "metal1")
    gate, sd = activ & poly, activ - poly
    l2n.extract_devices(
        kdb.DeviceExtractorMOS4Transistor("NMOS"),
        {"SD": sd, "G": gate, "tG": poly, "W": poly},
    )
    for region in (sd, poly, gate, cont, metal1):
        l2n.connect(region)
    if bridge_terminals:
        l2n.connect(sd, gate)
    if not isolate_metals:
        l2n.connect(metal1, cont)
        l2n.connect(cont, sd)
    if join_poly:
        l2n.connect(cont, poly)
    l2n.extract_netlist()
    for net in l2n.netlist().top_circuit().each_net():
        if net_labels and net.expanded_name() in net_labels:
            net.name = net_labels[net.expanded_name()]
    l2n.netlist().make_top_level_pins()
    ref = kdb.Netlist()
    ref.read(schem, kdb.NetlistSpiceReader())
    l2n.reference = ref
    l2n.compare(kdb.NetlistComparer())
    l2n.write(out)


def install_fake_runset(monkeypatch, tmp_path, state: dict) -> None:
    """Answer ``klayout -v`` and the runset launch from ``state`` instead of
    running a binary: every other ``subprocess.run`` call is the real one.
    A ``database`` path in ``state`` is handed back as the runset's ``.lvsdb``
    in place of one built by :func:`write_lvsdb`."""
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
        if "database" in state:
            shutil.copy(state["database"], args["report"])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        write_lvsdb(
            args["input"],
            args["schematic"],
            args["report"],
            isolate_metals=state["isolate_metals"],
            bridge_terminals=state["bridge_terminals"],
            net_labels=state.get("net_labels"),
            join_poly=state.get("join_poly", False),
            shaved_poly=state.get("shaved_poly", False),
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
