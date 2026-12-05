"""`klt gen --pdk-pcell`'s output stream dbu (issue #8845) -- resolved exactly
as the built-in generators resolve theirs (#5721): the family's required
**stream** dbu when it declares one (gf180mcu's native runset rejects any dbu
but 0.001), else the tech LEF `DATABASE MICRONS` unit, else the historical
0.001 default. Split out of `tests/test_gen_pdk_pcell.py` for that file's
file-size ratchet (issue #2766); the toy vendor PyCell fixture is imported
from it, so the public `generate_pdk_pcell` path is exercised against the
same fabricated library. The missing-tech-LEF fallback (0.001) is covered by
`test_gen_pdk_pcell.py`'s `test_generate_pdk_pcell_writes_gds_and_matches_contract`."""

import pytest

from klayout_tools import pdk
from klayout_tools.pdk_pcell import generate_pdk_pcell
from test_gen_output_dbu import _write_gen_dbu_tech_lef
from test_gen_pdk_pcell import _toy_pdk

#: The `libs.ref/<library>` each fabricated variant's tech LEF lives under --
#: the family's real standard-cell library name, as `test_gen_output_dbu.py`
#: uses it (the lookup is family-wide, so the name itself is not load-bearing).
_CELL_LIBRARY = {
    "gf180mcuD": "gf180mcu_fd_sc_mcu9t5v0",
    "sky130A": "sky130_fd_sc_hd",
}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Scrub PDK env vars and empty the host search space -- see test_pdk.py."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


def _generate_and_reopen(tmp_path, variant, database_microns):
    """Fabricate a toy ``variant`` install whose tech LEF declares
    ``DATABASE MICRONS <database_microns>``, instantiate its toy box PCell at
    a requested 3 x 1.5 um through the public ``generate_pdk_pcell`` path,
    then reopen the written GDS in a fresh KLayout layout.

    Returns ``(report, file_layout, pdk_info)``.
    """
    import klayout.db as kdb

    root, _package, library, cell = _toy_pdk(tmp_path, variant=variant)
    _write_gen_dbu_tech_lef(
        root / variant, _CELL_LIBRARY[variant], "nom", database_microns
    )
    output = tmp_path / "toy_0.gds"

    report = generate_pdk_pcell(
        {
            "pdk_pcell": f"{library}/{cell}",
            "pdk": {"variant": variant, "root": str(root)},
            "params": {"w_um": 3.0, "h_um": 1.5},
            "options": {"cell_name": "toy_0", "output": str(output)},
        }
    )

    layout = kdb.Layout()
    layout.read(str(output))
    return report, layout, pdk.find_pdk(variant=variant, root=str(root))


def test_generate_pdk_pcell_writes_required_stream_dbu_despite_disagreeing_tech_lef(
    tmp_path,
):
    """The core #8845 contract: a resolved gf180mcuD PDK whose tech LEF
    declares `DATABASE MICRONS 2000` -- which really resolves to 0.0005 via
    `pdk.resolve_pdk_dbu`, so the 0.001 fallback cannot pass this by accident
    -- still produces a vendor-PCell GDS at the family's required **stream**
    dbu 0.001, reports `dbu_um: 0.001`, and keeps the requested 3 x 1.5 um
    box at 3 x 1.5 um on the way out (the vendor's 0.001-grid geometry is
    not re-quantised onto the LEF's finer grid)."""
    report, layout, info = _generate_and_reopen(tmp_path, "gf180mcuD", 2000)

    assert pdk.resolve_pdk_dbu(info) == pytest.approx(0.0005)

    assert report["dbu_um"] == pytest.approx(0.001)
    assert layout.dbu == pytest.approx(0.001)
    assert report["bbox_um"]["x1"] == pytest.approx(3.0)
    assert report["bbox_um"]["y1"] == pytest.approx(1.5)
    box = layout.cell("toy_0").bbox()
    assert box.width() * layout.dbu == pytest.approx(3.0)
    assert box.height() * layout.dbu == pytest.approx(1.5)


def test_generate_pdk_pcell_fallthrough_writes_tech_lef_dbu(tmp_path):
    """The fall-through half of #8845: sky130A declares no family stream
    requirement, so a vendor PCell for it is written at its tech-LEF dbu --
    `DATABASE MICRONS 2000` gives 0.0005, the readable LEF unit the
    pre-#8845 code already used, unchanged -- with the same 3 x 1.5 um box
    intact on that finer grid."""
    report, layout, info = _generate_and_reopen(tmp_path, "sky130A", 2000)

    assert pdk.resolve_pdk_dbu(info) == pytest.approx(0.0005)

    assert report["dbu_um"] == pytest.approx(0.0005)
    assert layout.dbu == pytest.approx(0.0005)
    box = layout.cell("toy_0").bbox()
    assert box.width() * layout.dbu == pytest.approx(3.0)
    assert box.height() * layout.dbu == pytest.approx(1.5)
