"""An IHP-shaped PDK install with stub vendor code, and ``klt gen`` run on it.

The layout mirrors IHP-Open-PDK: ``ihp-sg13g2`` ships the
``pycell4klayout-api`` shim (``cni``), ``ihp-sg13cmos5l`` symlinks to it, and
each process's package binds its library to the KLayout *technology* name
(``sg13g2`` / ``sg13cmos5l``), not the install's variant name.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import partial

from helpers.pdk_install_fixtures import make_install

_make_install = partial(make_install, assets=("klayout",))

PYTHON_DIR = "libs.tech/klayout/python"

PROCESSES = [("ihp-sg13g2", "sg13g2"), ("ihp-sg13cmos5l", "sg13cmos5l")]

#: ``cni`` leaves ``tkinter`` imported, as the real shim's ``cni.dlo`` does;
#: the PCell then draws nothing unless klt removes it first. The library writes
#: on import and while drawing, through each of the channels a vendor has: KLayout's
#: logger, Python's two streams, the original ``sys.__stdout__`` behind them and
#: C's buffered ``stdout``. It logs on import too, and imports part of ``cni``
#: only when it draws.
_VENDOR_PACKAGE = """\
import ctypes
import logging
import sys

from cni.tech import Tech

import pya


class Box(pya.PCellDeclarationHelper):
    def __init__(self):
        super().__init__()
        self.param("layer", self.TypeLayer, "Layer", default=pya.LayerInfo(1, 0))

    def display_text_impl(self):
        return "Box"

    def produce_impl(self):
        from cni.units import SIDE

        print("vendor print while drawing")
        print("vendor original stdout while drawing", file=sys.__stdout__)
        print("vendor stderr while drawing", file=sys.stderr)
        pya.Logger.warn("vendor warning while drawing")
        ctypes.CDLL(None).puts(b"vendor native buffer while drawing")
        if "tkinter" in sys.modules:
            return
        index = self.cell.layout().layer(self.layer)
        self.cell.shapes(index).insert(pya.DBox(0.0, 0.0, SIDE, SIDE))


class Library(pya.Library):
    def __init__(self):
        super().__init__()
        self.technology = "{technology}"
        self.layout().register_pcell("Box", Box())
        self.register("{library}")


print("vendor print on import")
print("vendor original stdout on import", file=sys.__stdout__)
logging.warning("vendor logging on import")
pya.Logger.warn("vendor warning on import")
Library()
ctypes.CDLL(None).puts(b"vendor native buffer on import")
"""


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def ihp_tree(
    tmp_path,
    variant,
    technology,
    *,
    library="SG13_dev",
    shim=True,
    side=1.0,
    name="pdk_install",
):
    """An IHP-shaped root holding ``variant``; returns ``(root, package)``.

    The shim lives in ``ihp-sg13g2``. ``shim=False`` leaves it unpopulated, so
    on cmos5l the symlink dangles. ``side`` is the box this shim's ``cni`` draws.
    """
    root = tmp_path / name
    python_dir = _make_install(root, variant) / PYTHON_DIR
    python_dir.mkdir(parents=True)
    if shim:
        owner = root / "ihp-sg13g2" / PYTHON_DIR / "pycell4klayout-api"
        cni = owner / "source" / "python" / "cni"
        # No __init__.py: upstream's ``cni`` is a namespace package.
        _write(
            cni / "tech.py",
            "import sys\nsys.modules['tkinter'] = sys\nclass Tech:\n    pass\n",
        )
        _write(cni / "units.py", f"SIDE = {side}\n")
    if variant != "ihp-sg13g2":
        (python_dir / "pycell4klayout-api").symlink_to(
            "../../../../ihp-sg13g2/libs.tech/klayout/python/pycell4klayout-api"
        )
    package = f"{technology}_pycell_lib"
    _write(
        python_dir / package / "__init__.py",
        _VENDOR_PACKAGE.format(technology=technology, library=library),
    )
    return root, package


def clean_env():
    # PYTHONUNBUFFERED would also unbuffer C's stdout and hide what it holds.
    dropped = ("PYTHONPATH", "PYTHONUNBUFFERED", "PDK", "PDK_ROOT")
    return {key: value for key, value in os.environ.items() if key not in dropped}


def klt_gen(root, variant, *args, stderr=subprocess.PIPE, env=None):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "gen",
            *args,
            "--pdk",
            variant,
            "--pdk-root",
            str(root),
            "--format",
            "json",
        ],
        stdout=subprocess.PIPE,
        stderr=stderr,
        text=True,
        env=env or clean_env(),
        cwd=root,
    )


def listing_report(root, variant, env=None):
    result = klt_gen(root, variant, "--list-pdk-pcells", env=env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), result.stderr
