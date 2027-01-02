"""Real ngspice connectivity, failed solves, and persisted corner evidence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.sim_filesource import DATA, MODEL
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_checkpoint, sim_merge, sim_regrade_run
from klayout_tools import sim_expanded_listing as listing

pytestmark = [pytest.mark.usefixtures("real_build_identity_git"), _SKIP_NO_NGSPICE]

_TRAN = {"kind": "tran", "args": "0.1n 10n"}


def _netlist(tie):
    port = " sub!" if tie == "port" else ""
    return (
        (".global sub!\n" if tie == "global" else "")
        + f"""\
.model nm nmos level=1
.subckt blk a b{port}
R1 a b 10k
C1 b gnd 1p
M2 a b 0 sub! nm w=1u l=10u
.ends
V1 n1 0 1 ac 1
X1 n1 n2{port} blk
RL n2 0 1k
Vsub sub! 0 0
"""
    )


def _write(tmp_path, *, tie="local", names=("X1",), options=None, **fields):
    (tmp_path / "body.cir").write_text(_netlist(tie))
    request = {
        "netlist": "body.cir",
        "analysis": {"kind": "op"},
        "options": {"report_terminals": names, **(options or {})},
        **fields,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


@pytest.mark.parametrize(
    ("tie", "expected"), [("local", "x1.sub!"), ("global", "sub!"), ("port", "sub!")]
)
def test_ngspice_resolves_bulk_per_corner(tmp_path, tie, expected):
    path = _write(
        tmp_path,
        tie=tie,
        names=["X1", "x1.M2", "RL", "X1.M"],
        corners={"temperature_c": [27, 85]},
    )
    report = sim.run_sim(path, backend="local-parallel")
    assert report["status"] == "not_checked"
    assert len(report["corners"]) == 2
    for corner in report["corners"]:
        assert corner["status"] == "pass"
        cell, device, load, absent = corner["report_terminals"]
        assert [e["path"] for e in cell["elements"]] == ["x1.r1", "x1.c1", "x1.m2"]
        resistor, capacitor, mos = cell["elements"]
        assert resistor["model"] is None
        assert [t["node"] for t in resistor["terminals"]] == ["n1", "n2"]
        assert capacitor["terminals"] == [
            {"name": "positive", "position": 1, "node": "n2"},
            {"name": "negative", "position": 2, "node": "0"},
        ]
        assert mos["model"] == "nm"
        assert mos["terminals"] == [
            {"name": "drain", "position": 1, "node": "n1"},
            {"name": "gate", "position": 2, "node": "n2"},
            {"name": "source", "position": 3, "node": "0"},
            {"name": "bulk", "position": 4, "node": expected},
        ]
        assert device == {"instance": "x1.M2", "status": "matched", "elements": [mos]}
        assert load["elements"][0]["path"] == "rl"
        assert absent == {"instance": "X1.M", "status": "unmatched", "elements": []}
        assert any(
            d["severity"] == "warning"
            and "X1.M" in d["message"]
            and d["code"] == "terminal_instance_unmatched"
            for d in corner["diagnostics"]
        )


@pytest.mark.parametrize(
    ("analysis", "status"),
    [
        ({"kind": "ac", "args": "dec 2 10 10k"}, "pass"),
        ({"kind": "dc", "args": "v1 0 1 0.1"}, "pass"),
        ({"kind": "dc", "args": "vnosuch 0 1 0.1"}, "error"),
        (_TRAN, "pass"),
    ],
)
def test_presolves_including_aborted_sweep(tmp_path, analysis, status):
    path = _write(
        tmp_path, analysis=analysis, names=["x1.m2"], options={"keep_artifacts": True}
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == status, corner["diagnostics"]
    if status == "error":
        assert any(d["code"] == "analysis_aborted" for d in corner["diagnostics"])
    (device,) = corner["report_terminals"][0]["elements"]
    assert device["terminals"][3]["node"] == "x1.sub!"
    deck_path = Path(corner["artifacts"]["deck"])
    deck = deck_path.read_text()
    assert deck.index("listing expand") < deck.index(f"\n{analysis['kind']} ")
    assert not list(deck_path.parent.glob("*.listing"))


def test_commas_separate_device_fields(tmp_path):
    path = _write(tmp_path, names=["M1", "R1", "R2"])
    (tmp_path / "body.cir").write_text(
        """\
.model nm nmos level=1
V1 in 0 1
Vb sub! 0 -0.3
M1 in in 0,sub! nm w=1u l=10u
R1 in,0 1k
R2,in,0,1k
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    mos, *resistors = corner["report_terminals"]
    assert mos["elements"][0]["terminals"] == [
        {"position": 1, "name": "drain", "node": "in"},
        {"position": 2, "name": "gate", "node": "in"},
        {"position": 3, "name": "source", "node": "0"},
        {"position": 4, "name": "bulk", "node": "sub!"},
    ]
    for resistor in resistors:
        assert resistor["elements"][0]["terminals"] == [
            {"position": 1, "name": "positive", "node": "in"},
            {"position": 2, "name": "negative", "node": "0"},
        ]


def test_xspice_inversion_is_not_a_terminal(tmp_path):
    # ngspice leaves ~din attached at the top level and emits ~ x1.din inside X1.
    path = _write(tmp_path, names=["A2", "X1.A2"])
    (tmp_path / "body.cir").write_text(
        """\
V1 in 0 1
.model inv d_inverter
A2 ~din dout inv
.subckt blk
A2 ~din dout inv
.ends
X1 blk
"""
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    for entry, prefix in zip(corner["report_terminals"], ("", "x1."), strict=True):
        (element,) = entry["elements"]
        assert element["model"] == "inv"
        assert element["terminals"] == [
            {"position": 1, "node": prefix + "din"},
            {"position": 2, "node": prefix + "dout"},
        ]


# Card, its model and its terminals as `(node, name)`. The bulk is local to X1.
_DEVICES = {
    "m.bin d g 0 sub! nm w=1u l=1u": (
        "nm",
        [("d", "drain"), ("g", "gate"), ("0", "source"), ("x1.sub!", "bulk")],
    ),
    "m.soi d g 0 sub! soi w=1u l=1u": (
        "soi",
        [("d", "drain"), ("g", "gate"), ("0", "source"), ("x1.sub!", None)],
    ),
    "m.pow d g 0 jt case pm thermal": (
        "pm",
        [
            ("d", "drain"),
            ("g", "gate"),
            ("0", "source"),
            ("x1.jt", None),
            ("x1.case", None),
        ],
    ),
    "d.cold 0 d dn": ("dn", [("0", "anode"), ("d", "cathode")]),
    "d.hot 0 d tj dm thermal": (
        "dm",
        [("0", "anode"), ("d", "cathode"), ("x1.tj", None)],
    ),
}


@pytest.mark.parametrize("soi_level", ["level=10", "level 10", "level,10"])
def test_ngspice_cards_resolve_models_and_roles(tmp_path, soi_level):
    """The model card of a binned MOS is `nm.1`. Two devices carry temperature
    nodes, and every name is dotted like ngspice's own hierarchy prefix.

    No model here may share a net's name. ngspice 42 then miscounts a card's
    nodes and connects it to a global `sub!`, so the expected nodes would
    depend on the version. `test_net_named_after_a_model_stays_a_net` covers
    that collision from a captured listing."""
    path = _write(tmp_path, names=["X1", "R.foo", "foo"])
    (tmp_path / "body.cir").write_text(
        f"""\
.model nm.1 nmos level=54 lmin=0.1u lmax=2u wmin=0.1u wmax=2u
.model soi nmos {soi_level}
.model pm vdmos (vto=0.7 kp=1 rthjc=0.1)
.model dn d
.model dm d (is=1e-14 rth0=100)
V1 d 0 1
V2 g 0 1
R.foo d 0 1k
.subckt block d g
"""
        + "\n".join(_DEVICES)
        + "\nRt jt 0 1\nRc case 0 1\nRj tj 0 1\nRb sub! 0 1k\n.ends\nX1 d g block\n"
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    cell, dotted, stripped = corner["report_terminals"]
    found = {
        e["path"]: (e["model"], [(t["node"], t.get("name")) for t in e["terminals"]])
        for e in cell["elements"]
    }
    for card, expected in _DEVICES.items():
        assert found[f"x1.{card.split()[0]}"] == expected
    assert [e["path"] for e in dotted["elements"]] == ["r.foo"]
    assert stripped["status"] == "unmatched"


def _stimulus_request(tmp_path, name, options):
    (tmp_path / name).write_text(DATA)
    (tmp_path / "body.cir").write_text(MODEL.format(file=f'"{name}"'))
    request = {
        "netlist": "body.cir",
        "analysis": {"kind": "tran", "args": "0.1u 40u"},
        "measurements": [{"name": "vmax", "spice": ".meas tran vmax MAX v(n)"}],
        "options": options,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


def test_listing_never_replaces_a_stimulus_file(tmp_path):
    values = []
    for options in ({}, {"report_terminals": ["a1"]}):
        path = _stimulus_request(tmp_path, "terminal_voltage.listing", options)
        (corner,) = sim.run_sim(path, backend="local")["corners"]
        assert corner["status"] == "pass", corner["diagnostics"]
        values.append(corner["measurements"][0]["value"])
    assert values[0] == values[1] == pytest.approx(1, rel=0.01)
    assert corner["report_terminals"][0]["status"] == "matched"
    assert (tmp_path / "terminal_voltage.listing").read_text() == DATA


def test_stimulus_under_the_listing_name_is_refused(tmp_path):
    options = {"report_terminals": ["a1"]}
    path = _stimulus_request(tmp_path, listing.FILENAME, options)
    with pytest.raises(sim.SimError, match="reserves for its own outputs"):
        sim.run_sim(path, backend="local")
    assert (tmp_path / listing.FILENAME).read_text() == DATA


def test_unrun_corner_preserves_selection_and_skip_reason(tmp_path):
    path = _write(tmp_path, names=["X1", "RL"], corners={"temperature_c": [27, 85]})
    # The scheduler always starts the first corner, even with an expired budget.
    first, skipped = sim.run_sim(path, backend="local", budget_s=1e-6)["corners"]
    assert first["report_terminals"][0]["status"] == "matched"
    assert skipped["status"] == "error"
    assert skipped["report_terminals"] == [
        {"instance": name, "status": "listing_unavailable", "elements": None}
        for name in ("X1", "RL")
    ]
    assert [d["code"] for d in skipped["diagnostics"]] == [
        "budget_exceeded",
        "terminal_listing_unavailable",
    ]


def test_combined_voltage_check_shares_one_listing(tmp_path):
    limits = dict.fromkeys(("vgs", "vgd", "vds", "vgb", "vdb", "vsb"), 2)
    path = _write(
        tmp_path,
        analysis=_TRAN,
        tie="global",
        options={"keep_artifacts": True},
        checks={"terminal_voltage": {"limits": {"nm": limits}}},
    )
    (corner,) = sim.run_sim(path, backend="local")["corners"]
    deck = Path(corner["artifacts"]["deck"])
    assert deck.read_text().count("listing expand") == 1
    assert not list(deck.parent.glob("terminal_voltage.*"))
    assert corner["terminal_voltage"]["status"] == "pass"
    mos = corner["report_terminals"][0]["elements"][2]
    nodes = {t["name"]: t["node"] for t in mos["terminals"]}
    assert nodes == corner["terminal_voltage"]["devices"][0]["nodes"]


def test_option_off_leaves_deck_and_report_unchanged(tmp_path):
    path = _write(tmp_path, options={"keep_artifacts": True})
    (on,) = sim.run_sim(path, backend="local")["corners"]
    deck_on = Path(on["artifacts"]["deck"]).read_text()
    request = json.loads(Path(path).read_text())
    del request["options"]["report_terminals"]
    Path(path).write_text(json.dumps(request))
    (off,) = sim.run_sim(path, backend="local")["corners"]
    assert set(on) - set(off) == {"report_terminals"}
    assert "report_terminals" not in off
    deck_off = Path(off["artifacts"]["deck"]).read_text()
    assert "listing expand" not in deck_off
    assert (
        deck_on.replace("listing expand > netlist.expanded.listing\n", "") == deck_off
    )


@pytest.mark.parametrize(("names", "reused"), [(["X1"], 1), (["RL", "X1"], 0)])
def test_checkpoint_requires_matching_selection(tmp_path, monkeypatch, names, reused):
    args = {"backend": "local", "resume": True, "artifacts_dir": str(tmp_path / "out")}
    path = _write(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(sim_checkpoint._Checkpoint, "clear", lambda self: None)
        sim.run_sim(path, **args)
    report = sim.run_sim(_write(tmp_path, names=names), **args)
    assert report["environment"]["resume"]["resumed_corners"] == reused
    assert [
        row["instance"] for row in report["corners"][0]["report_terminals"]
    ] == names


def test_merged_and_regraded_observations_keep_terminal_reports(tmp_path):
    shards, paths, expected = [], [], []
    for temperature in (27, 80):
        path = _write(
            tmp_path,
            analysis=_TRAN,
            corners={"temperature_c": [temperature]},
            options={"tightened_rerun": {"tmax": "25p"}},
        )
        report = sim.run_sim(path, backend="local")
        (corner,) = report["corners"]
        expected.append(corner["report_terminals"])
        shard = tmp_path / f"{temperature}.json"
        shard.write_text(json.dumps(report))
        paths.append(str(shard))
        shards.append({"id": str(temperature), "corners": [corner["corner_id"]]})
    manifest = tmp_path / "plan.json"
    manifest.write_text(json.dumps({"schema_version": 1, "shards": shards}))
    merged = sim_merge.merge_reports(str(manifest), paths)
    assert [c["report_terminals"] for c in merged["corners"]] == expected
    record = sim_regrade_run.run_regrade(
        path, paths[-1], "check", shards[-1]["corners"]
    )
    (unit,) = record["units"]
    assert unit["first"]["report_terminals"] == expected[-1]
    assert unit["tightened"]["report_terminals"] == expected[-1]
