"""Diode coverage follows the layout-side scope KLayout uses for a class pair."""

import pytest

from helpers.lvs_ideal_passive_fixtures import entries, property_names, run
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


def test_pair_uses_final_scope_after_an_alias_reenables_area(tmp_path):
    layout = ".subckt TOP A K\nD1 A K DA A=2P P=6U\n.ends\n"
    report = run(
        tmp_path,
        {"netlist": layout, "top": "TOP"},
        {"netlist": layout.replace(" DA ", " DB "), "top": "TOP"},
        device_class_pairs={"DA": "DB"},
        compare_parameters={"DA": ["A"], "db": [], "DB": ["A"]},
    )

    assert report["status"] == "match"
    assert report["counts"]["devices"]["matched"] == 1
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
    assert rows["DA"]["compared"] == ["A"]
    assert rows["DC"]["compared"] == []
    assert rows["DB"]["compared"] == []
    assert rows["DB"]["not_compared"] == [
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
