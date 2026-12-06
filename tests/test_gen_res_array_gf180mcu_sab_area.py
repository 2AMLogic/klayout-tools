"""The gf180mcu `res_array` salicide-block finding `SB.13` exposes (#9059)."""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import make_install
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate


@pytest.fixture()
def gf180mcu_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "gf180mcuD", assets=())
    return root


def test_default_res_array_sab_is_under_sb13_minimum(gf180mcu_root, tmp_path):
    """Tripwire for the allowance `assert_gen_drc_clean` grants the default
    gf180mcu `res_array` (`helpers/drc_known_findings.py`): each unit's SAB is
    `length_um` by `width_um + 2 * 0.22`, 1.72um^2 at the defaults, under
    `SB.13`'s 2um^2. When #9085 lands this test fails -- which is the point:
    delete it and the matching allowance, restoring the plain clean
    assertions."""
    output = tmp_path / "res_array.gds"
    generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(gf180mcu_root)},
            "options": {"output": str(output)},
        }
    )

    report = run_drc(str(output), "gf180mcu")

    assert set(report["rule_counts"]) == {"sab.area.1"}, report["rule_counts"]
