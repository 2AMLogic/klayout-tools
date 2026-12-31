"""Which instances a macro PDN grid's ``-instances`` argument selects (#12384).

pdngen reads ``define_pdn_grid -instances`` as a Tcl list of regular
expressions and runs each one, unanchored, over every instance name::

    foreach inst [[ord::get_db_block] getInsts] {
      if { [regexp $pattern [$inst getName]] != 0 } { lappend insts $inst }
    }

These tests feed the emitted word to a real Tcl interpreter running that same
loop, so they need no OpenROAD. The live half is
``test_place_and_route_macro_pdn_selection_live.py``.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys

import pytest

from klayout_tools.place_and_route_pdn_script import _pdn_instances_arg
from klayout_tools.place_and_route_script import _macro_pdn_grid_lines

#: Run in a child interpreter: ``tkinter`` must not linger in this process's
#: ``sys.modules`` (some vendor PCells behave differently when it does).
_ENGINE_GET_INSTS = """
import json, sys, tkinter
tcl = tkinter.Tcl()
words, names = json.loads(sys.argv[1])
selected = []
for word in words:
    tcl.eval("set patterns {" + word + "}")
    patterns = tcl.splitlist(tcl.getvar("patterns"))
    selected.append([
        name for name in names
        if any(tcl.getboolean(tcl.call("regexp", p, name)) for p in patterns)
    ])
print(json.dumps(selected))
"""


def _engine_selection(words: list[str], names: list[str]) -> list[list[str]]:
    """For each ``-instances {word}``, the ``names`` pdngen would select."""
    if importlib.util.find_spec("_tkinter") is None:
        pytest.skip("this Python build has no Tcl interpreter")
    result = subprocess.run(
        [sys.executable, "-c", _ENGINE_GET_INSTS, json.dumps([words, names])],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("instance", "lookalikes"),
    [
        ("u_sub/u_mem", ["u_sub/u_mem_b", "x/u_sub/u_mem"]),
        ("u_sub/u_mem_b", ["u_sub/u_mem"]),
        ("u_sram", ["u_sram2", "top/u_sram", "xu_sram"]),
        (r"g_bank\[0\].u_mem", [r"g_bank\[0\]_u_mem", r"g_bank\[0\].u_mem_b"]),
        (r"g\[0\]", [r"g\[1\]", "g0", "g[0]"]),
        ("g[0]", ["g0", r"g\[0\]"]),
        (r"x\y", ["xy"]),
        ("a*b?c", ["aabbc", "ac"]),
        ("a+b", ["aab", "ab"]),
        ("a(1)", ["a1"]),
        ("a|b", ["a", "b"]),
        ("a{2}", ["aa"]),
        ("a^b$c", ["abc"]),
    ],
)
def test_pdn_instances_arg_selects_only_its_instance(instance, lookalikes):
    names = [*lookalikes, instance]
    assert _engine_selection([_pdn_instances_arg(instance)], names) == [[instance]]


@pytest.mark.parametrize(
    "order",
    [("u_sub/u_mem", "u_sub/u_mem_b"), ("u_sub/u_mem_b", "u_sub/u_mem")],
    ids=["short_first", "long_first"],
)
def test_macro_pdn_grids_select_their_own_instance_in_either_order(order):
    """The reported failure: ``u_sub/u_mem``'s grid also claimed
    ``u_sub/u_mem_b``, leaving that macro's own grid uncreated (PDN-0217)."""
    halo = {"left": 5.0, "bottom": 5.0, "right": 5.0, "top": 5.0}
    macros = [
        {"instance": name, "halo": halo, "power_ground_layers": ["met3"]}
        for name in order
    ]
    lines = _macro_pdn_grid_lines(
        macros, {"straps": [{"layer": "met3"}, {"layer": "met4"}]}
    )
    words = [
        re.search(r"-instances \{(.*)\} -halo ", line).group(1)
        for line in lines
        if line.startswith("define_pdn_grid -macro ")
    ]
    assert _engine_selection(words, list(order)) == [[name] for name in order]
