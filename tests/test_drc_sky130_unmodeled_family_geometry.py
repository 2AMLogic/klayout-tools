"""MiM native-rule reconciliation and marker-over-context boundary regressions."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from test_drc_sky130_unmodeled_families import (
    _APPLICABLE,
    _FAMILY_RECORD_PREFIX,
    CAPM,
    CAPM2,
    DIFF,
    HVI,
    MET3,
    MET4,
    TAP,
    _family_skips,
    _run,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize(
    ("family", "via", "upper_metal", "via_size", "curated_rules", "missing_rules"),
    [
        (
            "capm",
            (70, 44),
            MET4,
            200,
            {
                "capm.width.1",
                "capm.space.1",
                "met3.enclosing.capm.1",
                "capm.enclosing.via3.1",
                "capm.separation.via3.1",
            },
            {
                "capm.10",
                "capm.11",
                "capm.2b",
                "capm.2b_a",
                "capm.3 (sky130A.lydrc)",
                "capm.4 (sky130A.lydrc)",
                "capm.5 (sky130A.lydrc)",
                "capm.6",
                "capm.7",
                "capm.8",
            },
        ),
        (
            "cap2m",
            (71, 44),
            (72, 20),
            800,
            {
                "capm2.width.1",
                "capm2.space.1",
                "met4.enclosing.capm2.1",
                "capm2.enclosing.via4.1",
                "capm2.separation.via4.1",
            },
            {"cap2m.11", "cap2m.2b", "cap2m.2b_a", "cap2m.3"},
        ),
    ],
)
def test_mim_landing_checks_are_distinct_from_missing_native_rules(
    tmp_path, family, via, upper_metal, via_size, curated_rules, missing_rules
):
    shapes = _APPLICABLE[family][0] + [
        (via, kdb.Box(1000, 1000, 1000 + via_size, 1000 + via_size)),
        (upper_metal, kdb.Box(0, 0, 4000, 4000)),
    ]
    report = _run(tmp_path, family, {"TOP": shapes}, top="TOP")

    assert report["status"] == "clean_partial", report["rule_counts"]
    assert curated_rules <= set(report["coverage"]["checked"])
    (record,) = _family_skips(report)
    assert record["count"] == len(missing_rules)
    missing_ids = record["missing"][0].split("Not transcribed: ")[1].removesuffix(".")
    assert set(missing_ids.split(", ")) == missing_rules


@pytest.mark.parametrize(
    ("family", "marker", "context"),
    [
        ("hvi", HVI, DIFF),
        ("hvi", HVI, TAP),
        ("capm", CAPM, MET3),
        ("cap2m", CAPM2, MET4),
    ],
)
@pytest.mark.parametrize(
    ("x", "y", "overlap"), [(2000, 0, False), (2000, 2000, False), (1995, 1995, True)]
)
def test_family_requires_positive_area_overlap(
    tmp_path, family, marker, context, x, y, overlap
):
    shapes = [
        (context, kdb.Box(0, 0, 2000, 2000)),
        (marker, kdb.Box(x, y, x + 2000, y + 2000)),
    ]
    report = _run(tmp_path, family, {"TOP": shapes}, top="TOP")

    assert [r["id"] for r in _family_skips(report)] == (
        [f'{_FAMILY_RECORD_PREFIX}["{family}"]'] if overlap else []
    )
    if family == "hvi":
        assert report["status"] == ("clean_partial" if overlap else "clean")
        assert report["coverage"]["voltage_domain_warnings"]
    else:
        # The ordinary MiM enclosure rule can still fire on these shapes.
        assert report["status"] == "violations"
