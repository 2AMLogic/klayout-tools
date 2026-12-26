"""Check complementary row normalization against source data and the KLayout reader."""

import json
from pathlib import Path

import pytest

from klayout_tools.cmos_row import RowError, normalize_spice_row
from klayout_tools.netlist_digest import build_netlist_digest

FIXTURES = Path(__file__).parent / "data" / "cmos_row"
ROLES = {"rails": {"vdd": "Vp", "vss": "Vn"}, "bodies": {"n": "Nb", "p": "Pb"}}


@pytest.mark.parametrize(
    "pdk,prefix,model_n,model_p,sizes",
    [
        (
            "sky130",
            "X",
            "sky130_fd_pr__nfet_01v8",
            "sky130_fd_pr__pfet_01v8",
            [(0.6505, 0.15, 650, 150), (0.5, 0.16, 500, 160), (1.2, 0.18, 1200, 180)],
        ),
        (
            "gf180mcu",
            "M",
            "nfet_03v3",
            "pfet_03v3",
            [(0.8005, 0.28, 800, 280), (1.25, 0.31, 1250, 310), (2, 0.35, 2000, 350)],
        ),
    ],
)
def test_normalize(pdk, prefix, model_n, model_p, sizes):
    path = FIXTURES / f"{pdk}.spice"
    ids = [prefix + name for name in ("N1", "N2", "P")]
    options = dict(
        top="pair",
        pdk=pdk,
        dbu_um=0.001,
        **ROLES,
        pinned_order={"n": ids[1::-1]},
        port_constraints={"Bias": {"edge": "top", "x_dbu": 17}},
    )
    row = normalize_spice_row(path, **options)
    assert json.dumps(row) == json.dumps(normalize_spice_row(path, **options))
    assert row["schema_version"] == "klt.cmos_row.input/1"
    assert (row["cell"], row["pdk"], row["dbu_um"]) == ("pair", pdk, 0.001)
    assert row["ports"] == ["Z", "Bias", "Vp", "Vn", "Pb", "Nb"]
    assert (row["rails"], row["bodies"]) == (ROLES["rails"], ROLES["bodies"])
    assert row["pinned_order"] == {"n": ids[1::-1]}
    assert row["port_constraints"] == options["port_constraints"]
    terminals = [
        dict(D="Z", G="Bias", S="MID", B="Nb"),
        dict(D="MID", G="Bias", S="Vn", B="Nb"),
        dict(D="Z", G="Bias", S="Vp", B="Pb"),
    ]
    digest = build_netlist_digest(str(path), top="pair", form="subckt-call", deck=pdk)
    for i, (device, reference) in enumerate(
        zip(row["devices"], digest["devices"], strict=True)
    ):
        assert device["id"] == ids[i]
        assert (device["model"], device["polarity"]) == (
            (model_n, "n") if i < 2 else (model_p, "p")
        )
        assert device["terminals"] == terminals[i]
        assert tuple(device[k] for k in ("w_um", "l_um", "w_dbu", "l_dbu")) == sizes[i]
        assert {k: v.upper() for k, v in device["terminals"].items()} == reference[
            "terminals"
        ]
        assert [device["w_um"], device["l_um"]] == pytest.approx(
            [reference["params"]["W"], reference["params"]["L"]]
        )


def example(tmp_path, *, n="Mn Z A Vn Nb nfet W=1u L=0.2u", extra=""):
    path = tmp_path / "row.spice"
    path.write_text(
        ".subckt pair Z A Vp Vn Pb Nb\nMp Z A Vp Pb pfet W=1u L=0.2u\n"
        f"{n}\n{extra}\n.ends\n"
    )
    return path


def read(path, **overrides):
    options = dict(top="PAIR", pdk="gf180mcu", dbu_um=0.001, **ROLES)
    return normalize_spice_row(path, **(options | overrides))


@pytest.mark.parametrize(
    "n,code",
    [
        ("Mn Z A Vn Nb unknown W=1u L=1u", "ambiguous_model"),
        ("Mn Z A Vn Nb sky130_fd_pr__nfet_01v8 W=1u L=1u", "ambiguous_model"),
        ("Mn Z A Vn nfet W=1u L=1u", "unsupported_connectivity"),
        ("Mn Z A Vn Vn nfet W=1u L=1u", "unsupported_connectivity"),
        ("Mn Z A Vn Nb nfet W=1u", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet L=1u", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet W=nan L=1u", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet W=1u L=inf", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet W=1e999 L=1u", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet W=0 L=1u", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet W=1u L=-1u", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet W=0.4n L=1u", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet W={width} L=1u", "invalid_dimension"),
        ("Mn Z A Vn Nb nfet W=1u L=1u nf=2", "unsupported_device"),
        ("Mn Z A Vn Nb nfet W=1u L=1u m=2000m", "unsupported_device"),
        (
            "Mn Z A Vn Nb nfet W=1u L=1u mult=1000.000000000000000000000000001m",
            "unsupported_device",
        ),
        ("Mn Z A Vn Nb nfet W=1u L=1u m={count}", "unsupported_device"),
        ("Mn Z A Vn Nb nfet W=1u L=1u m=1e999999999999999999999", "unsupported_device"),
        ("Mn Z A Vn Nb nfet W=1e305 L=1u", "invalid_dimension"),
    ],
)
def test_rejects_device(tmp_path, n, code):
    with pytest.raises(RowError) as exc:
        read(example(tmp_path, n=n))
    assert exc.value.code == code
    assert "MN" in str(exc.value).upper()


@pytest.mark.parametrize("key", ["m", "nf", "mult"])
def test_unit_multiplicity_with_spice_suffix(tmp_path, key):
    path = example(tmp_path)
    expected = read(path)
    path.write_text(path.read_text().replace("nfet W=1u", f"nfet {key}=1000m W=1u"))
    assert read(path) == expected


@pytest.mark.parametrize(
    "extra,code",
    [
        ("R1 Z A 1k", "unsupported_device"),
        ("Xr A Z sky130_fd_pr__res_generic_po W=1u L=1u", "unsupported_device"),
        (".connect Nb Vn", "unsupported_connectivity"),
        ("mN Z A Vn Nb nfet W=1u L=1u", "duplicate_device"),
    ],
)
def test_rejects_extra_card_among_valid_mos(tmp_path, extra, code):
    with pytest.raises(RowError) as exc:
        read(example(tmp_path, extra=extra))
    assert exc.value.code == code


def test_canonical_references_and_rounding(tmp_path):
    path = example(tmp_path, n="Mn Z A Vn Nb nfet W = 0.6515u L=2e-7 m=1e0")
    row = read(
        path,
        pinned_order={"p": ["mp"]},
        port_constraints={"z": {"x_dbu": -3}, "a": {"edge": "bottom"}},
    )
    assert (row["devices"][0]["w_dbu"], row["devices"][0]["l_dbu"]) == (652, 200)
    assert row["port_constraints"] == {"Z": {"x_dbu": -3}, "A": {"edge": "bottom"}}
    assert row["pinned_order"] == {"p": ["MP"]}
    defaults = read(path)
    assert defaults["pinned_order"] == defaults["port_constraints"] == {}


def test_source_ids_and_rail_tied_bodies(tmp_path):
    path = tmp_path / "inv.spice"
    path.write_text(
        ".subckt inv Y A VDD VSS\n"
        "X1 Y A VDD VDD pfet_03v3 W=2u L=0.28u\n"
        "M1 Y A VSS VSS nmos W=1u L=0.28u\n.ends\n.end\n"
    )
    row = read(
        path,
        top="inv",
        rails={"vdd": "vdd", "vss": "vss"},
        bodies={"n": "vss", "p": "vdd"},
    )
    assert [(d["id"], d["terminals"]["B"]) for d in row["devices"]] == [
        ("M1", "VSS"),
        ("X1", "VDD"),
    ]


@pytest.mark.parametrize(
    "options,code",
    [
        ({"pdk": "other"}, "unsupported_pdk"),
        ({"top": "absent"}, "invalid_subcircuit"),
        ({"dbu_um": 0}, "invalid_dimension"),
        ({"dbu_um": float("inf")}, "invalid_dimension"),
        ({"dbu_um": True}, "invalid_dimension"),
        ({"rails": {"vdd": "Vp", "vss": "Vp"}}, "unsupported_connectivity"),
        ({"bodies": {"p": "Pb"}}, "unsupported_connectivity"),
        ({"bodies": {"n": "unknown", "p": "Pb"}}, "unsupported_connectivity"),
        ({"pinned_order": {"n": ["MP"]}}, "invalid_order"),
        ({"pinned_order": {"n": ["MN", "MN"]}}, "invalid_order"),
        ({"pinned_order": {"n": "MN"}}, "invalid_order"),
        ({"pinned_order": {"x": []}}, "invalid_order"),
        ({"port_constraints": {"absent": {"edge": "left"}}}, "invalid_port_constraint"),
        ({"port_constraints": {"A": {"x_dbu": 0.25}}}, "invalid_port_constraint"),
        ({"port_constraints": {"A": {"x_dbu": True}}}, "invalid_port_constraint"),
        ({"port_constraints": {"A": {"edge": "north"}}}, "invalid_port_constraint"),
        ({"port_constraints": {"A": {"x_um": 1}}}, "invalid_port_constraint"),
        (
            {"port_constraints": {"A": {"x_dbu": 0}, "a": {"edge": "left"}}},
            "invalid_port_constraint",
        ),
    ],
)
def test_invalid_options(tmp_path, options, code):
    with pytest.raises(RowError) as exc:
        read(example(tmp_path), **options)
    assert exc.value.code == code


@pytest.mark.parametrize(
    "source,code",
    [
        (".subckt pair A a\n.ends", "unsupported_connectivity"),
        (".subckt pair Z\n.ends wrong", "invalid_subcircuit"),
        (".subckt pair Z", "invalid_subcircuit"),
        (".subckt pair\n.ends\n.subckt PAIR\n.ends", "invalid_subcircuit"),
        (".option scale=1u\n.subckt pair\n.ends", "unsupported_connectivity"),
        (".subckt pair\n.ends\n.end\n.option scale=2", "unsupported_connectivity"),
        (
            ".subckt child\n.ends\n.subckt pair\nX1 A B C D child\n.ends",
            "unsupported_device",
        ),
        (
            ".subckt nfet_03v3\n.ends\n.subckt pair\n"
            "X1 A B C D nfet_03v3 W=1u L=1u\n.ends",
            "ambiguous_model",
        ),
    ],
)
def test_source_scope(tmp_path, source, code):
    path = tmp_path / "invalid.spice"
    path.write_text(source)
    with pytest.raises(RowError) as exc:
        read(path)
    assert exc.value.code == code


@pytest.mark.parametrize("directive", [".option scale=2", ".global mid"])
def test_rejects_directive_in_unselected_subcircuit(tmp_path, directive):
    path = tmp_path / "row.spice"
    pair = (FIXTURES / "gf180mcu.spice").read_text()
    spare = ".subckt spare A\nR1 A 0 1k\n.ends spare\n"
    path.write_text(pair)
    expected = read(path)
    path.write_text(spare + pair)
    assert read(path) == expected

    path.write_text(spare.replace(".ends spare", f"{directive}\n.ends spare") + pair)
    with pytest.raises(RowError) as exc:
        read(path)
    assert exc.value.code == "unsupported_connectivity"
    assert directive in str(exc.value)
