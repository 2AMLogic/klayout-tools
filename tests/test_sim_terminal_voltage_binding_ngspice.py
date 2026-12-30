"""``checks.terminal_voltage`` (issue #12146): a device is graded only with
evidence of which call ngspice simulated and of the nodes it bound. Real runs.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim

pytestmark = [pytest.mark.usefixtures("real_build_identity_git"), _SKIP_NO_NGSPICE]


def _all(limit: float) -> dict[str, float]:
    return dict.fromkeys(("vgs", "vgd", "vds", "vgb", "vdb", "vsb"), limit)


def _checks(limits: dict) -> dict:
    return {"terminal_voltage": {"limits": limits}}


def _write(tmp_path: Path, netlist: str, request: dict) -> Path:
    (tmp_path / "dut.cir").write_text(netlist)
    path = tmp_path / "request.json"
    analysis = {"kind": "tran", "args": "0.1n 10n"}
    path.write_text(json.dumps({"netlist": "dut.cir", "analysis": analysis, **request}))
    return path


def _devices(corner: dict) -> dict[str, dict]:
    return {d["instance"]: d for d in corner["terminal_voltage"]["devices"]}


def _graded(tmp_path: Path, netlist: str, model: str, **options) -> dict:
    """One corner of ``netlist`` with every pair of ``model`` rated 1 V."""
    request = {"checks": _checks({model: _all(1), "thin": _all(1)})}
    path = _write(tmp_path, netlist, {**request, **options})
    return sim.run_sim(str(path), backend="local")["corners"][0]


def _unresolved(corner: dict) -> list[tuple[str, str]]:
    return [
        (u["instance"], u["reason"]) for u in corner["terminal_voltage"]["unresolved"]
    ]


_PLAIN_WRAPPER = """\
.model nm nmos level=1
.subckt nfetwrap d g s b
M1 d g s b nm
.ends
"""


@pytest.mark.parametrize("cold", ["cold", "hot"], ids=["other-nodes", "same-nodes"])
def test_an_inactive_wrapper_takes_no_credit_for_another_call(tmp_path, cold):
    # The simulated `Xsw` is a `.lib` cell that discovery does not read.
    (tmp_path / "wrap.inc").write_text(_PLAIN_WRAPPER)
    (tmp_path / "hidden.lib").write_text(
        ".lib tt\n.subckt hidden d g\nM1 d g 0 0 thin\n.ends\n"
        ".model thin nmos level=1\n.endl\n"
    )
    netlist = (
        f'.lib "{tmp_path / "hidden.lib"}" tt\n.include wrap.inc\n'
        f"Vd d 0 0.5\nVh hot 0 3\nVc cold 0 0.2\n.if (1)\nXsw d hot hidden\n"
        f".else\nXsw d {cold} 0 0 nfetwrap\n.endif\n"
    )
    corner = _graded(tmp_path, netlist, "nfetwrap")
    assert corner["status"] == "inconclusive"
    assert corner["terminal_voltage"]["devices"] == []
    assert _unresolved(corner) == [("Xsw", "ambiguous_instance")]


def test_a_literal_gnd_net_is_graded_on_its_own_voltage(tmp_path):
    (tmp_path / "wrap.inc").write_text(_PLAIN_WRAPPER)
    netlist = (
        ".include wrap.inc\nVd d 0 0.5\nVg gnd 0 3\nX1 d gnd 0 0 nfetwrap\n"
        "M2 d gnd 0 0 nm\n"
    )
    request = {
        "checks": _checks({"nfetwrap": _all(1), "nm": _all(1)}),
        "options": {"ngspice_init": ["set no_auto_gnd"]},
    }
    path = _write(tmp_path, netlist, request)
    corner = sim.run_sim(str(path), backend="local")["corners"][0]
    assert corner["terminal_voltage"]["unresolved"] == []
    devices = _devices(corner)
    for name in ("X1", "M2"):
        assert devices[name]["nodes"]["gate"] == "gnd"
        assert devices[name]["pairs"]["vgs"]["peak_v"] == pytest.approx(3.0)
    assert corner["status"] == "fail"


def test_a_global_declared_in_a_lib_section_is_not_graded_on_the_call(tmp_path):
    (tmp_path / "wrap.inc").write_text(
        ".model nm nmos level=1\n.subckt nfetwrap d hot s b\nM1 d hot s b nm\n.ends\n"
    )
    (tmp_path / "g.lib").write_text(".lib tt\n.global hot\n.endl\n")
    netlist = (
        f'.lib "{tmp_path / "g.lib"}" tt\n.include wrap.inc\n'
        "Vd d 0 0.5\nVh hot 0 3\nVc cold 0 0.2\nX1 d cold 0 0 nfetwrap\n"
    )
    corner = _graded(tmp_path, netlist, "nfetwrap")
    assert corner["status"] == "inconclusive"
    assert corner["terminal_voltage"]["devices"] == []
    assert _unresolved(corner) == [("X1", "uncertain_binding")]
