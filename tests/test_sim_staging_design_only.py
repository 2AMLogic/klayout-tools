"""What a design-only scan (``stage_netlist(design_only=True)``) does with a
netlist's ``.lib`` cards, against the staging an uploaded netlist gets
(issue #10617). Path resolution over files in ``tmp_path``: no ngspice.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim_staging as st
from test_sim_staging import _stage, _write


@pytest.mark.parametrize(
    ("card", "refusal"),
    [
        (".lib {lib} tt\n", "not under \\$PDK_ROOT"),
        (".lib {lib}\n+ tt\n", "`\\+` continuation"),
        (".lib\n+ {lib} tt\n", "`\\+` continuation"),
    ],
)
def test_only_an_uploaded_netlist_is_refused_for_an_absolute_lib(
    tmp_path, monkeypatch, card, refusal
):
    """A design-only scan uploads nothing: it leaves the library to the engine,
    as it does a relative one, and reads the includes (issue #10617)."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "local.lib", ".lib tt\n.endl tt\n")
    dut = _write(tmp_path, "dut.spice", "R1 a b 1k\n")
    card = card.format(lib=models)
    netlist = _write(tmp_path, "tb.spice", f"{card}.include dut.spice\n")

    with pytest.raises(st.IncludeStagingError, match=refusal):
        _stage(netlist)

    scan = _stage(netlist, design_only=True)
    assert [item.source_path for item in scan.files] == [str(netlist), str(dut)]
    assert scan.netlist.content == f'{card}.include "dut.spice"\n'
    assert scan.host_resolved_detail == ()


@pytest.mark.parametrize("design_only", [False, True])
def test_pdk_root_lib_rules_do_not_depend_on_the_scan(
    tmp_path, monkeypatch, design_only
):
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "m.lib", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    rooted = _write(tmp_path, "tb.spice", f".lib {models} tt\n")
    literal = _write(tmp_path, "lit.spice", ".lib $PDK_ROOT/sky130A/m.lib tt\n")

    staged = _stage(rooted, design_only=design_only)
    assert staged.netlist.content == '.lib "$PDK_ROOT/sky130A/m.lib" tt\n'
    assert staged.host_resolved_detail == (("$PDK_ROOT/sky130A/m.lib", "env_var"),)
    with pytest.raises(st.IncludeStagingError, match="names `\\$PDK_ROOT` literally"):
        _stage(literal, design_only=design_only)
