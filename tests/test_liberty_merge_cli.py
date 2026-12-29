"""``klt liberty merge`` (issue #11916): a standalone ``.lib`` from existing ones.

``data/liberty_merge/{inv_demo,nand2_demo}.lib`` are the unedited outputs of
two separate characterization runs of one request, so their banners and
``comment`` attributes each list only their own cell::

    klt characterize examples/characterize/request-batch.json --cell <cell> \\
        --outdir <dir> --lib <cell>.lib

The ``offline`` fixture makes "no PDK, no netlist, no simulator" a property of
the test rather than an accident of the host.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from helpers.liberty_check_fixtures import go_offline
from klayout_tools import liberty_merge
from klayout_tools.cli import main
from klayout_tools.liberty_parse import parse_liberty

_DATA = Path(__file__).parent / "data" / "liberty_merge"
_INV = (_DATA / "inv_demo.lib").read_text(encoding="utf-8")
_NAND = (_DATA / "nand2_demo.lib").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    go_offline(monkeypatch, tmp_path)
    monkeypatch.setenv(liberty_merge.CACHE_ENV, str(tmp_path / "cache"))


@pytest.fixture
def libs(tmp_path):
    """Writable copies of the two characterization outputs."""
    return _write(tmp_path, "inv_demo.lib", _INV), _write(
        tmp_path, "nand2_demo.lib", _NAND
    )


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _merge(capsys, *paths: Path, output: Path, fmt: str = "json"):
    code = main(
        ["liberty", "merge", *map(str, paths), "-o", str(output), "--format", fmt]
    )
    out, err = capsys.readouterr()
    return code, out, err


def _edit(text: str, old: str, new: str, *, count: int = 1) -> str:
    assert old in text
    return text.replace(old, new, count)


def _cells(path: Path) -> dict:
    library = parse_liberty(str(path), strict=True)
    return {cell.args[0]: cell for cell in library.children("cell")}


def test_two_characterization_outputs_merge_into_one_library(tmp_path, capsys, libs):
    inv, nand = libs
    before = (_sha(inv), _sha(nand))
    output = tmp_path / "out" / "combined.lib"

    code, out, err = _merge(capsys, inv, nand, output=output)

    assert (code, err) == (0, "")
    assert (_sha(inv), _sha(nand)) == before
    report = json.loads(out)
    assert report["schema_version"] == 1
    assert report["status"] == "merged"
    assert report["library"] == "combined"
    assert report["cells"] == ["inv_demo", "nand2_demo"]
    assert report["cell_count"] == 2
    assert report["output_sha256"] == _sha(output)
    assert [entry["sha256"] for entry in report["inputs"]] == list(before)

    # One library; every cell's parsed content, table indices and values
    # included, is its source's.
    merged = _cells(output)
    assert merged == {**_cells(inv), **_cells(nand)}
    assert list(merged) == ["inv_demo", "nand2_demo"]
    assert output.read_text(encoding="utf-8").count("library (") == 1
    assert main(["liberty", "check", str(output)]) == 0
    capsys.readouterr()


def test_generated_provenance_describes_the_whole_output(tmp_path, capsys, libs):
    output = tmp_path / "combined.lib"
    assert _merge(capsys, *libs, output=output)[0] == 0
    text = output.read_text(encoding="utf-8")

    expected = (
        "Merged by `klt liberty merge` from inv_demo.lib, nand2_demo.lib. "
        "2 cell(s): inv_demo, nand2_demo."
    )
    assert parse_liberty(str(output)).attributes["comment"] == expected
    assert text.startswith(f"/*\n * {expected}\n */\n")
    assert "klt characterize" not in text
    assert "1 cell(s)" not in text
    assert str(tmp_path) not in text  # basenames only: no host paths


def test_a_merged_library_can_take_more_cells(tmp_path, capsys, libs):
    first = tmp_path / "two.lib"
    assert _merge(capsys, *libs, output=first)[0] == 0
    third = _write(
        tmp_path, "nand2b.lib", _edit(_NAND, "cell (nand2_demo)", "cell (nand2b)")
    )
    output = tmp_path / "three.lib"

    assert _merge(capsys, first, third, output=output)[0] == 0

    text = output.read_text(encoding="utf-8")
    assert list(_cells(output)) == ["inv_demo", "nand2_demo", "nand2b"]
    assert "3 cell(s): inv_demo, nand2_demo, nand2b." in text
    assert "2 cell(s)" not in text


def test_text_format_and_replacing_an_earlier_output(tmp_path, capsys, libs):
    output = _write(tmp_path, "combined.lib", "stale\n")
    code, out, err = _merge(capsys, *libs, output=output, fmt="text")
    assert (code, err) == (0, "")
    assert out == f"merged 2 file(s), 2 cell(s): {output}\n"
    assert list(_cells(output)) == ["inv_demo", "nand2_demo"]
    assert not list(tmp_path.glob("*.tmp"))


def test_other_comments_and_one_sided_templates_are_carried(tmp_path, capsys):
    notice = "/* Copyright Example. SPDX-License-Identifier: Apache-2.0 */\n"
    hand_noted, count = re.subn(
        r'(?m)^  comment : ".*";$', '  comment : "hand note";', _INV
    )
    assert count == 1
    inv = _write(tmp_path, "a.lib", notice + hand_noted)
    extra = (
        "  lu_table_template (second_only) {\n"
        "    variable_1 : input_net_transition;\n"
        '    index_1 ("1, 2");\n'
        "  }\n"
    )
    nand = tmp_path / "b.lib"
    nand.write_bytes(
        (notice + _edit(_NAND, "  cell (", extra + "  cell ("))
        .replace("\n", "\r\n")
        .encode()
    )
    output = tmp_path / "library.v2.lib"

    assert _merge(capsys, inv, nand, output=output)[0] == 0

    text = output.read_text(encoding="utf-8")
    assert text.count("SPDX-License-Identifier") == 1
    assert "hand note" not in text
    assert "\r" not in text
    library = parse_liberty(str(output), strict=True)
    assert library.args == ["library.v2"]
    templates = [g.args[0] for g in library.children("lu_table_template")]
    assert templates == ["klt_char_template", "second_only"]


def test_a_stem_that_is_no_identifier_is_quoted(tmp_path, capsys, libs):
    output = tmp_path / "cells-tt.lib"
    assert _merge(capsys, *libs, output=output)[0] == 0
    assert 'library ("cells-tt") {' in output.read_text(encoding="utf-8")
    assert main(["liberty", "check", str(output)]) == 0
    capsys.readouterr()


# The second input's last cell and library closing braces.
_END = "  }\n}\n"


def _after_last_cell(declaration: str) -> str:
    return f"  }}\n  {declaration} {{ area : 9; }}\n}}\n"


_TEMPLATE_HEAD = """lu_table_template (klt_char_template) {
    variable_1 : input_net_transition;
    variable_2 : total_output_net_capacitance;
    index_1 ("0.02, 0.08, 0.24");
"""


# Each edit changes the second input only; the diagnostic must name the conflict.
_CONFLICTS = {
    "unit": ('time_unit : "1ns"', 'time_unit : "1ps"', "'time_unit' differs"),
    "operating-condition": (
        "    voltage : 1.8;",
        "    voltage : 1.62;",
        "'operating_conditions(tt_1p80V_25C)' differs",
    ),
    "threshold": (
        "input_threshold_pct_rise : 50;",
        "input_threshold_pct_rise : 40;",
        "'input_threshold_pct_rise' differs",
    ),
    "slew-limit": (
        "default_max_transition : 0.24;",
        "default_max_transition : 0.3;",
        "'default_max_transition' differs",
    ),
    "template-definition": (
        "variable_1 : input_net_transition;",
        "variable_1 : total_output_net_capacitance;",
        "template 'klt_char_template' differs",
    ),
    "template-axis": (
        'index_1 ("0.02, 0.08, 0.24");',
        'index_1 ("0.02, 0.08, 0.3");',
        "template 'klt_char_template' differs",
    ),
    "duplicate-cell": (
        "cell (nand2_demo)",
        "cell (inv_demo)",
        "duplicate cell 'inv_demo'",
    ),
    "duplicate-cell-comment-before-paren": (
        _END,
        _after_last_cell("cell /* note */ (inv_demo)"),
        "duplicate cell 'inv_demo'",
    ),
    "duplicate-cell-comment-inside-paren": (
        _END,
        _after_last_cell("cell (/* note */ inv_demo)"),
        "duplicate cell 'inv_demo'",
    ),
    "duplicate-cell-line-continuation": (
        _END,
        _after_last_cell("cell \\\n (inv_demo)"),
        "duplicate cell 'inv_demo'",
    ),
    "duplicate-cell-trailing-comma": (
        _END,
        _after_last_cell("cell (inv_demo,)"),
        "duplicate cell 'inv_demo'",
    ),
    "template-axis-after-continuation": (
        _TEMPLATE_HEAD,
        _TEMPLATE_HEAD.replace("(klt_", "(\\\nklt_").replace("0.24", "0.30"),
        "template 'klt_char_template' differs",
    ),
    "template-axis-behind-trailing-comma": (
        _TEMPLATE_HEAD,
        _TEMPLATE_HEAD.replace("template)", "template,)").replace("0.24", "0.30"),
        "define template 'klt_char_template' more than once",
    ),
    "include-in-header": (
        "delay_model : table_lookup;",
        'delay_model : table_lookup;\n  include_file ("extra.lib");',
        "uses include_file",
    ),
    "include-in-cell": (
        "area : 3.6;",
        'area : 3.6;\n    include_file("pins.lib") ;',
        "uses include_file",
    ),
    "second-library": (
        _END,
        _END + "library (additional) { cell (extra_cell) { area : 9; } }\n",
        "content after its library group",
    ),
    "statement-after-cells": (
        "\n  cell (nand2_demo) {",
        "\n  cell (early) { area : 1; }\n  default_fanout_load : 1;"
        "\n  cell (nand2_demo) {",
        "library-level 'default_fanout_load' statement after its first cell",
    ),
    "malformed": (
        "delay_model : table_lookup;",
        "delay_model : table_lookup",
        "missing its terminating ';'",
    ),
}


@pytest.mark.parametrize("case", _CONFLICTS)
@pytest.mark.parametrize("existing", [False, True])
def test_a_conflict_is_refused_and_nothing_is_touched(
    tmp_path, capsys, libs, case, existing
):
    old, new, diagnostic = _CONFLICTS[case]
    inv, nand = libs
    nand.write_text(_edit(_NAND, old, new), encoding="utf-8")
    before = (_sha(inv), _sha(nand))
    output = tmp_path / "combined.lib"
    if existing:
        output.write_text("keep me\n", encoding="utf-8")

    code, out, err = _merge(capsys, inv, nand, output=output)

    assert (code, out) == (1, "")
    error = json.loads(err)["error"]
    assert error["command"] == "liberty merge"
    assert diagnostic in error["message"]
    if diagnostic.startswith("duplicate cell"):
        assert str(inv) in error["message"] and str(nand) in error["message"]
    assert "Recovery:" not in error["message"]  # descriptor-only advice
    assert (_sha(inv), _sha(nand)) == before
    if existing:
        assert output.read_text(encoding="utf-8") == "keep me\n"
    else:
        assert not output.exists()


# Spellings of the second input that differ from the first only in formatting.
_REFORMATTED = {
    "no-space-before-paren": (
        "lu_table_template (klt_char_template)",
        "lu_table_template(klt_char_template)",
    ),
    "colon-spacing": (
        "variable_1 : input_net_transition;",
        "variable_1:input_net_transition ;",
    ),
    "index-statement": (
        'index_1 ("0.02, 0.08, 0.24");',
        'index_1( /* slew */ \\\n "0.02, 0.08, 0.24" ) ;',
    ),
    "continuation-after-paren": (
        "lu_table_template (klt_char_template)",
        "lu_table_template (\\\n klt_char_template)",
    ),
    "continuation-before-paren": (
        "lu_table_template (klt_char_template) {",
        "lu_table_template \\\n (klt_char_template) \\\n {",
    ),
    "continuation-inside-index": (
        'index_1 ("0.02, 0.08, 0.24");',
        'index_1 ("0.02, 0.08, \\\n0.24");',
    ),
    "power-template": (
        "power_lut_template (klt_char_power_template) {",
        "power_lut_template(klt_char_power_template){",
    ),
}


@pytest.mark.parametrize("case", _REFORMATTED)
def test_template_formatting_is_not_a_conflict(tmp_path, capsys, libs, case):
    inv, nand = libs
    nand.write_text(_edit(_NAND, *_REFORMATTED[case]), encoding="utf-8")
    output = tmp_path / "c.lib"

    code, _, err = _merge(capsys, inv, nand, output=output)

    assert (code, err) == (0, "")
    library = parse_liberty(str(output), strict=True)
    assert len(library.children("lu_table_template")) == 1
    assert len(library.children("power_lut_template")) == 1
    cached = Path(liberty_merge.merge_liberty([str(inv), str(nand)]))
    assert list(_cells(cached)) == ["inv_demo", "nand2_demo"]
    assert len(parse_liberty(str(cached)).children("lu_table_template")) == 1


@pytest.mark.parametrize(
    "declaration", ["cell /* note */ (nand2_demo)", "cell \\\n (nand2_demo)"]
)
def test_text_between_cell_and_its_name_is_immaterial(
    tmp_path, capsys, libs, declaration
):
    inv, nand = libs
    nand.write_text(_edit(_NAND, "cell (nand2_demo)", declaration), encoding="utf-8")
    code, out, _ = _merge(capsys, inv, nand, output=tmp_path / "c.lib")
    assert code == 0
    assert json.loads(out)["cells"] == ["inv_demo", "nand2_demo"]


@pytest.mark.parametrize("existing", [False, True])
def test_an_input_that_is_not_utf8_is_refused_untouched(
    tmp_path, capsys, libs, existing
):
    inv, nand = libs
    inv.write_bytes(
        _edit(_INV, "  cell (inv_demo) {", "  cell (inv_demo) {\n    /* 25 C */")
        .encode()
        .replace(b"25 C */", b"25 \xb0C */")
    )
    output = tmp_path / "combined.lib"
    if existing:
        output.write_text("keep me\n", encoding="utf-8")

    code, out, err = _merge(capsys, inv, nand, output=output)

    assert (code, out) == (1, "")
    message = json.loads(err)["error"]["message"]
    assert str(inv) in message and "not valid UTF-8 (byte 0xb0" in message
    if existing:
        assert output.read_text(encoding="utf-8") == "keep me\n"
    else:
        assert not output.exists()


def test_utf8_text_inside_a_cell_is_copied_unchanged(tmp_path, capsys, libs):
    inv, nand = libs
    inv.write_text(
        _edit(_INV, "  cell (inv_demo) {", "  cell (inv_demo) {\n    /* 25 \u00b0C */"),
        encoding="utf-8",
    )
    output = tmp_path / "c.lib"

    assert _merge(capsys, inv, nand, output=output)[0] == 0
    assert "/* 25 \u00b0C */".encode() in output.read_bytes()


def test_comments_and_semicolons_may_follow_the_library(tmp_path, capsys, libs):
    inv, nand = libs
    nand.write_text(_NAND + ";\n/* end */\n// end\n", encoding="utf-8")
    assert _merge(capsys, inv, nand, output=tmp_path / "c.lib")[0] == 0


def test_the_descriptor_merge_sees_a_commented_duplicate_too(libs):
    inv, nand = libs
    old, new, diagnostic = _CONFLICTS["duplicate-cell-comment-before-paren"]
    nand.write_text(_edit(_NAND, old, new), encoding="utf-8")

    with pytest.raises(liberty_merge.LibertyMergeError, match=diagnostic):
        liberty_merge.merge_liberty([str(inv), str(nand)])


def test_power_template_axis_is_compared_too(tmp_path, capsys, libs):
    inv, nand = libs
    head, marker, tail = _NAND.partition("power_lut_template (")
    nand.write_text(
        head + marker + _edit(tail, "0.03, 0.1", "0.03, 0.2"), encoding="utf-8"
    )
    code, _, err = _merge(capsys, inv, nand, output=tmp_path / "c.lib")
    assert code == 1
    assert "template 'klt_char_power_template' differs" in err


def test_the_descriptor_merge_still_accepts_an_uninherited_template_axis(
    tmp_path, capsys, libs
):
    """Every table here carries its own axes, so the descriptor rule tolerates
    the differing template; the standalone publication form does not."""
    inv, nand = libs
    old, new, _ = _CONFLICTS["template-axis"]
    nand.write_text(_edit(_NAND, old, new), encoding="utf-8")

    cached = liberty_merge.merge_liberty([str(inv), str(nand)])

    assert list(_cells(Path(cached))) == ["inv_demo", "nand2_demo"]
    assert _merge(capsys, inv, nand, output=tmp_path / "c.lib")[0] == 1


def test_one_input_is_not_a_merge(tmp_path, capsys, libs):
    output = tmp_path / "c.lib"
    code, _, err = _merge(capsys, libs[0], output=output)
    assert code == 1
    assert "at least two" in err
    assert not output.exists()


@pytest.mark.parametrize("which", [0, 1])
def test_an_input_is_never_the_output(capsys, libs, which):
    before = [_sha(path) for path in libs]
    code, _, err = _merge(capsys, *libs, output=libs[which])
    assert code == 1
    assert "inputs are never modified" in err
    assert [_sha(path) for path in libs] == before


def test_unreadable_input_and_unwritable_output(tmp_path, capsys, libs):
    code, _, err = _merge(
        capsys, libs[0], tmp_path / "absent.lib", output=tmp_path / "c.lib"
    )
    assert code == 1
    assert "cannot read Liberty file" in err
    assert not (tmp_path / "c.lib").exists()

    taken = tmp_path / "taken.lib"
    taken.mkdir()
    code, _, err = _merge(capsys, *libs, output=taken)
    assert code == 1
    assert "cannot write" in err
    assert not list(tmp_path.glob(".klt-liberty-merge-*"))


def test_an_output_with_no_usable_stem_is_refused(tmp_path, capsys, libs):
    code, _, err = _merge(capsys, *libs, output=tmp_path / 'a"b.lib')
    assert code == 1
    assert "cannot name a library" in err
    assert not (tmp_path / 'a"b.lib').exists()
