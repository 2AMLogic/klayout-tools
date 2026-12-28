"""A gate net that is a declared supply is exempt from antenna grading
(issue #9453). Split out of `tests/test_erc.py` to respect the per-file size
ratchet; the fixtures mirror `tests/test_erc_antenna_gf180mcu.py`'s helpers.

The reported shape: a `conb_1`-style tie cell binds a constant to the supply
rail inside the cell, so after extraction the driven gate sits on the rail
itself and inherits its conductor area -- a deterministic `violate` that no
amount of routing can clear, on sky130 where no diode credit or
contacted-diffusion disclosure exists.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.coverage import coverage_validation_error
from klayout_tools.erc import run_erc

DBU = 0.001

POLY, LICON, LI1, LI1_LABEL, POLY_LABEL = (66, 20), (66, 44), (67, 20), (67, 5), (66, 5)


def _um(v: float) -> int:
    return int(round(v / DBU))


def _box(top, layer, coords) -> None:
    top.shapes(layer).insert(kdb.Box(*map(_um, coords)))


def _text(top, layer, text, x, y) -> None:
    top.shapes(layer).insert(kdb.Text(text, kdb.Trans(_um(x), _um(y))))


def _fixture(
    path,
    *,
    supply_labels=("VPWR",),
    supply_rail_um2=1713.7,
    signal_li1_um2=3.0,
    supply_floating=False,
) -> None:
    """A tie-cell-style gate (0.5 um^2 of poly) contacted down to a li1 rail
    of ``supply_rail_um2`` carrying ``supply_labels``, plus an ordinary
    ``SIG`` gate on its own ``signal_li1_um2`` li1 island. With
    ``supply_floating`` the supply gate is a bare poly bar under the label
    instead -- no contact, no rail."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    poly, licon, li1, label, poly_label = (
        layout.layer(*POLY),
        layout.layer(*LICON),
        layout.layer(*LI1),
        layout.layer(*LI1_LABEL),
        layout.layer(*POLY_LABEL),
    )

    if supply_floating:
        _text(top, poly_label, supply_labels[0], 0.5, 0.25)
    else:
        _box(top, licon, (0.2, 0.1, 0.3, 0.4))
        _box(top, li1, (0, 0, supply_rail_um2, 1))
        for i, text in enumerate(supply_labels):
            _text(top, label, text, 5 + i, 0.5)
    _box(top, poly, (0, 0, 1, 0.5))

    _box(top, poly, (0, 5, 1, 5.5))
    _box(top, licon, (0.2, 5.1, 0.3, 5.4))
    _box(top, li1, (0, 5, signal_li1_um2, 6))
    _text(top, label, "SIG", 1, 5.5)
    layout.write(str(path))


def _spec(path, *, nets=None, poly_label=False) -> None:
    gate = {"name": "poly", "layer": "66/20", "role": "gate"}
    if poly_label:
        gate["label_layer"] = "66/5"
    path.write_text(
        json.dumps(
            {
                "stackup": [
                    gate,
                    {"name": "li1", "layer": "67/20", "label_layer": "67/5"},
                ],
                "vias": [
                    {"name": "licon1", "layer": "66/44", "between": ["poly", "li1"]}
                ],
                **({"nets": nets} if nets is not None else {}),
            }
        )
    )


SUPPLY = [{"name": "VPWR", "kind": "supply"}]


def _run(tmp_path, *, pdk="sky130", fixture=None, nets=SUPPLY, **options):
    """One run over the default fixture; ``nets=None`` declares no nets."""
    gds, spec = tmp_path / "tie.gds", tmp_path / "tie.erc.json"
    _fixture(gds, **(fixture or {}))
    _spec(spec, nets=nets, poly_label=options.pop("poly_label", False))
    return run_erc(str(gds), str(spec), pdk=pdk, **options)


def _gate(report, label):
    """The `gates[]` entry whose net carries ``label`` (a net's name is its
    comma-joined label set)."""
    return next(g for g in report["gates"] if label in (g["net"] or "").split(","))


def test_supply_tied_gate_is_exempt_and_the_run_is_clean(tmp_path):
    """AC: the tie-cell gate no longer reads `violate`; it stays in `gates[]`
    with the exemption recorded, the envelope is not `violations` because of
    it, and `coverage.inapplicable` names the gate."""
    report = _run(tmp_path, fixture={"supply_labels": ("D", "HI", "VPWR")})

    supply = _gate(report, "D")
    assert supply["antenna_verdict"] == "unchecked"
    assert supply["antenna_exemption"] == {"reason": "supply_net", "nets": ["VPWR"]}
    assert supply["levels"][1]["antenna_ratio"] is None
    assert supply["levels"][1]["verdict"] == "unchecked"
    assert supply["levels"][1]["remedy"] is None

    assert _gate(report, "SIG")["antenna_verdict"] == "pass"
    assert report["status"] == "clean"
    assert report["erc_finding_count"] == 0

    coverage = report["coverage"]
    assert coverage_validation_error(coverage) is None
    assert coverage["checked"] == ['antenna:["gate1","li1"]']
    assert coverage["skipped"] == []
    assert coverage["inapplicable"] == [
        {"id": 'antenna:["gate0"]', "reason": "supply_net", "count": 2},
        {
            "id": 'antenna:["gate_reference_levels"]',
            "reason": "gate_reference_level",
            "count": 1,
        },
    ]


def test_cli_exits_zero_for_the_exempt_supply_gate(tmp_path, capsys):
    gds, spec = tmp_path / "tie.gds", tmp_path / "tie.erc.json"
    _fixture(gds)
    _spec(spec, nets=[{"name": "VPWR", "kind": "supply"}])

    code = main(["erc", str(gds), str(spec), "--pdk", "sky130", "--format", "json"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "clean"
    assert report["gates"][0]["antenna_exemption"]["reason"] == "supply_net"


def test_text_output_names_the_exemption(tmp_path, capsys):
    gds, spec = tmp_path / "tie.gds", tmp_path / "tie.erc.json"
    _fixture(gds)
    _spec(spec, nets=[{"name": "VPWR", "kind": "supply"}])

    assert main(["erc", str(gds), str(spec), "--pdk", "sky130"]) == 0
    lines = capsys.readouterr().out.splitlines()

    gate_line = next(line for line in lines if line.startswith("gate0 (VPWR)"))
    assert gate_line.endswith(
        "gate_area=0.5 um^2 antenna_verdict=unchecked "
        "antenna_exemption=supply_net (VPWR)"
    )
    assert "  li1: accumulation skipped (supply_net)  verdict=unchecked" in lines
    assert not any("--findings-only" in line for line in lines)


@pytest.mark.parametrize(
    "nets",
    [
        None,
        [{"name": "VPWR", "kind": "signal"}],
        [{"name": "VSS", "kind": "supply"}],
    ],
    ids=["undeclared", "signal", "other-supply"],
)
def test_gate_net_that_is_not_a_declared_supply_still_violates(tmp_path, nets):
    """AC: no `kind: "supply"` declaration for the gate net's label -- none
    at all, declared as a signal, or a supply declared for some other net --
    gives no exemption: the deterministic rail-area violation is unchanged,
    and the ordinary signal gate is graded exactly as before."""
    report = _run(tmp_path, fixture={"supply_labels": ("D", "HI", "VPWR")}, nets=nets)

    supply = _gate(report, "D")
    assert supply["antenna_verdict"] == "violate"
    assert "antenna_exemption" not in supply
    assert supply["levels"][1]["antenna_ratio"] == pytest.approx(3428.4)
    assert supply["levels"][1]["verdict"] == "violate"
    assert supply["levels"][1]["remedy"]["type"] == "diode_insertion"
    assert _gate(report, "SIG")["antenna_verdict"] == "pass"
    assert report["status"] == "violations"
    assert all(r["reason"] != "supply_net" for r in report["coverage"]["inapplicable"])


def test_genuine_violation_beside_an_exempt_gate_still_fails(tmp_path):
    """AC: the exemption is per gate net -- a signal gate that really
    violates on the same stream still reports `violate` and `violations`."""
    report = _run(tmp_path, fixture={"signal_li1_um2": 200.0})

    signal = _gate(report, "SIG")
    assert signal["antenna_verdict"] == "violate"
    assert signal["levels"][1]["verdict"] == "violate"
    assert "antenna_exemption" not in signal
    assert _gate(report, "VPWR")["antenna_verdict"] == "unchecked"
    assert report["status"] == "violations"
    assert report["erc_status"] == "clean"
    assert {
        "id": 'antenna:["gate0"]',
        "reason": "supply_net",
        "count": 2,
    } in report["coverage"]["inapplicable"]


@pytest.mark.parametrize(
    ("labels", "nets"),
    [
        (("D",), [{"name": "D", "same_net_as": "VPWR"}]),
        (
            ("HI",),
            [{"name": "HI", "same_net_as": "D"}, {"name": "D", "same_net_as": "VPWR"}],
        ),
    ],
    ids=["alias", "transitive-alias"],
)
def test_same_net_as_alias_of_a_supply_is_exempt(tmp_path, labels, nets):
    """A gate net carrying only an alias label is exempt when the spec ties
    that label to the supply (transitively) with `same_net_as`; `nets` names
    the supply declaration, not the alias. The absent supply label is still
    the connectivity rules' own finding -- the exemption moves no
    `erc_findings`."""
    report = _run(
        tmp_path,
        fixture={"supply_labels": labels},
        nets=[{"name": "VPWR", "kind": "supply"}, *nets],
    )

    supply = _gate(report, labels[0])
    assert supply["antenna_exemption"] == {"reason": "supply_net", "nets": ["VPWR"]}
    assert supply["antenna_verdict"] == "unchecked"
    assert {f["rule"] for f in report["erc_findings"]} == {
        "erc.expected_short_missing",
        "erc.unconnected_net",
    }


def test_supply_group_names_every_supply_it_rests_on(tmp_path):
    nets = [
        {"name": "VPWR", "kind": "supply"},
        {"name": "VPB", "kind": "supply", "same_net_as": "VPWR"},
    ]
    report = _run(tmp_path, fixture={"supply_labels": ("VPWR", "VPB")}, nets=nets)

    assert _gate(report, "VPWR")["antenna_exemption"] == {
        "reason": "supply_net",
        "nets": ["VPB", "VPWR"],
    }
    assert report["status"] == "clean"


def test_floating_supply_gate_is_still_reported(tmp_path):
    """The exemption skips the accumulation, not the gate: `erc.floating_gate`
    reads the connectivity graph directly for an exempt gate."""
    report = _run(
        tmp_path,
        fixture={"supply_floating": True},
        poly_label=True,
        nets=[{"name": "VPWR", "kind": "supply"}],
    )

    assert _gate(report, "VPWR")["antenna_exemption"]["reason"] == "supply_net"
    assert [f["rule"] for f in report["erc_findings"]] == ["erc.floating_gate"]
    assert report["erc_findings"][0]["gate_id"] == "gate0"
    assert report["status"] == "violations"


def test_table_less_run_records_the_exemption_as_inapplicable(tmp_path):
    """Without `--pdk` the signal gate's level is `missing_antenna_pdk`
    skipped work, while the exempt gate's is `supply_net` inapplicable -- the
    two never share a record."""
    report = _run(tmp_path, pdk=None)

    assert report["status"] == "not_checked"
    assert report["coverage"]["checked"] == []
    assert report["coverage"]["skipped"] == [
        {"id": 'antenna:["gate1","li1"]', "reason": "missing_antenna_pdk"}
    ]
    assert report["coverage"]["inapplicable"] == [
        {"id": 'antenna:["gate0"]', "reason": "supply_net", "count": 2},
        {"id": 'antenna:["gate1","poly"]', "reason": "gate_reference_level"},
    ]
    assert "supply_net" in report["coverage"]["nothing_checked_reasons"]


def test_run_of_only_supply_gates_is_not_checked_for_that_reason(tmp_path):
    gds, spec = tmp_path / "tie.gds", tmp_path / "tie.erc.json"
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    _box(top, layout.layer(*POLY), (0, 0, 1, 0.5))
    _box(top, layout.layer(*LICON), (0.2, 0.1, 0.3, 0.4))
    _box(top, layout.layer(*LI1), (0, 0, 1713.7, 1))
    _text(top, layout.layer(*LI1_LABEL), "VPWR", 5, 0.5)
    layout.write(str(gds))
    _spec(spec, nets=[{"name": "VPWR", "kind": "supply"}])

    report = run_erc(str(gds), str(spec), pdk="sky130")

    assert report["status"] == "not_checked"
    assert report["coverage"]["checked"] == []
    assert report["coverage"]["skipped"] == []
    assert report["coverage"]["inapplicable"] == [
        {"id": 'antenna:["gate0"]', "reason": "supply_net", "count": 2}
    ]
    assert report["coverage"]["nothing_checked_reasons"] == ["supply_net"]
    assert report["erc_status"] == "clean"


def test_exemption_holds_with_active_layer_gate_area(tmp_path):
    """The issue's own stream graded gate area as `poly ∩ diff`
    (`stackup[0].active_layer`). The exemption is decided per net after that
    area is measured, so the exempt gate reports the true oxide area, not the
    raw poly bar -- and the same stream with no supply declaration is still
    the deterministic `violate`."""
    active = (65, 20)
    gds, spec = tmp_path / "tie.gds", tmp_path / "tie.erc.json"
    _fixture(gds, supply_labels=("D", "HI", "VPWR"))
    layout = kdb.Layout()
    layout.read(str(gds))
    top = layout.top_cell()
    # A 0.6 x 0.5 um diffusion window under each 1 x 0.5 um poly bar.
    _box(top, layout.layer(*active), (0.2, 0, 0.8, 0.5))
    _box(top, layout.layer(*active), (0.2, 5, 0.8, 5.5))
    layout.write(str(gds))

    def run(nets):
        _spec(spec, nets=nets)
        data = json.loads(spec.read_text())
        data["stackup"][0]["active_layer"] = "65/20"
        spec.write_text(json.dumps(data))
        return run_erc(str(gds), str(spec), pdk="sky130")

    exempt = run(SUPPLY)
    supply = _gate(exempt, "D")
    assert supply["gate_area_um2"] == pytest.approx(0.3)
    assert supply["antenna_verdict"] == "unchecked"
    assert supply["antenna_exemption"] == {"reason": "supply_net", "nets": ["VPWR"]}
    assert _gate(exempt, "SIG")["antenna_verdict"] == "pass"
    assert exempt["status"] == "clean"

    graded = run(None)
    supply = _gate(graded, "D")
    assert supply["gate_area_um2"] == pytest.approx(0.3)
    assert supply["antenna_verdict"] == "violate"
    assert "antenna_exemption" not in supply
    assert graded["status"] == "violations"


def test_findings_only_report_is_unchanged(tmp_path):
    """Nothing is graded under `--findings-only`, so there is nothing to
    exempt: every gate is `findings_only` skipped exactly as before."""
    report = _run(tmp_path, pdk=None, findings_only=True)

    assert all("antenna_exemption" not in g for g in report["gates"])
    assert report["coverage"]["skipped"] == [
        {"id": 'antenna:["gate0","li1"]', "reason": "findings_only"},
        {"id": 'antenna:["gate1","li1"]', "reason": "findings_only"},
    ]
    assert all(
        r["reason"] == "gate_reference_level"
        for r in report["coverage"]["inapplicable"]
    )
