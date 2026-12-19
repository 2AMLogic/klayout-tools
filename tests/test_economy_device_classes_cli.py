"""The ``klt economy --device-classes`` flag, map and output contract (issue
#8990): the block is opt-in, the flag combinations are usage errors, a
malformed map gets the standard error envelope, and text prints the
partition as a table.

What the six classes hold lives in
``tests/test_economy_device_classes.py``; the fixtures are shared from
``helpers/economy_device_class_fixtures.py``.
"""

import json

import pytest

from helpers.economy_device_class_fixtures import (
    ARBITRARY,
    BARE,
    BASE_REPORT_KEYS,
    ORACLE,
    POLY,
    REPRO,
    REPRO_MAP,
    SKY130,
    SKY130_MAP,
    block_via_map,
    classes_through,
    layout,
    partition,
    run_economy,
    write_map,
)
from klayout_tools.cli import main
from klayout_tools.economy import EconomyError, economy_report
from klayout_tools.economy_device_classes import resolve_device_class_spec


def _R(**fields: object) -> dict:
    """One ``resistors[]`` map entry: a marked gate."""
    return {"body": "2/0", "marker": "4/0", **fields}


def _C(**fields: object) -> dict:
    """One ``capacitors[]`` map entry: a mark over a met1 plate."""
    return {"top_plate": "5/0", "bottom_plate": "3/0", **fields}


# --- opt-in: nothing changes without the flag --------------------------------


def test_without_the_flag_the_report_is_unchanged(tmp_path):
    gds = tmp_path / "repro.gds"
    layout(SKY130, *REPRO).write(str(gds))
    map_path = write_map(tmp_path, SKY130_MAP)

    plain = economy_report(str(gds))
    assert "device_classes" not in plain
    # A layer source named without --device-classes is refused, never ignored.
    with pytest.raises(EconomyError, match="--deck requires --device-classes"):
        economy_report(str(gds), deck="sky130")
    with pytest.raises(EconomyError, match="--device-class-map requires"):
        economy_report(str(gds), device_class_map=str(map_path))
    with pytest.raises(EconomyError, match="requires exactly one"):
        economy_report(str(gds), device_classes=True)

    with_block = economy_report(str(gds), device_classes=True, deck="sky130")
    assert set(with_block) - set(plain) == {"device_classes"}
    assert {k: v for k, v in with_block.items() if k != "device_classes"} == plain
    # The guard holds for a library caller that skips the flag check.
    with pytest.raises(EconomyError, match="requires exactly one"):
        resolve_device_class_spec(None, None)


def test_device_classes_block_is_opt_in_over_the_cli(tmp_path, capsys):
    """Without ``--device-classes`` the JSON report carries exactly the keys
    it carried before the block existed and the text output never mentions
    it; with the flag the block is the only key added, every other value is
    the same, and the text output carries the table."""
    gds = tmp_path / "leaf.gds"
    layout(ARBITRARY, *REPRO).write(str(gds))
    map_path = write_map(tmp_path, REPRO_MAP)

    assert main(["economy", str(gds), "--format", "json"]) == 0
    plain = json.loads(capsys.readouterr().out)
    assert set(plain) == BASE_REPORT_KEYS
    assert main(["economy", str(gds)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert not any(line.startswith("device_classes") for line in lines)
    assert not any(line.startswith("class ") for line in lines)

    flagged = ["--device-classes", "--device-class-map", str(map_path)]
    assert main(["economy", str(gds), *flagged, "--format", "json"]) == 0
    with_block = json.loads(capsys.readouterr().out)
    assert set(with_block) - set(plain) == {"device_classes"}
    assert {k: v for k, v in with_block.items() if k != "device_classes"} == plain
    assert with_block["device_classes"]["sums_to_total"] is True
    assert main(["economy", str(gds), *flagged]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("device_classes:") for line in lines)
    assert ["class", "area_um2", "pct_of_bbox"] in [line.split() for line in lines]


@pytest.mark.parametrize(
    "extra,message",
    [
        (
            ["--device-classes"],
            "--device-classes requires exactly one of --deck or --device-class-map",
        ),
        (["--deck", "sky130"], "--deck requires --device-classes"),
        (
            ["--device-class-map", "m.json"],
            "--device-class-map requires --device-classes",
        ),
        (
            ["--deck", "sky130", "--device-class-map", "m.json"],
            "--device-classes takes exactly one of --deck or --device-class-map, "
            "not both",
        ),
        (
            ["--device-classes", "--deck", "sky130", "--device-class-map", "m.json"],
            "--device-classes takes exactly one of --deck or --device-class-map, "
            "not both",
        ),
    ],
)
def test_flag_combinations_are_usage_errors(tmp_path, capsys, extra, message):
    gds = tmp_path / "repro.gds"
    layout(ARBITRARY, *REPRO).write(str(gds))

    rc, payload = run_economy(gds, capsys, *extra)

    assert rc == 2
    assert payload["error"] == {"command": "economy", "message": message}


def test_unknown_deck_is_a_clean_error(tmp_path, capsys):
    gds = tmp_path / "repro.gds"
    layout(ARBITRARY, *REPRO).write(str(gds))

    rc, payload = run_economy(gds, capsys, "--device-classes", "--deck", "nope")

    assert rc == 1
    assert "unknown deck 'nope'" in payload["error"]["message"]


# --- map validation ----------------------------------------------------------


@pytest.mark.parametrize(
    "content,fragment",
    [
        (None, "spec file not found"),
        ("not json", "not valid JSON"),
        ("[]", "must be a JSON object"),
        ({}, "active is required"),
        ({"active": "1/0"}, "poly is required"),
        ({"active": "1/0", "poly": "2/0"}, "conductors is required"),
        ({**BARE, "active": 1}, "active must be '<layer>/<datatype>'"),
        ({**BARE, "conductors": "3/0"}, "conductors must be an array of"),
        ({**BARE, "conductors": ["3"]}, "conductors[0] must be"),
        ({**BARE, "tap": 7}, "tap must be"),
        ({**BARE, "metals": []}, "unknown field 'metals'"),
        ({**BARE, "resistors": {}}, "resistors must be an array of JSON objects"),
        ({**BARE, "resistors": [7]}, "resistors[0] must be a JSON object"),
        ({**BARE, "resistors": [{"body": "2/0"}]}, "resistors[0].marker is required"),
        ({**BARE, "resistors": [_R(marker="x")]}, "resistors[0].marker must be"),
        ({**BARE, "resistors": [_R(requires="5/0")]}, "requires must be an array"),
        ({**BARE, "resistors": [_R(excludes=[8])]}, "excludes[0] must be"),
        ({**BARE, "resistors": [_R(topology="x")]}, "topology must be one of overlap"),
        ({**BARE, "resistors": [_R(rho=1)]}, "unknown field 'resistors[0].rho'"),
        ({**BARE, "capacitors": [{"top_plate": "5/0"}]}, "bottom_plate is required"),
        ({**BARE, "capacitors": [_C(n=1)]}, "unknown field 'capacitors[0].n'"),
    ],
)
def test_malformed_maps_give_the_error_envelope(tmp_path, capsys, content, fragment):
    gds = tmp_path / "repro.gds"
    layout(ARBITRARY, *REPRO).write(str(gds))

    rc, error = block_via_map(tmp_path, gds, capsys, content)

    assert rc == 1
    assert error["command"] == "economy"
    assert fragment in error["message"]


def test_map_accepts_a_comment_and_null_optionals(tmp_path, capsys):
    """``capacitors: null`` declares no capacitor family: the lower plate
    (100) is routing and its top-plate mark (not a conductor) is spacing."""
    data = {
        **REPRO_MAP,
        "tap": None,
        "_comment": "two conductor levels",
        "resistors": [_R(requires=None, excludes=None, topology=None)],
        "capacitors": None,
    }

    classes = classes_through(tmp_path, capsys, data, *REPRO)

    assert classes == pytest.approx(
        partition(mos=20, resistor=40, tap=20, routing=204, spacing=2916)
    )


# --- text format -------------------------------------------------------------


def test_text_output_prints_the_partition_with_a_total_row(tmp_path, capsys):
    gds = tmp_path / "repro.gds"
    layout(ARBITRARY, *REPRO).write(str(gds))
    map_path = write_map(tmp_path, REPRO_MAP)

    rc = main(
        ["economy", str(gds), "--device-classes", "--device-class-map", str(map_path)]
    )
    rows = [line.split() for line in capsys.readouterr().out.splitlines()]

    assert rc == 0
    assert ["class", "area_um2", "pct_of_bbox"] in rows
    table = {row[0]: row[1:] for row in rows if row and row[0] in (*ORACLE, "total")}
    assert list(table) == [*ORACLE, "total"]
    for name, area in ORACLE.items():
        assert float(table[name][0]) == pytest.approx(area)
        assert float(table[name][1]) == pytest.approx(100.0 * area / 3200.0, abs=0.01)
    assert float(table["total"][0]) == pytest.approx(3200.0)
    assert float(table["total"][1]) == pytest.approx(100.0)


def test_zero_area_bbox_prints_no_percentage(tmp_path, capsys):
    gds = tmp_path / "sliver.gds"
    layout(ARBITRARY, (POLY, 0, 0, 0, 10)).write(str(gds))
    map_path = write_map(tmp_path, REPRO_MAP)

    rc = main(
        ["economy", str(gds), "--device-classes", "--device-class-map", str(map_path)]
    )
    out = capsys.readouterr().out

    assert rc == 0
    assert "sums_to_total=True" in out
    assert [line.split() for line in out.splitlines() if line.startswith("total")] == [
        ["total", "0.000", "-"]
    ]
