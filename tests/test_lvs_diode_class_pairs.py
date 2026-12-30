"""Diode coverage follows the layout-side scope KLayout uses for a class pair."""

import klayout.db as kdb
import pytest

from helpers.lvs_ideal_passive_fixtures import entries, property_names, run
from klayout_tools import lvs
from test_lvs_layout_form_netgen import validate_schema


@pytest.mark.parametrize(
    ("unused", "scope", "errors"),
    [
        (".subckt UNUSED A K\nD0 A K DB A=1P P=6U\n.ends\n", [], set()),
        ("", ["A", "P"], {"a", "p"}),
    ],
    ids=["same-name-class-outside-top", "scope-reaches-paired-layout-class"],
)
def test_reference_row_uses_the_participating_layout_partner(
    tmp_path, unused, scope, errors
):
    layout = ".subckt TOP A K\nD1 A K DA A=2P P=6U\n.ends\n" + unused
    reference = ".subckt TOP A K\nD1 A K DB A=90P P=100U\n.ends\n"
    report = run(
        tmp_path,
        {"netlist": layout, "top": "TOP"},
        {"netlist": reference, "top": "TOP"},
        device_class_pairs={"da": "db"},
        compare_parameters={"DB": ["A", "P"]},
    )

    assert report["status"] == ("mismatch" if errors else "match")
    assert report["error_count"] == len(errors)
    assert report["counts"]["devices"]["matched"] == (0 if errors else 1)
    assert property_names(report) == errors
    rows = {row["class"]: row for row in report["device_parameter_coverage"]}
    assert set(rows) == {"DA", "DB"}
    assert [(r["layout_devices"], r["reference_devices"]) for r in rows.values()] == [
        (1, 0),
        (0, 1),
    ]
    for row in rows.values():
        assert row["compared"] == scope
        assert row["not_compared"] == [
            {"parameter": p, "reason": "secondary"}
            for p in ("A", "P")
            if p not in scope
        ]
    warnings = entries(report, "device.geometry_not_compared")
    assert [w["device"]["class"] for w in warnings] == ([] if scope else ["DA", "DB"])
    for warning in warnings:
        assert warning["details"]["not_compared_parameters"] == ["A", "P"]


@pytest.mark.parametrize("reference_area", [2, 90], ids=["equal", "unequal"])
def test_pair_uses_final_scope_after_an_alias_reenables_area(tmp_path, reference_area):
    layout = ".subckt TOP A K\nD1 A K DA A=2P P=6U\n.ends\n"
    report = run(
        tmp_path,
        {"netlist": layout, "top": "TOP"},
        {
            "netlist": f".subckt TOP A K\nD1 A K DB A={reference_area}P P=6U\n.ends\n",
            "top": "TOP",
        },
        device_class_pairs={"DA": "DB"},
        compare_parameters={"DA": ["A"], "db": [], "DB": ["A"]},
    )

    # Area ends up enabled, so nothing may call it excluded and a difference
    # is a property error rather than unmatched devices and nets.
    differs = reference_area != 2
    assert report["status"] == ("mismatch" if differs else "match")
    assert property_names(report) == ({"a"} if differs else set())
    assert report["error_count"] == int(differs)
    assert entries(report, "device.parameter_excluded") == []
    for row in report["device_parameter_coverage"]:
        assert row["compared"] == ["A"]
        assert row["not_compared"] == [{"parameter": "P", "reason": "secondary"}]


def test_reference_diode_has_two_layout_partners_with_different_scopes(tmp_path):
    def circuit(first_class, second_class, second_area):
        return (
            ".subckt TOP A K B\n"
            f"D1 A K {first_class} A=1P P=6U\n"
            f"D2 K B {second_class} A={second_area}P P=8U\n.ends\n"
        )

    report = run(
        tmp_path,
        {"netlist": circuit("DA", "DC", 2), "top": "TOP"},
        {"netlist": circuit("DB", "DB", 90), "top": "TOP"},
        device_class_pairs={"DA": "DB", "DC": "DB"},
        compare_parameters={"DA": ["A"]},
    )

    assert report["status"] == "match"
    assert report["counts"]["devices"]["matched"] == 2
    validate_schema(report)
    rows = {row["class"]: row for row in report["device_parameter_coverage"]}
    # DC's area is 2 versus 90 and the run matches with DA scoped, so DA's
    # own row may not claim the area either.
    for row in rows.values():
        assert row["compared"] == []
        assert row["not_compared"] == [
            {
                "parameter": "A",
                "reason": "varies_by_layout_class",
                "by_layout_class": {"DA": "compared", "DC": "secondary"},
            },
            {"parameter": "P", "reason": "secondary"},
        ]
    warnings = {
        w["device"]["class"]: w for w in entries(report, "device.geometry_not_compared")
    }
    assert warnings["DB"]["details"]["not_compared_parameters"] == ["A", "P"]
    assert "scope of each layout class" in warnings["DB"]["description"]
    assert (
        "No parameter of this class was compared at all"
        not in warnings["DB"]["description"]
    )


def _two_diodes(first, second, first_area):
    return (
        ".subckt TOP A K B\n"
        f"D1 A K {first} A={first_area}P P=6U\n"
        f"D2 K B {second} A=4P P=6U\n.ends\n"
    )


@pytest.mark.parametrize(
    ("scope", "by_class", "errors"),
    [
        ({"DC": ["A"]}, {"DA": "secondary", "DC": "compared"}, 0),
        ({"DA": ["A"]}, {"DA": "compared", "DC": "secondary"}, 1),
    ],
    ids=["only-DC-scoped", "only-DA-scoped"],
)
def test_no_row_claims_a_scope_klayout_may_not_apply(tmp_path, scope, by_class, errors):
    # KLayout applies one grouped class's flags to every pair: DC's own flag
    # does not catch DC's 2-versus-90 area, DA's does.
    report = run(
        tmp_path,
        {"netlist": _two_diodes("DC", "DA", 2), "top": "TOP"},
        {"netlist": _two_diodes("DB", "DB", 90), "top": "TOP"},
        device_class_pairs={"DA": "DB", "DC": "DB"},
        compare_parameters=scope,
    )

    assert report["error_count"] == errors
    validate_schema(report)
    rows = report["device_parameter_coverage"]
    assert sorted(row["class"] for row in rows) == ["DA", "DB", "DC"]
    for row in rows:
        assert row["compared"] == []
        assert row["not_compared"][0] == {
            "parameter": "A",
            "reason": "varies_by_layout_class",
            "by_layout_class": by_class,
        }
    warnings = entries(report, "device.geometry_not_compared")
    assert [w["device"]["class"] for w in warnings] == ["DA", "DB", "DC"]
    for warning in warnings:
        assert "does not guarantee which one applies" in warning["description"]
        assert "for every grouped layout class" in warning["description"]


def test_documented_gate_sees_crossed_pairs_scoped_differently(tmp_path):
    report = run(
        tmp_path,
        {"netlist": _two_diodes("DA", "DB", 2), "top": "TOP"},
        {"netlist": _two_diodes("DB", "DA", 2), "top": "TOP"},
        device_class_pairs={"DA": "DB", "DB": "DA"},
        compare_parameters={"DA": ["A"], "DB": ["P"]},
    )

    assert report["counts"]["devices"]["matched"] == 2
    validate_schema(report)
    # The filter in docs/cli/lvs.md, 'Gating on "what was not verified"'.
    unverified = [
        p["parameter"]
        for c in report["device_parameter_coverage"]
        for p in c["not_compared"]
        if p["reason"] in ("secondary", "varies_by_layout_class")
    ]
    assert unverified == ["A", "P", "A", "P"]


@pytest.mark.parametrize(
    "layout_classes",
    [("DA", "DC"), ("DC", "DA")],
    ids=["plain-first", "extended-first"],
)
def test_group_discloses_parameter_declared_by_only_one_layout_class(
    tmp_path, monkeypatch, layout_classes
):
    # A deck can extend a diode with a parameter that a plain SPICE diode lacks.
    read_netlist = lvs.read_netlist

    def read_with_deck_parameter(netlist, path, reader):
        read_netlist(netlist, path, reader)
        extended = netlist.device_class_by_name("DC")
        if extended is not None:
            extended.add_parameter(
                kdb.DeviceParameterDefinition("PERIM2", "Second perimeter", 0.0, False)
            )

    monkeypatch.setattr(lvs, "read_netlist", read_with_deck_parameter)
    report = run(
        tmp_path,
        {"netlist": _two_diodes("DA", "DC", 2), "top": "TOP"},
        {"netlist": _two_diodes("DB", "DB", 2), "top": "TOP"},
        device_class_pairs=dict.fromkeys(layout_classes, "DB"),
        compare_parameters={"DA": ["A"], "DC": ["A"]},
    )

    assert report["status"] == "match"
    rows = report["device_parameter_coverage"]
    assert [row["class"] for row in rows] == ["DA", "DB", "DC"]
    for row in rows:
        assert row["compared"] == ["A"]
        assert row["not_compared"] == [
            {"parameter": "P", "reason": "secondary"},
            {
                "parameter": "PERIM2",
                "reason": "varies_by_layout_class",
                "by_layout_class": {"DA": "not_declared", "DC": "secondary"},
            },
        ]
    warnings = entries(report, "device.geometry_not_compared")
    assert [w["device"]["class"] for w in warnings] == ["DA", "DB", "DC"]
    for warning in warnings:
        assert warning["details"]["not_compared_parameters"] == ["P", "PERIM2"]
        assert "declared by all members" in warning["description"]
    validate_schema(report)


# `device_class_pairs` can spell unrelated classes alike: here layout `DB` pairs
# with reference `DC`, while reference `DB` pairs with layout `DA`.
_CROSSED_PAIRS = {"DA": "DB", "DB": "DC"}


def _crossed_run(tmp_path, layout_cards, reference_cards, scopes):
    netlist = ".subckt TOP A K B\n{}\n.ends\n"
    return run(
        tmp_path,
        {"netlist": netlist.format(layout_cards), "top": "TOP"},
        {"netlist": netlist.format(reference_cards), "top": "TOP"},
        device_class_pairs=_CROSSED_PAIRS,
        compare_parameters=scopes,
    )


@pytest.mark.parametrize(
    ("layout", "reference", "scopes", "errors", "row"),
    [
        (
            "R1 A K 1000 DB L=2U W=1U\nR2 K B 4000 DA L=4U W=1U",
            "R1 A K 9000 DC L=4U W=1U\nR2 K B 4000 DB L=4U W=1U",
            {"DB": ["L"], "DA": ["R"]},
            {"l_um"},
            (["L"], {"parameter": "R", "reason": "compare_parameters"}),
        ),
        (
            "D1 A K DB A=1P P=6U\nD2 K B DA A=2P P=8U",
            "D1 A K DC A=9P P=7U\nD2 K B DB A=2P P=8U",
            {"DB": ["P"], "DA": ["A"]},
            {"p"},
            None,
        ),
        (
            "R1 A K 1000 DB L=2U W=1U\nR2 K B 4000 DA L=4U W=1U",
            "R1 A K 9000 DC L=4U W=1U\nR2 K B 4000 DB L=4U W=1U",
            {"DA": ["R"]},
            {"r", "l_um"},
            (["R"], {"parameter": "L", "reason": "secondary"}),
        ),
    ],
    ids=["resistor", "diode", "reference-only-scope"],
)
def test_same_spelled_classes_keep_their_own_exclusions(
    tmp_path, layout, reference, scopes, errors, row
):
    report = _crossed_run(tmp_path, layout, reference, scopes)

    assert report["status"] == "mismatch"
    assert property_names(report) == errors
    assert report["error_count"] == len(errors)
    if row:
        compared, uncompared = row
        rows = {r["class"]: r for r in report["device_parameter_coverage"]}
        assert rows["DB"]["compared"] == compared
        assert uncompared in rows["DB"]["not_compared"]
    validate_schema(report)
