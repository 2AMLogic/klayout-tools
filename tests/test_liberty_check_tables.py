"""The timing-table checks of `klt liberty check` (issue #9384): every
``values`` group's entries must be finite numbers and its rows must fill the
shape the indices declare -- the table's own, else its template's.
"""

from __future__ import annotations

import json

import pytest

from helpers.liberty_check_fixtures import HEADER, check, go_offline, write

_TIMING = 'timing () {{\n        related_pin : "A";\n        {table}\n      }}'
_POWER = 'internal_power () {{\n        related_pin : "A";\n        {table}\n      }}'

_PASS, _SHAPE, _NUMBER, _FINITE, _TEMPLATE, _DIMENSION = (
    None,
    "table_shape",
    "non_numeric_value",
    "non_finite_value",
    "unresolved_template",
    "unresolved_dimension",
)
_2X2 = "2 row(s) of width 2 (index_1 x index_2)"

# (id, table, finding code or None, message fragment, dimension, shape, value count)
_TABLES = [
    ("scalar", "cell_rise (scalar) { values (0.5); }", _PASS, None, 0, [1, 1], 1),
    (
        "scalar-quoted",
        'cell_rise (scalar) { values ("0.5"); }',
        _PASS,
        None,
        0,
        [1, 1],
        1,
    ),
    (
        "1d-rows",
        "rise_constraint (con) { values (0.1, 0.2, 0.3); }",
        _PASS,
        None,
        1,
        [3, 1],
        3,
    ),
    (
        "1d-one-row",
        'rise_constraint (con) { values ("0.1, 0.2, 0.3"); }',
        _PASS,
        None,
        1,
        [3, 1],
        3,
    ),
    (
        "1d-own-index",
        'rise_constraint (con) { index_1 ("1, 2"); values (0.1, 0.2); }',
        _PASS,
        None,
        1,
        [2, 1],
        2,
    ),
    (
        "2d-template",
        'cell_rise (tpl) { values ("0.1, 0.2", "0.3, 0.4"); }',
        _PASS,
        None,
        2,
        [2, 2],
        4,
    ),
    (
        "2d-inline",
        'cell_rise (tpl) { index_1 ("1, 2"); index_2 ("3, 4"); '
        'values ("0.1, 0.2", "0.3, 0.4"); }',
        _PASS,
        None,
        2,
        [2, 2],
        4,
    ),
    (
        # An undefined template is not a finding when the table carries both axes.
        "2d-inline-under-undefined-template",
        'cell_rise (nope) { index_1 ("1, 2"); index_2 ("3, 4"); '
        'values ("0.1, 0.2", "0.3, 0.4"); }',
        _PASS,
        None,
        2,
        [2, 2],
        4,
    ),
    (
        "2d-own-index-1",
        'cell_rise (tpl) { index_1 ("1, 2, 3"); '
        'values ("0.1, 0.2", "0.3, 0.4", "0.5, 0.6"); }',
        _PASS,
        None,
        2,
        [3, 2],
        6,
    ),
    (
        "2d-unquoted",
        "cell_rise (tpl) { values (0.1, 0.2, 0.3, 0.4); }",
        _PASS,
        None,
        2,
        [2, 2],
        4,
    ),
    (
        "non-numeric",
        'cell_rise (tpl) { values ("0.1, abc", "0.3, 0.4"); }',
        _NUMBER,
        "values has non-numeric entries: 'abc'",
        2,
        [2, 2],
        4,
    ),
    (
        "non-finite",
        'cell_rise (tpl) { values ("0.1, inf", "3e400, nan"); }',
        _FINITE,
        "values has non-finite entries: 'inf', '3e400', 'nan'",
        2,
        [2, 2],
        4,
    ),
    (
        "too-few-rows",
        'cell_rise (tpl) { values ("0.1, 0.2"); }',
        _SHAPE,
        f"values is 1 row(s) of width 2, expected {_2X2}",
        2,
        [2, 2],
        2,
    ),
    (
        "too-narrow",
        'cell_rise (tpl) { values ("0.1", "0.3, 0.4"); }',
        _SHAPE,
        f"values is 2 row(s) of width 1/2, expected {_2X2}",
        2,
        [2, 2],
        3,
    ),
    (
        "own-index-1-too-few-rows",
        'cell_rise (tpl) { index_1 ("1, 2, 3"); values ("0.1, 0.2", "0.3, 0.4"); }',
        _SHAPE,
        "values is 2 row(s) of width 2, expected 3 row(s) of width 2 "
        "(index_1 x index_2)",
        2,
        [3, 2],
        4,
    ),
    (
        "scalar-with-two-values",
        "cell_rise (scalar) { values (0.5, 0.6); }",
        _SHAPE,
        "values is 2 row(s) of width 1, expected 1 row(s) of width 1 (a scalar table)",
        0,
        [1, 1],
        2,
    ),
    (
        "no-values",
        "cell_rise (tpl) { values (); }",
        _SHAPE,
        f"values is 0 row(s) of width 0, expected {_2X2}",
        2,
        [2, 2],
        0,
    ),
    (
        "undefined-template",
        "cell_rise (missing) { values (0.5); }",
        _TEMPLATE,
        "names template 'missing', which the library does not define; "
        "its shape cannot be checked",
        None,
        None,
        1,
    ),
    (
        "no-template",
        "cell_rise () { values (0.5); }",
        _TEMPLATE,
        "names no template; its shape cannot be checked",
        None,
        None,
        1,
    ),
    (
        "index-2-without-index-1",
        'cell_rise (scalar) { index_2 ("3, 4"); values (0.5); }',
        _DIMENSION,
        "declares index_2 without index_1; its shape cannot be checked",
        None,
        None,
        1,
    ),
    (
        "non-numeric-index",
        'cell_rise (tpl) { index_1 ("0.01, x"); values ("0.1, 0.2", "0.3, 0.4"); }',
        _NUMBER,
        "index_1 has non-numeric entries: 'x'",
        2,
        [2, 2],
        4,
    ),
]


@pytest.fixture
def offline(monkeypatch, tmp_path):
    go_offline(monkeypatch, tmp_path)


@pytest.mark.parametrize(
    ("table", "code", "message", "dimension", "shape", "count"),
    [row[1:] for row in _TABLES],
    ids=[row[0] for row in _TABLES],
)
def test_table_entries_and_shape(
    tmp_path, capsys, offline, table, code, message, dimension, shape, count
):
    path = write(tmp_path, "inv.lib", _library(_TIMING.format(table=table)))
    seen, out, _ = check(capsys, str(path), "--format", "json")
    report = json.loads(out)
    [arc] = report["files"][0]["cells"][0]["timing"]
    [summary] = arc["tables"]
    assert (summary["dimension"], summary["shape"], summary["value_count"]) == (
        dimension,
        shape,
        count,
    )
    if code is None:
        assert (seen, report["findings"]) == (0, [])
        return
    [finding] = report["findings"]
    assert (seen, finding["code"]) == (1, code)
    assert (finding["cell"], finding["pin"]) == ("inv", "Y")
    assert (
        finding["group"] == f"library(inv)/cell(inv)/pin(Y)/timing()/{summary['name']}"
    )
    assert finding["message"] == f"{finding['group']}: {message}"


def _library(body: str) -> str:
    """``inv.lib`` holding one output pin whose groups are ``body``."""
    cell = (
        f"  cell (inv) {{\n    pin (Y) {{\n      direction : output;\n"
        f"{body}\n    }}\n  }}\n}}\n"
    )
    return HEADER.format(name="inv") + cell


def test_power_and_pin_tables_are_checked_too(tmp_path, capsys, offline):
    power = _POWER.format(
        table='rise_power (tpl) { values ("1e-3, 2e-3", "3e-3, 4e-3"); }'
    )
    cap = 'max_capacitance (tpl) { values ("1, 2"); }'
    path = write(tmp_path, "inv.lib", _library(f"      {power}\n      {cap}"))
    code, out, _ = check(capsys, str(path), "--format", "json")
    [finding] = json.loads(out)["findings"]
    assert (code, finding["code"]) == (1, "table_shape")
    assert finding["group"] == "library(inv)/cell(inv)/pin(Y)/max_capacitance(tpl)"
    assert finding["message"] == (
        "library(inv)/cell(inv)/pin(Y)/max_capacitance(tpl): values is 1 "
        "row(s) of width 2, expected 2 row(s) of width 2 (index_1 x index_2)"
    )


def test_template_indices_are_checked_once(tmp_path, capsys, offline):
    table = "cell_rise (tpl) { values (0.1, 0.2, 0.3, 0.4); }"
    text = _library(_TIMING.format(table=table)).replace(
        'index_2 ("0.001, 0.01");', 'index_2 ("0.001, nan");'
    )
    path = write(tmp_path, "inv.lib", text)
    code, out, _ = check(capsys, str(path), "--format", "json")
    [finding] = json.loads(out)["findings"]
    assert (code, finding["code"]) == (1, "non_finite_value")
    assert finding["group"] == "library(inv)/lu_table_template(tpl)"
    assert (finding["cell"], finding["pin"]) == (None, None)
    assert finding["values"] == ["nan"]
