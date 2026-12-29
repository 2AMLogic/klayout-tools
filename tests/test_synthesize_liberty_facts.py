"""The synthesis report's one Liberty read (issue #8679).

`leakage_power_nw`/`leakage_by_type_nw` (issue #1626) and
`cells_without_area` (issue #2635) both derive from the resolved
standard-cell liberty's `cell (...)` groups, so `run_synthesize` reads that
file once and walks its cells once for both (`_read_liberty_cell_facts`),
where the two calculations each used to re-read the whole library. Split out
of `test_synthesize.py` to keep that governed file under its per-file size
ceiling; reuses that module's stubbed-Yosys harness (no real `yosys` binary
required). The existing leakage and missing-area cases stay in
`test_synthesize.py` and run against the merged read unchanged.
"""

from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from klayout_tools import synthesize, synthesize_liberty_facts
from klayout_tools.synthesize import run_synthesize
from test_synthesize import (
    _GCD_MODULE_STATS,
    _append_to_library,
    _in_library,
    _setup_success_env,
    _stub_yosys_success,
    _write,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: A liberty with one cell that carries both facts, under counts that also
#: name a type the liberty does not list at all -- the issue's own mixed
#: example: 8 nW total (two BUF at 4 nW), and MACRO the sole type missing
#: an area.
_BUF_MACRO_COUNTS = {"BUF": 2, "MACRO": 1}
_BUF_MACRO_LIBERTY = (
    '    leakage_power_unit : "1nW";\n'
    "    cell (BUF) {\n"
    "        area : 1;\n"
    "        cell_leakage_power : 4;\n"
    "    }\n"
)


def _install_liberty(tmp_path: Path) -> Path:
    """The fabricated standard-cell liberty `_setup_success_env` resolves."""
    return (
        tmp_path
        / "install"
        / "sky130A"
        / "libs.ref"
        / "sky130_fd_sc_hd"
        / "lib"
        / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    )


def _count_opens_of(monkeypatch, path: Path) -> list:
    """Shadow ``open`` for :mod:`klayout_tools.synthesize` and
    :mod:`klayout_tools.synthesize_liberty_facts` (where the report's Liberty
    facts are read) only, recording every open of ``path``. Scoping to those
    modules keeps the count to the report's own reads: the provenance hash
    reads the same declared input from ``_provenance``, which is not these
    calculations."""
    opens: list = []
    real_open = builtins.open

    def count_open(opened, *args, **kwargs):
        if Path(str(opened)) == path:
            opens.append(opened)
        return real_open(opened, *args, **kwargs)

    for module in (synthesize, synthesize_liberty_facts):
        monkeypatch.setattr(module, "open", count_open, raising=False)
    return opens


def test_run_synthesize_reads_liberty_once_for_leakage_and_missing_area(
    tmp_path, monkeypatch
):
    """The mixed BUF/MACRO report reads the liberty exactly once, and both
    fields come out of that single read with their report values unchanged:
    8 nW total with BUF at 4 nW per instance, MACRO the sole type missing an
    area (surfaced through the `cells_without_liberty_area` warning, since it
    is not a declared macro)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    liberty_path = _install_liberty(tmp_path)
    _append_to_library(liberty_path, _BUF_MACRO_LIBERTY)
    _stub_yosys_success(
        monkeypatch,
        module_stats={
            **_GCD_MODULE_STATS,
            "num_cells": 3,
            "num_cells_by_type": _BUF_MACRO_COUNTS,
        },
    )
    opens = _count_opens_of(monkeypatch, liberty_path)

    report = run_synthesize(request_path)

    assert len(opens) == 1
    assert report["leakage_power_nw"] == pytest.approx(8.0)
    assert report["leakage_by_type_nw"] == pytest.approx({"BUF": 4.0})
    assert report["cells_without_area"] == ["MACRO"]
    assert report["warnings"]["by_category"]["cells_without_liberty_area"] == 1


def test_run_synthesize_with_no_instances_never_opens_the_liberty_for_the_report(
    tmp_path, monkeypatch
):
    """Zero reads for empty counts, through the production wiring: a design
    instantiating nothing reports `(0.0, {})` and `[]` -- the real zero and
    empty list, not "unavailable" -- without the report ever opening the
    liberty, even though it does declare a cell."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    liberty_path = _install_liberty(tmp_path)
    _append_to_library(liberty_path, _BUF_MACRO_LIBERTY)
    _stub_yosys_success(
        monkeypatch,
        module_stats={**_GCD_MODULE_STATS, "num_cells": 0, "num_cells_by_type": {}},
    )
    opens = _count_opens_of(monkeypatch, liberty_path)

    report = run_synthesize(request_path)

    assert opens == []
    assert report["leakage_power_nw"] == 0.0
    assert report["leakage_by_type_nw"] == {}
    assert report["cells_without_area"] == []


def test_read_liberty_cell_facts_reads_once_and_not_at_all_for_empty_counts(
    tmp_path, monkeypatch
):
    """The reader on its own, with every open of the liberty counted: a
    nonempty instance-count map opens it exactly once and the same facts
    feed both aggregations; an empty one opens it zero times and yields
    `None`, from which each caller still reports its own real zero/empty."""
    liberty_path = tmp_path / "lib.lib"
    _write(liberty_path, _in_library(_BUF_MACRO_LIBERTY))
    opens = []
    real_open = builtins.open

    def count_open(opened, *args, **kwargs):
        if Path(str(opened)) == liberty_path:
            opens.append(opened)
        return real_open(opened, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", count_open)

    cell_facts = synthesize._read_liberty_cell_facts(
        str(liberty_path), _BUF_MACRO_COUNTS
    )

    assert len(opens) == 1
    total, by_type = synthesize._compute_leakage(cell_facts, _BUF_MACRO_COUNTS)
    assert total == pytest.approx(8.0)
    assert by_type == pytest.approx({"BUF": 4.0})
    assert synthesize._cells_without_area(cell_facts, _BUF_MACRO_COUNTS) == ["MACRO"]

    empty_facts = synthesize._read_liberty_cell_facts(str(liberty_path), {})

    assert empty_facts is None
    assert len(opens) == 1
    assert synthesize._compute_leakage(empty_facts, {}) == (0.0, {})
    assert synthesize._cells_without_area(empty_facts, {}) == []


@pytest.mark.parametrize("shape", ["unreadable", "unparseable"])
def test_read_liberty_cell_facts_unavailable_is_none_for_both_fields(tmp_path, shape):
    """An I/O failure and a parse failure each leave both fields "not
    establishable" from the one read: `None` for the leakage pair and `None`
    -- never a fabricated empty list -- for the missing-area list."""
    counts = {"BUF": 1}
    if shape == "unreadable":
        liberty_path = tmp_path / "nope.lib"
    else:
        liberty_path = _write(
            tmp_path / "unclosed.lib", "library (x) {\n cell (BUF) {\n"
        )

    cell_facts = synthesize._read_liberty_cell_facts(str(liberty_path), counts)

    assert cell_facts is None
    assert synthesize._compute_leakage(cell_facts, counts) == (None, None)
    assert synthesize._cells_without_area(cell_facts, counts) is None


def test_read_liberty_cell_facts_undecodable_liberty_propagates(tmp_path):
    """Issue #8679 is behaviour-preserving, so the read keeps the error
    posture the two reads had: an I/O or parse failure is `None` for both
    fields, but a liberty that is not valid UTF-8 raises
    `UnicodeDecodeError` -- the leakage read, which ran first, never caught
    it, so the merged read does not either. Unreachable in practice (Yosys
    reads the same liberty first); pinned so that changing it is deliberate.
    """
    liberty_path = tmp_path / "bad.lib"
    liberty_path.write_bytes(b"library (x) {\n cell (BUF) {\n area : 1; \xff\n }\n}\n")

    with pytest.raises(UnicodeDecodeError):
        synthesize._read_liberty_cell_facts(str(liberty_path), {"BUF": 1})


def test_parse_liberty_cell_facts_duplicate_cells_keep_each_facts_own_rule():
    """One walk collects both facts, and each keeps the duplicate-cell rule
    it had: any `cell` block with a numeric `area` establishes that cell's
    area coverage whichever block it is, while the last *valid* leakage
    scalar wins and a later block without one keeps the earlier value. A
    later duplicate that adds an area must not disturb the leakage, and one
    that changes the leakage must not drop the area."""
    liberty_text = _in_library(
        '    leakage_power_unit : "1nW";\n'
        "    cell (buf_1) {\n        cell_leakage_power : 4;\n    }\n"
        "    cell (buf_1) {\n        area : 1;\n    }\n"
        "    cell (buf_2) {\n        area : 2;\n"
        "        cell_leakage_power : 7;\n    }\n"
        "    cell (buf_2) {\n        cell_leakage_power : not_a_number;\n    }\n"
        "    cell (buf_3) {\n        area : 3;\n    }\n"
        "    cell (buf_3) {\n        area : bad;\n"
        "        cell_leakage_power : 9;\n    }\n"
    )

    cell_facts = synthesize._parse_liberty_cell_facts(liberty_text)

    assert cell_facts == synthesize._LibertyCellFacts(
        leakage_by_cell={"buf_1": 4.0, "buf_2": 7.0, "buf_3": 9.0},
        cells_with_area=frozenset({"buf_1", "buf_2", "buf_3"}),
    )


def test_parse_liberty_cell_facts_ignores_nameless_cell_groups():
    """A `cell () { }` group with no name contributes nothing -- no leakage
    entry, no area coverage -- and a library with only those is "no named
    cell", which stays the missing-area disclosure's "not establishable"
    case (the old area walk filtered on `cell.args` the same way)."""
    cell_facts = synthesize._parse_liberty_cell_facts(
        _in_library(
            "    cell () {\n        area : 1;\n        cell_leakage_power : 4;\n    }\n"
        )
    )

    assert cell_facts is None
    assert synthesize._compute_leakage(cell_facts, {"BUF": 1}) == (None, None)
    assert synthesize._cells_without_area(cell_facts, {"BUF": 1}) is None
