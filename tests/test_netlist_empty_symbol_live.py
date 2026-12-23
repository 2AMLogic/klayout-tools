"""The live cases of the symbol-content gate, on real xschem (issue #10547).

Every acceptance criterion of the issue, run through ``klt netlist`` with the
installed xschem 3.4.7 instead of a stub: the refused decks (failed, non
executable and interpreter-less generators, an empty ``.sym``, the dropped
device, the missing child schematic one and two sheets down), ``--check``
against a wrong committed deck, ``--output-dir``, and the controls whose decks
must not change. The fixtures and helpers are shared with
``test_netlist_empty_symbol.py``; everything here skips when xschem or its
stock ``devices/`` library is absent.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_symbol_content import (
    EMPTY_SYMBOL_CODE,
    MISSING_SCHEMATIC_CODE,
)
from test_netlist_empty_symbol import (
    _CHILD_SYM,
    _FMT,
    _GOOD_CARD,
    _GOOD_SYM,
    _INSTANCE,
    _SHORT_CARD,
    _executable,
    _sheet,
)
from test_netlist_stock_library import (  # noqa: F401  (a fixture)
    stock_library,
)


@pytest.fixture(scope="module")
def live(tmp_path_factory, stock_library) -> Path:
    """The issue's fixtures, and an rc file naming them and the stock library."""
    root = tmp_path_factory.mktemp("live")
    (root / "good.sym").write_text(_GOOD_SYM, encoding="utf-8")
    (root / "child.sym").write_text(_CHILD_SYM, encoding="utf-8")
    (root / "bb_prim.sym").write_text(
        _CHILD_SYM.replace("type=subcircuit", "type=primitive"), encoding="utf-8"
    )
    (root / "bb_symdef.sym").write_text(
        _CHILD_SYM.replace(
            "format=", 'spice_sym_def=".include bb_symdef.spice"\nformat='
        ),
        encoding="utf-8",
    )
    (root / "mid.sym").write_text(_CHILD_SYM, encoding="utf-8")
    _sheet(root, "C {child.sym} 0 0 0 0 {name=x1}", name="mid.sch")
    (root / "stop.sym").write_text(
        _CHILD_SYM.replace("format=", "spice_stop=true\nformat="), encoding="utf-8"
    )
    _executable(root / "gen_fail.sh")
    (root / "gen_noexec.sh").write_text(_GOOD_SYM, encoding="utf-8")
    _executable(
        root / "gen_nointerp.sh", "#!/usr/bin/env no_such_interpreter\n" + _GOOD_SYM
    )
    _executable(root / "gen_ok.sh", "#!/bin/sh\ncat <<'EOS'\n" + _GOOD_SYM + "EOS\n")
    (root / "empty.sym").write_text("", encoding="utf-8")
    (root / "rc").write_text(
        f'set XSCHEM_LIBRARY_PATH "{root}:{stock_library}"\n', encoding="utf-8"
    )
    return root


def _live(live: Path, *instances: str, name: str = "t") -> tuple[Path, Path]:
    return _sheet(live, *instances, name=f"{name}.sch"), live / f"{name}.spice"


def _run(live: Path, sheet: Path, output: Path, **kwargs) -> None:
    run_netlist(str(sheet), str(output), rcfile=str(live / "rc"), block=True, **kwargs)


@pytest.mark.parametrize(
    "sym",
    ["gen_fail.sh(1)", "gen_noexec.sh(1)", "gen_nointerp.sh(1)", "empty.sym"],
    ids=[
        "generator-exits-1",
        "generator-not-executable",
        "generator-interpreter-missing",
        "empty-sym",
    ],
)
def test_live_card_without_terminals_is_refused(live, sym):
    sheet, output = _live(live, _INSTANCE.format(sym=sym, fmt=" " + _FMT))
    with pytest.raises(NetlistError) as excinfo:
        _run(live, sheet, output)
    assert excinfo.value.code == EMPTY_SYMBOL_CODE
    assert "M1" in str(excinfo.value) and sym in str(excinfo.value)
    assert not output.exists()


def test_live_dropped_device_is_refused(live):
    sheet, output = _live(live, _INSTANCE.format(sym="gen_fail.sh(1)", fmt=""))
    with pytest.raises(NetlistError) as excinfo:
        _run(live, sheet, output)
    assert excinfo.value.code == EMPTY_SYMBOL_CODE
    assert not output.exists()


@pytest.mark.parametrize(
    "instance",
    ["C {child.sym} 0 0 0 0 {name=x1}", "C {mid.sym} 0 0 0 0 {name=y}"],
    ids=["top-level", "one-level-down"],
)
def test_live_missing_child_schematic_is_refused(live, instance):
    sheet, output = _live(live, instance)
    with pytest.raises(NetlistError) as excinfo:
        _run(live, sheet, output)
    assert excinfo.value.code == MISSING_SCHEMATIC_CODE
    assert str(live / "child.sch") in str(excinfo.value)
    assert not output.exists()


@pytest.mark.parametrize(
    ("sym", "extra", "missing"),
    [
        pytest.param(
            "child.sym", " spice_stop=true", "child.sch", id="instance-spice-stop"
        ),
        pytest.param("stop.sym", "", "stop.sch", id="symbol-spice-stop"),
        pytest.param(
            "child.sym", " schematic=nowhere.sch", "child.sch", id="schematic-redirect"
        ),
        pytest.param(
            "child.sym", " spice_ignore=true", "child.sch", id="ignored-instance"
        ),
    ],
)
def test_live_forms_that_still_print_the_line_are_refused(live, sym, extra, missing):
    """Each appends the same empty ``.subckt``; ``spice_ignore`` does not spare
    the deck (measured: xschem still emits ``.subckt child A`` / ``.ends``)."""
    sheet, output = _live(live, f"C {{{sym}}} 0 0 0 0 {{name=x1{extra}}}")
    with pytest.raises(NetlistError) as excinfo:
        _run(live, sheet, output)
    assert excinfo.value.code == MISSING_SCHEMATIC_CODE
    assert str(live / missing) in str(excinfo.value)


@pytest.mark.parametrize(
    "sym", ["good.sym", "gen_ok.sh(1)"], ids=["good-sym", "working-generator"]
)
def test_live_good_symbol_deck_is_unchanged(live, sym):
    sheet, output = _live(live, _INSTANCE.format(sym=sym, fmt=" " + _FMT))
    _run(live, sheet, output)
    assert f".subckt t\n{_GOOD_CARD}\n.ends\n" in output.read_text(encoding="utf-8")


def test_live_pinless_stock_symbols_are_accepted(live):
    sheet, output = _live(
        live,
        'C {devices/code_shown.sym} 0 0 0 0 {name=x1 value=".param gain=7"}',
        "C {devices/title.sym} 0 0 0 0 {name=x2}",
    )
    _run(live, sheet, output)
    assert ".param gain=7" in output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("sym", "expected"),
    [
        ("bb_prim.sym", "x1 net1 bb_prim\n"),
        ("bb_symdef.sym", "x1 net1 bb_symdef\n"),
        ("bb_symdef.sym", ".include bb_symdef.spice\n"),
    ],
    ids=["primitive-card", "symdef-card", "symdef-include"],
)
def test_live_black_box_symbols_are_accepted(live, sym, expected):
    sheet, output = _live(live, f"C {{{sym}}} 0 0 0 0 {{name=x1}}")
    _run(live, sheet, output)
    assert expected in output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("instance", "deck", "code"),
    [
        pytest.param(
            _INSTANCE.format(sym="gen_fail.sh(1)", fmt=" " + _FMT),
            _SHORT_CARD,
            EMPTY_SYMBOL_CODE,
            id="card-without-terminals",
        ),
        pytest.param(
            "C {child.sym} 0 0 0 0 {name=x1}",
            "x1 net1 child",
            MISSING_SCHEMATIC_CODE,
            id="missing-child",
        ),
    ],
)
def test_live_check_does_not_certify_the_wrong_deck(live, instance, deck, code):
    sheet, output = _live(live, instance)
    output.write_text(f"** sch_path: t\n.subckt t\n{deck}\n.ends\n", encoding="utf-8")
    before = output.read_bytes()
    with pytest.raises(NetlistError) as excinfo:
        _run(live, sheet, output, check=True)
    assert excinfo.value.code == code
    assert output.read_bytes() == before


def test_live_output_dir_publishes_nothing_for_a_missing_child(live, tmp_path_factory):
    sheet, _ = _live(live, "C {child.sym} 0 0 0 0 {name=x1}")
    target = tmp_path_factory.mktemp("published")
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(str(sheet), output_dir=str(target), rcfile=str(live / "rc"))
    assert excinfo.value.code == MISSING_SCHEMATIC_CODE
    assert list(target.iterdir()) == []


def test_live_generator_without_args_is_read_as_a_file(live):
    """Measured on 3.4.7: only a ``(...).sh`` reference runs the generator."""
    (live / "plain.sh").write_text(_GOOD_SYM, encoding="utf-8")
    (live / "plain.sh").chmod(0o644)
    sheet, output = _live(live, _INSTANCE.format(sym="plain.sh", fmt=" " + _FMT))
    _run(live, sheet, output)
    assert f".subckt t\n{_GOOD_CARD}\n.ends\n" in output.read_text(encoding="utf-8")
