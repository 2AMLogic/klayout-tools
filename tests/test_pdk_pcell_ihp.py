"""IHP PCell libraries load for both processes (issue #11790).

The fixtures mirror IHP-Open-PDK's layout with stub code: ``ihp-sg13g2`` ships
the ``pycell4klayout-api`` shim (``cni``), ``ihp-sg13cmos5l`` symlinks to it,
and each process's package binds its library to the KLayout *technology* name
(``sg13g2`` / ``sg13cmos5l``), not the install's variant name.

``klt`` runs in a fresh process each time: it must work without the caller's
``PYTHONPATH``, stdout must be pure JSON, and ``cni`` and the vendor package
names are process-global once imported.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import klayout.db as kdb
import pytest

from helpers.ihp_pcell_fixtures import (
    PROCESSES,
    PYTHON_DIR,
    clean_env,
    ihp_tree,
    klt_gen,
    listing_report,
)
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import pdk, pdk_pcell
from klayout_tools._pdk_pcell_registration import libraries_for_technology

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize(("variant", "technology"), PROCESSES)
def test_library_bound_to_the_process_technology_lists(tmp_path, variant, technology):
    root, package = ihp_tree(tmp_path, variant, technology)

    report, stderr = listing_report(root, variant)

    assert report["unavailable"] == []
    assert [(lib["library"], lib["package"]) for lib in report["libraries"]] == [
        ("SG13_dev", package)
    ]
    assert "vendor warning on import" in stderr
    assert "vendor print on import" in stderr
    assert "vendor native buffer on import" in stderr
    assert "vendor original stdout on import" in stderr
    assert "vendor logging on import" in stderr


@pytest.mark.parametrize(("variant", "technology"), PROCESSES)
def test_library_bound_to_the_process_technology_draws(tmp_path, variant, technology):
    root, _package = ihp_tree(tmp_path, variant, technology)
    output = tmp_path / "box.gds"

    result = klt_gen(root, variant, "--pdk-pcell", "SG13_dev/Box", "-o", str(output))

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["bbox_um"] == {
        "x0": 0.0,
        "y0": 0.0,
        "x1": 1.0,
        "y1": 1.0,
    }
    for channel in ("warning", "print", "stderr", "native buffer", "original stdout"):
        assert f"vendor {channel} while drawing" in result.stderr
    layout = kdb.Layout()
    layout.read(str(output))
    index = layout.find_layer(kdb.LayerInfo(1, 0))
    assert not layout.top_cell().bbox_per_layer(index).empty()


@pytest.mark.parametrize("variant", ["ihp-sg13g2", "ihp-sg13cmos5l"])
def test_library_bound_to_an_unrelated_technology_is_excluded(tmp_path, variant):
    technology = variant.removeprefix("ihp-")
    root, package = ihp_tree(tmp_path, variant, technology)
    init = root / variant / PYTHON_DIR / package / "__init__.py"
    init.write_text(init.read_text().replace(f'"{technology}"', '"sky130A"'))

    report, _stderr = listing_report(root, variant)

    assert report["libraries"] == []
    assert report["unavailable"] == []


@pytest.mark.parametrize("variant_and_technology", PROCESSES)
def test_missing_shim_is_reported_by_listing_and_pdk_find(
    tmp_path, variant_and_technology
):
    variant, technology = variant_and_technology
    root, package = ihp_tree(tmp_path, variant, technology, shim=False)

    report, _stderr = listing_report(root, variant)

    [entry] = report["unavailable"]
    assert (entry["package"], entry["missing_dependency"]) == (package, "cni")
    assert "PDK's own bundled compat shim 'cni'" in entry["reason"]
    assert pdk.find_pdk(variant=variant, root=str(root))["pcell_shim"] == "missing"


def test_cmos5l_shim_entry_matches_sg13g2_and_says_it_is_a_symlink():
    g2 = pdk_pcell._VENDOR_COMPAT_SHIMS["sg13g2_pycell_lib"]
    cmos5l = pdk_pcell._VENDOR_COMPAT_SHIMS["sg13cmos5l_pycell_lib"]

    assert cmos5l.sys_path_hint == g2.sys_path_hint
    assert cmos5l.shim_root == g2.shim_root
    assert cmos5l.provides_module == "cni"
    assert cmos5l.needs_tkinter_workaround is True
    assert "symlink into ihp-sg13g2" in cmos5l.source_hint
    assert "symlink" not in g2.source_hint


@pytest.mark.parametrize(("variant", "technology"), PROCESSES)
def test_closed_stderr_reader_loses_only_the_vendor_output(
    tmp_path, variant, technology
):
    root, package = ihp_tree(tmp_path, variant, technology)
    output = tmp_path / "box.gds"
    read_end, write_end = os.pipe()
    os.close(read_end)

    try:
        listing = klt_gen(root, variant, "--list-pdk-pcells", stderr=write_end)
        drawing = klt_gen(
            root,
            variant,
            "--pdk-pcell",
            "SG13_dev/Box",
            "-o",
            str(output),
            stderr=write_end,
        )
    finally:
        os.close(write_end)

    assert (listing.returncode, drawing.returncode) == (0, 0)
    report = json.loads(listing.stdout)
    assert report["unavailable"] == []
    assert [lib["package"] for lib in report["libraries"]] == [package]
    assert json.loads(drawing.stdout)["bbox_um"]["x1"] == 1.0


#: Lists sg13g2 from one root, then cmos5l from another, in one process.
_TWO_LISTINGS = """\
import json
import sys

from klayout_tools import pdk_pcell

pdk_pcell.list_pdk_pcells("ihp-sg13g2", sys.argv[1])
print(json.dumps(pdk_pcell.list_pdk_pcells("ihp-sg13cmos5l", sys.argv[2])))
"""


def _second_listing(first, second):
    result = subprocess.run(
        [sys.executable, "-c", _TWO_LISTINGS, str(first), str(second)],
        capture_output=True,
        text=True,
        env=clean_env(),
        cwd=first,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_one_install_shares_its_shim_through_the_symlink(tmp_path):
    root, _package = ihp_tree(tmp_path, "ihp-sg13g2", "sg13g2")
    ihp_tree(tmp_path, "ihp-sg13cmos5l", "sg13cmos5l")

    report = _second_listing(root, root)

    assert report["unavailable"] == []
    assert [lib["library"] for lib in report["libraries"]] == ["SG13_dev"]


@pytest.mark.parametrize("second_has_shim", [True, False])
def test_shim_imported_from_another_install_is_refused(tmp_path, second_has_shim):
    first, _package = ihp_tree(tmp_path, "ihp-sg13g2", "sg13g2", name="first")
    second, package = ihp_tree(
        tmp_path,
        "ihp-sg13cmos5l",
        "sg13cmos5l",
        name="second",
        shim=second_has_shim,
    )

    report = _second_listing(first, second)

    assert report["libraries"] == []
    [entry] = report["unavailable"]
    assert (entry["package"], entry["missing_dependency"]) == (package, None)
    assert "compat shim 'cni' resolves to" in entry["reason"]
    assert str(first) in entry["reason"] and str(second) in entry["reason"]


class _Handle:
    """What :func:`libraries_for_technology` reads of a registered library."""

    def __init__(self, ident, *technologies):
        self.ident = ident
        self.bound = list(technologies)

    def _destroyed(self):
        return False

    def id(self):
        return self.ident

    def name(self):
        return "devices"

    def technologies(self):
        return self.bound


@pytest.mark.parametrize("order", [1, -1])
def test_variant_wins_over_family_which_wins_over_unbound(order):
    ranked = [_Handle(0, "gf180mcuD"), _Handle(1, "gf180mcu"), _Handle(2)]
    registry = SimpleNamespace(library_by_id={h.id(): h for h in ranked}.__getitem__)

    def selected(handles):
        [entry] = libraries_for_technology(
            [("pkg", handle) for handle in handles[::order]],
            "gf180mcuD",
            SimpleNamespace(Library=registry),
        )
        return entry["handle"]

    assert selected(ranked) is ranked[0]
    assert selected(ranked[1:]) is ranked[1]
