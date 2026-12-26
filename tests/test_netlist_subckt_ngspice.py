"""Live-``ngspice`` pins for the ``--subckt`` definition scan (issue #10851).

``klayout_tools.netlist_subckt`` reads comments, ``+`` continuations and
``.macro`` the way ngspice does, so that a second definition the simulator
would use cannot slip past as a ``match``. Each spelling is run beside a plain
``.subckt cell`` of another value, and the measured current says ngspice read
it as ``cell``.

Skipped when ngspice is absent or ``KLT_SKIP_NGSPICE_TESTS=1``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest

from test_netlist_subckt import OTHER_SPELLINGS, PLAIN

pytestmark = pytest.mark.skipif(
    shutil.which("ngspice") is None or os.environ.get("KLT_SKIP_NGSPICE_TESTS") == "1",
    reason="ngspice not installed",
)


def _amps(tmp_path, definitions: str) -> float | None:
    """The current into one instance of ``cell`` at 1 V, or ``None``."""
    deck = (
        "* title\nV1 n1 0 1\nX1 n1 0 cell\n"
        + definitions
        + ".control\nop\nprint -i(v1)\n.endc\n.end\n"
    )
    (tmp_path / "deck.cir").write_text(deck, encoding="utf-8")
    result = subprocess.run(
        ["ngspice", "-b", "deck.cir"],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(tmp_path),
        check=False,
    )
    found = re.search(r"-i\(v1\)\s*=\s*(\S+)", result.stdout)
    return float(found.group(1)) if found else None


@pytest.mark.parametrize("other", OTHER_SPELLINGS.values(), ids=OTHER_SPELLINGS)
def test_ngspice_reads_the_spelling_as_a_definition_of_cell(tmp_path, other):
    assert _amps(tmp_path, other) == pytest.approx(1 / 9000, rel=1e-3)


def test_ngspice_reads_a_dollar_glued_to_the_name_as_part_of_it(tmp_path):
    """``.subckt cell$old`` is not a second ``cell``."""
    other = ".subckt cell$old a b\nR1 a b 9k\n.ends\n"
    assert _amps(tmp_path, other + PLAIN) == pytest.approx(1e-3, rel=1e-3)
    assert _amps(tmp_path, other) is None
