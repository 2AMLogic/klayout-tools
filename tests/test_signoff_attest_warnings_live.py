"""The ``--attest`` warning on real xschem (issue #10799; the stub cases are
``test_signoff_attest_warnings.py``).

There a stub xschem prints the report #10789 measured. Here the installed
xschem produces it: a symbol whose ``spice_sym_def`` includes a file that
exists nowhere, netlisted by the real ``klt netlist`` CLI as a signoff
freshness check, so the line signoff reads is the one the tool chain writes.
Skips when xschem or its stock library is absent, like
``test_netlist_empty_symbol_live.py``.
"""

# ruff: noqa: F811  (the fixture is imported from the sibling test module)

from __future__ import annotations

import json
import sys

from klayout_tools.cli import main
from test_netlist_empty_symbol import _CHILD_SYM, _sheet
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)
from test_signoff_attest_ledger import _attest, _commands, _inv, _repo
from test_signoff_attest_warnings import _warned

#: The include the symbol names, which exists on no host.
_MISSING = "/nonexistent-10799/amp2.txt"


def test_real_xschems_unopened_include_reaches_the_signoff_report(
    tmp_path, capsys, stock_library
):
    deck = tmp_path / "deck"
    deck.mkdir()
    (deck / "amp2.sym").write_text(
        _CHILD_SYM.replace(
            "format=", f'spice_sym_def=".include {_MISSING}"\nformat='
        ).replace(
            "B 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}",
            "B 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n"
            "B 5 17.5 -2.5 22.5 2.5 {name=B dir=inout}",
        ),
        encoding="utf-8",
    )
    sheet = _sheet(deck, "C {amp2.sym} 0 0 0 0 {name=x1}", name="top.sch")
    (deck / "rc").write_text(
        f'set XSCHEM_LIBRARY_PATH "{deck}:{stock_library}"\n', encoding="utf-8"
    )
    argv = [
        sys.executable,
        "-m",
        "klayout_tools.cli",
        "netlist",
        str(sheet),
        "-o",
        str(deck / "top.spice"),
        "--rcfile",
        str(deck / "rc"),
        "--block",
    ]
    assert main([*argv[3:], "--format", "json"]) == 0  # a deck for --check to compare
    capsys.readouterr()
    repo = _repo(tmp_path)
    inventory = _inv(
        repo, [{"name": "netlist", "argv": [*argv, "--check", "--format", "json"]}]
    )

    assert _attest(inventory) == 0

    [check] = _commands(json.loads(capsys.readouterr().out))
    assert (check["passed"], check["exit_status"], _warned(check, _MISSING)) == (
        True,
        0,
        True,
    )
