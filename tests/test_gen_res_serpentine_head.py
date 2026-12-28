"""``res_array`` serpentine describe-vs-build head length (issue #9805).

Split from ``test_gen_res_serpentine.py`` (file-size ratchet). After #9799 the
head length a ``res_array`` is built from is ``_res_unit_head_len_um``: the
larger of the #5704 PDK table and the SalBlock-to-contact clearance. The
serpentine (``runs > 1``) describe path kept calling the table-only
``_res_head_len_um``, so ``klt gen --describe`` could report a different head
than the PCell draws the moment a family with a clearance entry becomes
serpentine-capable. These tests pin that the describe record, the
``layer_params`` the PCell draws from, and the drawn poly all agree.
"""

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen
from klayout_tools.gen import generate
from klayout_tools.gen_res_head import _res_head_len_um
from klayout_tools.gen_res_serpentine import _res_array_layer_params
from klayout_tools.pdk import find_pdk

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: A SalBlock-to-contact head longer than sky130 ``high``'s 2.16um table head
#: (#5704), so the two resolvers return different values for the request below.
_SAB_HEAD_UM = 3.0

_PARAMS = {"flavor": "high", "width_um": 1.41, "length_um": 600.0, "runs": 2}


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


@pytest.fixture()
def sab_head_longer_than_the_table(monkeypatch):
    """No reachable serpentine family has a SalBlock clearance today (sky130
    has none), so ``_res_unit_head_len_um`` equals the table head and a describe
    path reverted to ``_res_head_len_um`` would go unnoticed. Give the clearance
    resolver a value that makes them differ."""
    monkeypatch.setattr(
        "klayout_tools.gen_res_head._res_sab_head_len_um",
        lambda family, flavor, metal_level=0: _SAB_HEAD_UM,
    )
    assert _res_head_len_um("sky130", "high") == pytest.approx(2.16)


def _poly_width_um(gds):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds))
    pair = gen.PDK_ROLE_LAYERS["sky130"]["poly"]
    poly = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(*pair))).merged()
    return poly.bbox().width() * layout.dbu


@pytest.mark.usefixtures("sab_head_longer_than_the_table")
def test_serpentine_describe_head_length_is_the_one_the_build_draws(tmp_path, pdk_root):
    output = tmp_path / "cell.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": _PARAMS,
            "options": {"output": str(output), "cell_name": "serp"},
        }
    )

    pdk_info = find_pdk(variant="sky130A", root=str(pdk_root))
    built = _res_array_layer_params(pdk_info, {**_PARAMS, "spacing_um": 0.5})
    assert built["res_head_len_um"] == pytest.approx(_SAB_HEAD_UM)

    serpentine = report["drc_hints"]["serpentine"]
    assert serpentine["head_length_um"] == pytest.approx(built["res_head_len_um"])
    assert serpentine["head_length_um"] != pytest.approx(
        _res_head_len_um("sky130", "high")
    )
    # The poly spans head + run in x; what is left of it after the run is the
    # head the PCell actually drew.
    drawn_head_um = _poly_width_um(output) - serpentine["run_length_um"]
    assert drawn_head_um == pytest.approx(serpentine["head_length_um"], abs=1e-6)
