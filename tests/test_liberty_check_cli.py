"""`klt liberty check` (issue #9384): the standalone Liberty reader's CLI.

The checks run against hand-written Liberty and LEF text -- no PDK, no
design, no OpenROAD -- and the ``offline`` fixture makes that a property of
the test rather than an accident of the host: there is no PDK root to
resolve and no process the command could launch.
"""

from __future__ import annotations

import json

import pytest

from helpers.liberty_check_fixtures import (
    BUS_BIT_CELL,
    buffer_library,
    check,
    go_offline,
    library,
    vendor_library,
    write,
)
from klayout_tools.cli import main

_BUS_BITS = [f"D[{bit}]" for bit in range(8)]


@pytest.fixture
def offline(monkeypatch, tmp_path):
    go_offline(monkeypatch, tmp_path)


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_valid_library_passes_offline_and_leaves_the_input_alone(
    tmp_path, capsys, offline, fmt
):
    path = write(tmp_path, "inv.lib", library("inv"))
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    code, out, err = check(capsys, str(path), "--format", fmt)
    assert (code, err) == (0, "")
    if fmt == "text":
        assert out == "1 file(s) checked: pass\n"
    else:
        report = json.loads(out)
        assert report["schema_version"] == 1
        assert (report["status"], report["findings"]) == ("pass", [])
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_vendor_shaped_library_with_repeated_attributes_passes(
    tmp_path, capsys, offline, fmt
):
    """Valid Liberty that repeats ``voltage_map``, ``define*``, ``power_rail``,
    ``fanout_length``, ``wire_load_from_area`` and the cell-level ``pin_*`` /
    ``rail_connection`` attributes is not malformed: a library
    ``klt characterize`` never writes must not be reported as a syntax error."""
    path = write(tmp_path, "vendor.lib", vendor_library("vendor"))
    code, out, err = check(capsys, str(path), "--format", fmt)
    assert (code, err) == (0, "")
    if fmt == "text":
        assert out == "1 file(s) checked: pass\n"
    else:
        report = json.loads(out)
        assert (report["status"], report["findings"]) == ("pass", [])
        [record] = report["files"]
        assert record["status"] == "pass"
        assert record["library"] == "vendor"
        assert [cell["name"] for cell in record["cells"]] == ["dff"]


def test_a_repeated_singleton_next_to_repeatable_ones_is_still_one_finding(
    tmp_path, capsys, offline
):
    """The repeats above are accepted per group, not file-wide: a singleton
    repeated in the same library is the one finding."""
    text = vendor_library("vendor").replace(
        "  voltage_map (VGND, 0.0);\n",
        "  voltage_map (VGND, 0.0);\n  nom_voltage : 1.2;\n",
        1,
    )
    path = write(tmp_path, "vendor.lib", text)
    code, out, err = check(capsys, str(path), "--format", "json")
    assert (code, err) == (1, "")
    [finding] = json.loads(out)["findings"]
    assert finding["code"] == "syntax"
    assert finding["attribute"] == "nom_voltage"
    assert "duplicate attribute 'nom_voltage'" in finding["message"]


def test_report_records_header_pins_and_every_conditional_arc(
    tmp_path, capsys, offline
):
    path = write(tmp_path, "inv.lib", library("inv"))
    _, out, _ = check(capsys, str(path), "--format", "json")
    [record] = json.loads(out)["files"]
    assert (record["path"], record["library"], record["file_stem"]) == (
        str(path),
        "inv",
        "inv",
    )
    assert record["units"] == {
        "capacitive_load_unit": "1, pf",
        "leakage_power_unit": "1nW",
        "time_unit": "1ns",
        "voltage_unit": "1V",
    }
    assert record["nominal"] == {
        "nom_process": "1",
        "nom_temperature": "25",
        "nom_voltage": "1.8",
    }
    assert record["operating_conditions"] == {
        "default": "tt",
        "conditions": [
            {"name": "tt", "process": "1", "temperature": "25", "voltage": "1.8"}
        ],
    }
    [cell] = record["cells"]
    assert cell["name"] == "inv"
    assert [(pin["kind"], pin["name"]) for pin in cell["pins"]] == [
        ("pin", "A"),
        ("pin", "Y"),
        ("bus", "D"),
        ("pg_pin", "VPWR"),
        ("pg_pin", "VGND"),
    ]
    assert cell["pins"][2]["bits"] == _BUS_BITS[::-1]
    arcs = cell["timing"]
    assert [arc["pin"] for arc in arcs] == ["A", "Y", "Y", "D"]
    assert (arcs[0]["timing_type"], arcs[0]["when"]) == ("clear", "!A")
    assert arcs[3]["tables"] == [
        {
            "name": "rise_constraint(con)",
            "template": "con",
            "value_count": 3,
            "dimension": 1,
            "shape": [3, 1],
        }
    ]
    # Two conditional arcs on one pin pair stay two entries, told apart by `when`.
    assert [arc["when"] for arc in arcs[1:3]] == [None, "!A"]
    assert [arc["timing_sense"] for arc in arcs[1:3]] == [
        "negative_unate",
        "positive_unate",
    ]
    assert all(arc["related_pin"] == "A" for arc in arcs[1:3])
    tables = arcs[1]["tables"]
    assert [
        (table["name"], table["dimension"], table["shape"]) for table in tables
    ] == [
        ("cell_rise(tpl)", 2, [2, 2]),
        ("cell_fall(tpl)", 2, [2, 2]),
        ("rise_transition(scalar)", 0, [1, 1]),
    ]


def test_arcs_under_a_bus_or_bundle_member_pin_are_in_the_report(
    tmp_path, capsys, offline
):
    """``bus(D)/pin(D[0])/timing()`` is an arc like any other: it is listed,
    owned by the member pin, in document order with the bus's own arcs -- a
    report that drops it still says ``pass`` and nothing marks the gap."""
    path = write(tmp_path, "reg.lib", library("reg", BUS_BIT_CELL))
    code, out, err = check(capsys, str(path), "--format", "json")
    assert (code, err) == (0, "")
    report = json.loads(out)
    assert (report["status"], report["findings"]) == ("pass", [])
    [cell] = report["files"][0]["cells"]
    assert [
        (arc["pin"], arc["timing_type"], arc["when"]) for arc in cell["timing"]
    ] == [
        ("D", "setup_rising", None),
        ("D[0]", "hold_rising", "!EN"),
        ("D[0]", "hold_falling", None),
        ("D[1]", "hold_rising", None),
        ("D", "hold_falling", None),
        ("Q0", "rising_edge", None),
    ]
    # The member pins are an arc's owner, not extra pins of the cell.
    assert [(pin["kind"], pin["name"]) for pin in cell["pins"]] == [
        ("pin", "CLK"),
        ("bus", "D"),
        ("bundle", "Q"),
    ]
    assert cell["timing"][1]["tables"] == [
        {
            "name": "rise_constraint(con)",
            "template": "con",
            "value_count": 3,
            "dimension": 1,
            "shape": [3, 1],
        }
    ]
    assert cell["timing"][5]["tables"][0]["shape"] == [2, 2]


def test_a_nested_arc_and_its_table_finding_name_the_same_pin(
    tmp_path, capsys, offline
):
    """The inventory and the findings agree on who owns a bus-bit arc."""
    text = library("reg", BUS_BIT_CELL).replace(
        "timing_type : hold_rising;\n          rise_constraint (con) "
        "{ values (0.1, 0.2, 0.3); }",
        "timing_type : hold_rising;\n          rise_constraint (con) "
        "{ values (0.1, 0.2); }",
    )
    path = write(tmp_path, "reg.lib", text)
    code, out, _ = check(capsys, str(path), "--format", "json")
    report = json.loads(out)
    [finding] = report["findings"]
    assert (code, finding["code"], finding["pin"]) == (1, "table_shape", "D[1]")
    assert finding["group"] == (
        "library(reg)/cell(reg)/bus(D)/pin(D[1])/timing()/rise_constraint(con)"
    )
    [cell] = report["files"][0]["cells"]
    [arc] = [arc for arc in cell["timing"] if arc["pin"] == finding["pin"]]
    assert arc["tables"][0]["name"] == "rise_constraint(con)"


def test_bus_bits_follow_the_declared_type(tmp_path, capsys, offline):
    text = library("inv").replace(
        'bit_range : "[7:0]";\n    downto : true;', "downto : false;"
    )
    path = write(tmp_path, "inv.lib", text)
    _, out, _ = check(capsys, str(path), "--format", "json")
    [cell] = json.loads(out)["files"][0]["cells"]
    assert cell["pins"][2]["bits"] == _BUS_BITS
    path = write(
        tmp_path,
        "inv.lib",
        library("inv").replace("bus_type : bus8;", "bus_type : nope;"),
    )
    code, out, _ = check(capsys, str(path), "--format", "json")
    [finding] = json.loads(out)["findings"]
    assert (code, finding["code"]) == (1, "undefined_bus_type")
    assert finding["message"] == (
        "bus 'D' names bus_type 'nope', which the library does not define; "
        "its bits cannot be expanded"
    )
    assert (finding["cell"], finding["pin"]) == ("inv", "D")
    assert finding["group"] == "library(inv)/cell(inv)/bus(D)"


def test_library_name_must_match_the_file_stem(tmp_path, capsys, offline):
    path = write(tmp_path, "inv_tt.lib", library("inv"))
    code, out, _ = check(capsys, str(path), "--format", "json")
    [finding] = json.loads(out)["findings"]
    assert (code, finding["code"]) == (1, "library_name_mismatch")
    assert finding["message"] == "library 'inv' differs from the file stem 'inv_tt'"
    assert (finding["group"], finding["library"]) == ("library(inv)", "inv")
    code, out, _ = check(capsys, str(path))
    assert (code, out) == (
        1,
        "1 file(s) checked: fail\n"
        f"  library_name_mismatch  {path}: "
        "library 'inv' differs from the file stem 'inv_tt'\n",
    )


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize(
    "text, group",
    [
        ("library (inv) {\n  cell (inv) {\n    area : 1;\n  }\n", "library(inv)"),
        ("library (inv) {\n  cell (inv) {\n    area : 1;\n", "cell(inv)"),
        ("library (inv) {\n  cell (inv) {\n    area : 1.0\n  }\n}\n", "cell(inv)"),
        (
            "library (inv) {\n  cell (inv) {\n    area : 1.0\n"
            "    pin (A) { direction : input; }\n  }\n}\n",
            "cell(inv)",
        ),
        (
            "library (inv) {\n  capacitive_load_unit (1, pf)\n  cell (inv) { }\n}\n",
            "library(inv)",
        ),
        (
            "library (inv) {\n  cell (inv) {\n    area : 1;\n    area : 2;\n  }\n}\n",
            "cell(inv)",
        ),
        (
            "library (inv) {\n  cell (inv) {\n"
            "    pin (A) { capacitance (1); capacitance (2); }\n  }\n}\n",
            "pin(A)",
        ),
        ("cell (inv) { area : 1; }\n", None),
    ],
    ids=[
        "unclosed-library",
        "unclosed-cell",
        "simple-semicolon",
        "simple-semicolon-before-group",
        "complex-semicolon",
        "duplicate-simple",
        "duplicate-complex",
        "no-library",
    ],
)
def test_malformed_liberty_is_one_syntax_finding(
    tmp_path, capsys, offline, fmt, text, group
):
    path = write(tmp_path, "inv.lib", text)
    code, out, err = check(capsys, str(path), "--format", fmt)
    assert (code, err) == (1, "")
    if fmt == "json":
        report = json.loads(out)
        [finding] = report["findings"]
        [record] = report["files"]
        assert finding["code"] == "syntax"
        assert finding["group"] == group or finding["group"].endswith(f"/{group}")
        # The cell and pin are read off the group the parser error names.
        assert finding["cell"] == (
            "inv" if group not in (None, "library(inv)") else None
        )
        assert finding["pin"] == ("A" if group == "pin(A)" else None)
        assert (report["status"], record["status"]) == ("fail", "fail")
        assert "library" not in record
        message = finding["message"]
    else:
        # One line per finding, naming the input path and the group.
        [line] = out.splitlines()[1:]
        assert line.startswith(f"  syntax  {path}: ")
        message = line.partition(f"{path}: ")[2]
    if group is not None:
        assert group in message
    assert str(path) not in message


@pytest.mark.parametrize("name, value", [("noclose", '"A'), ("noopen", 'A"')])
def test_unmatched_quote_stops_only_its_file(tmp_path, capsys, offline, name, value):
    bad = write(tmp_path, f"{name}.lib", buffer_library(name, value))
    message = "unmatched double quote on line 7"
    code, out, err = check(capsys, str(bad))
    assert (code, err) == (1, "")
    assert out == f"1 file(s) checked: fail\n  syntax  {bad}: {message}\n"

    quoted = write(tmp_path, "quoted.lib", buffer_library("quoted", '"A"'))
    bare = write(tmp_path, "bare.lib", buffer_library("bare", "A"))
    code, out, err = check(capsys, str(bad), str(quoted), str(bare), "--format", "json")
    assert (code, err) == (1, "")
    report = json.loads(out)
    assert (report["status"], report["finding_count"]) == ("fail", 1)
    [finding] = report["findings"]
    assert (finding["path"], finding["code"]) == (str(bad), "syntax")
    assert finding["message"] == message
    failed, *controls = report["files"]
    assert failed == {"path": str(bad), "status": "fail", "finding_count": 1}
    assert [record["path"] for record in controls] == [str(quoted), str(bare)]
    for record in controls:
        assert record["status"] == "pass"
        assert record["cells"][0]["timing"][0]["related_pin"] == "A"


def test_batch_keeps_every_file_in_order_and_is_deterministic(
    tmp_path, capsys, offline
):
    good = write(tmp_path, "inv.lib", library("inv"))
    bad = write(tmp_path, "bad.lib", library("bad").replace("area : 1.0", "area 1.0"))
    missing = tmp_path / "missing.lib"
    args = (str(good), str(bad), str(missing), "--format", "json")
    first = check(capsys, *args)
    assert first == check(capsys, *args)
    code, out, err = first
    assert (code, err) == (1, "")
    report = json.loads(out)
    assert report["status"] == "fail"
    assert report["finding_count"] == len(report["findings"]) == 2
    assert [(f["path"], f["status"], f["finding_count"]) for f in report["files"]] == [
        (str(good), "pass", 0),
        (str(bad), "fail", 1),
        (str(missing), "fail", 1),
    ]
    assert [f["code"] for f in report["findings"]] == ["syntax", "unreadable"]
    assert "cells" in report["files"][0] and "cells" not in report["files"][2]
    code, out, _ = check(capsys, str(good), str(bad), str(missing))
    lines = out.splitlines()
    assert (code, lines[0]) == (1, "3 file(s) checked: fail")
    assert lines[1] == f"  syntax  {bad}: expected ':' or '(' after 'area', got '1.0'"
    assert lines[2].startswith(f"  unreadable  {missing}: could not read '{missing}': ")


def _lef(pins: list[str], macro: str = "inv") -> str:
    body = "".join(
        f"  PIN {name}\n    DIRECTION INPUT ;\n    USE SIGNAL ;\n  END {name}\n"
        for name in pins
    )
    return f"MACRO {macro}\n  CLASS CORE ;\n{body}END {macro}\n"


def test_matching_lef_passes_and_is_recorded_per_cell(tmp_path, capsys, offline):
    lib = write(tmp_path, "inv.lib", library("inv"))
    lef = write(tmp_path, "inv.lef", _lef(["A", "Y", "VPWR", "VGND", *_BUS_BITS]))
    code, out, err = check(capsys, str(lib), "--lef", str(lef), "--format", "json")
    assert (code, err) == (0, "")
    report = json.loads(out)
    assert report["lef"] == str(lef)
    assert report["files"][0]["cells"][0]["lef"] == {
        "macro": "inv",
        "liberty_only": [],
        "lef_only": [],
    }


@pytest.mark.parametrize("value", ['"A', 'A"'])
@pytest.mark.parametrize("with_lef", [False, True])
def test_unmatched_quote_precedes_bus_checks(
    tmp_path, capsys, offline, value, with_lef
):
    text = library("inv").replace('related_pin : "A";', f"related_pin : {value};", 1)
    lib = write(tmp_path, "inv.lib", text)
    lef = write(tmp_path, "inv.lef", _lef(["A", "Y", "VPWR", "VGND", *_BUS_BITS]))
    args = ["--lef", str(lef)] if with_lef else []
    code, out, err = check(capsys, str(lib), *args, "--format", "json")
    assert (code, err) == (1, "")
    [finding] = json.loads(out)["findings"]
    assert (finding["path"], finding["code"]) == (str(lib), "syntax")
    assert finding["message"] == "unmatched double quote on line 48"


def test_lef_pin_mismatch_reports_each_direction_separately(tmp_path, capsys, offline):
    lib = write(tmp_path, "inv.lib", library("inv"))
    lef = write(tmp_path, "inv.lef", _lef(["Y", "VPWR", "EXTRA", "D[0]", "D[1]"]))
    code, out, _ = check(capsys, str(lib), "--lef", str(lef), "--format", "json")
    assert code == 1
    report = json.loads(out)
    # A signal pin, the rest of the bus and the ground pin are only in Liberty.
    only_liberty = ["A", *_BUS_BITS[2:], "VGND"]
    assert report["files"][0]["cells"][0]["lef"] == {
        "macro": "inv",
        "liberty_only": only_liberty,
        "lef_only": ["EXTRA"],
    }
    liberty_only, lef_only = report["findings"]
    assert (liberty_only["code"], liberty_only["pins"]) == (
        "liberty_only_pins",
        only_liberty,
    )
    assert (lef_only["code"], lef_only["pins"]) == ("lef_only_pins", ["EXTRA"])
    for finding in report["findings"]:
        assert (finding["cell"], finding["lef"]) == ("inv", str(lef))
        assert finding["group"] == "library(inv)/cell(inv)"
    code, out, _ = check(capsys, str(lib), "--lef", str(lef))
    assert (code, len(out.splitlines())) == (1, 3)
    assert "cell(inv): pins only in Liberty: A, D[2], D[3]" in out
    assert "cell(inv): pins only in the LEF MACRO: EXTRA" in out


def test_lef_without_a_matching_cell_or_any_macro_is_a_finding(
    tmp_path, capsys, offline
):
    lib = write(tmp_path, "inv.lib", library("inv"))
    other = write(tmp_path, "other.lef", _lef(["A"], macro="nand2"))
    empty = write(tmp_path, "empty.lef", "VERSION 5.8 ;\nEND LIBRARY\n")
    code, out, _ = check(capsys, str(lib), "--lef", str(other), "--format", "json")
    [finding] = json.loads(out)["findings"]
    assert (code, finding["code"], finding["cell"]) == (1, "lef_cell_missing", "nand2")
    assert finding["message"] == "LEF MACRO 'nand2' has no cell in library 'inv'"
    assert finding["group"] == "library(inv)/cell(nand2)"
    code, out, _ = check(capsys, str(lib), "--lef", str(empty), "--format", "json")
    [finding] = json.loads(out)["findings"]
    assert (code, finding["code"]) == (1, "lef_no_macro")
    assert finding["message"] == f"LEF '{empty}' declares no MACRO"


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_unreadable_lef_is_an_error_with_no_report(tmp_path, capsys, offline, fmt):
    lib = write(tmp_path, "inv.lib", library("inv"))
    missing = tmp_path / "absent.lef"
    code, out, err = check(capsys, str(lib), "--lef", str(missing), "--format", fmt)
    assert code == 1 and out == ""
    if fmt == "json":
        error = json.loads(err)["error"]
        assert error["command"] == "liberty check"
        assert f"could not read LEF '{missing}'" in error["message"]
    else:
        assert err.startswith(f"klt liberty check: could not read LEF '{missing}': ")
        assert "No such file or directory" in err and err.endswith("\n")


def test_a_liberty_path_that_is_a_directory_is_unreadable(tmp_path, capsys, offline):
    code, out, _ = check(capsys, str(tmp_path), "--format", "json")
    [finding] = json.loads(out)["findings"]
    assert (code, finding["code"]) == (1, "unreadable")


def test_bare_liberty_group_reports_usage(capsys):
    assert main(["liberty"]) == 2
    assert "check" in capsys.readouterr().err


def test_check_without_files_is_a_usage_error():
    with pytest.raises(SystemExit) as usage:
        main(["liberty", "check"])
    assert usage.value.code == 2
