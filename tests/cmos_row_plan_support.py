"""Builders for complementary CMOS row planner tests.

``cell`` hand-builds a ``klt.cmos_row.input/1`` document from (D, G, S) triples,
``circuit`` normalizes a flat SPICE witness and ``trail`` renders a plan for
readable assertions.
"""

from pathlib import Path

from klayout_tools.cmos_row import normalize_spice_row

FIXTURES = Path(__file__).parent / "data" / "cmos_row"
ROLES = {"rails": {"vdd": "VDD", "vss": "VSS"}, "bodies": {"n": "VSS", "p": "VDD"}}
PAIR_ROLES = {"rails": {"vdd": "Vp", "vss": "Vn"}, "bodies": {"n": "Nb", "p": "Pb"}}


def cell(n, p, pinned=None):
    """Hand-built RowInput from (D, G, S) triples keyed by device ID."""
    devices = []
    for polarity, spec in (("n", n), ("p", p)):
        for device_id, (d, g, s) in sorted(spec.items()):
            terminals = {"D": d, "G": g, "S": s, "B": "B"}
            devices.append(
                dict(
                    id=device_id,
                    model="nfet",
                    polarity=polarity,
                    terminals=terminals,
                    w_um=1.0,
                    l_um=0.15,
                    w_dbu=1000,
                    l_dbu=150,
                )
            )
    return {
        "schema_version": "klt.cmos_row.input/1",
        "cell": "cell",
        "pdk": "sky130",
        "dbu_um": 0.001,
        "devices": devices,
        "ports": [],
        "rails": {"vdd": "VDD", "vss": "VSS"},
        "bodies": {"n": "B", "p": "B"},
        "pinned_order": pinned or {},
        "port_constraints": {},
    }


def circuit(tmp_path, cards, pinned=None):
    """Normalize a flat gf180mcu witness of `ID D G S B model` cards."""
    path = tmp_path / "cell.spice"
    lines = [f"{card} W=1u L=0.15u" for card in cards]
    path.write_text(".subckt cell Z A B VDD VSS\n" + "\n".join(lines) + "\n.ends\n")
    return normalize_spice_row(
        path, top="cell", pdk="gf180mcu", dbu_um=0.001, pinned_order=pinned, **ROLES
    )


def fixture(pdk, pinned=None):
    """The reusable `pair` leaf of one SPICE fixture."""
    return normalize_spice_row(
        FIXTURES / f"{pdk}.spice",
        top="pair",
        pdk=pdk,
        dbu_um=0.001,
        pinned_order=pinned,
        **PAIR_ROLES,
    )


def trail(row, plan):
    """Compact `ID[left-right]` strips with `|` before each planned break."""
    nets = {d["id"]: d["terminals"] for d in row["devices"]}
    strips = {}
    for polarity, oriented in plan["rows"].items():
        breaks = set(plan["breaks_before"][polarity])
        parts = []
        for device in oriented:
            if device["id"] in breaks:
                parts.append("|")
            ends = "-".join(nets[device["id"]][device[k]] for k in ("left", "right"))
            parts.append(f"{device['id']}[{ends}]")
        strips[polarity] = " ".join(parts)
    return strips


def score(plan):
    """(total breaks, aligned pairs) of a plan."""
    breaks = plan["breaks_before"]
    return (len(breaks["n"]) + len(breaks["p"]), len(plan["gate_pairs"]))
