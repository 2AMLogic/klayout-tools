"""Netlist layouts in which a rewritten closure copy can load another file
than the netlist it was made from (issue #10288).

Every layout is one ``V1 d 0 1`` across one resistor ``dut``, so the current
says which files were read: 1k beside the netlist, 2k where a copy must *not*
look, and four times the original once the override is applied. The
replacement lives in a directory of its own -- beside the netlist it would put
that directory back in ngspice's search list and hide the defect.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from helpers.sim_include_search_fixtures import _write

DUT = ".subckt dut a b\nR1 a b {RVAL}\n.ends\n"
REPLACEMENT = ".subckt dut a b\nR9 a b {4*RVAL}\n.ends\n"
NEAR = ".param RVAL=1k\n"
FAR = ".param RVAL=2k\n"
SECTION = ".lib tt\n{}.endl tt\n"


def body(root: Path, *cards: str) -> Path:
    """The netlist: ``cards``, then the source and the one instance."""
    text = "".join(f"{card}\n" for card in cards)
    return _write(root, "body.cir", f"* body\n{text}V1 d 0 1\nXR d 0 dut\n")


def replacement(root: Path) -> Path:
    return _write(root, "models/reduced/repl.cir", REPLACEMENT)


def _nested_param(root: Path, *, far: bool) -> Path:
    _write(root, "sub/frag.cir", f".inc deep/inner.cir\n{DUT}")
    _write(root, "deep/inner.cir", NEAR)
    if far:
        _write(root, "sub/deep/inner.cir", FAR)
    return body(root, '.include "sub/frag.cir"')


def _nested_definition(root: Path, *, far: bool) -> Path:
    _write(root, "sub/frag.cir", ".include deep/dut.cir\n")
    _write(root, "deep/dut.cir", NEAR + DUT)
    if far:
        _write(root, "sub/deep/dut.cir", FAR + DUT)
    return body(root, '.include "sub/frag.cir"')


def _unedited_sibling(root: Path, *, far: bool) -> Path:
    _write(root, "sub/frag.cir", DUT)
    _write(root, "other/side.cir", ".include deep/inner.cir\n")
    _write(root, "deep/inner.cir", NEAR)
    if far:
        _write(root, "other/deep/inner.cir", FAR)
    return body(root, ".include sub/frag.cir", ".include other/side.cir")


def _replacement_directory(root: Path) -> Path:
    _write(root, "sub/frag.cir", DUT)
    _write(root, "other/side.cir", ".include x.cir\n")
    _write(root, "other/x.cir", NEAR)
    _write(root, "models/reduced/x.cir", FAR)
    return body(root, ".include sub/frag.cir", ".include other/side.cir")


def _nested_library(root: Path, *, near: bool) -> Path:
    _write(root, "sub/frag.cir", f".lib deep/m.lib tt\n{DUT}")
    if near:
        _write(root, "deep/m.lib", SECTION.format(NEAR))
    _write(root, "sub/deep/m.lib", SECTION.format(FAR))
    return body(root, ".include sub/frag.cir")


def _flat_library(root: Path) -> Path:
    _write(root, "m.lib", SECTION.format(NEAR))
    return body(root, ".lib m.lib tt", DUT.rstrip())


def variables(root: Path) -> dict[str, str]:
    """The environment the ``variable`` layouts are read and run with."""
    return {"KLT_TEST_MODELS": str(root / "models"), "KLT_TEST_SUBDIR": "models"}


def _nested_variable(root: Path, card: str) -> Path:
    """``models.cir``, named through a variable one level down, includes a
    file that is beside the netlist and beside itself."""
    _write(root, "blk/f.cir", f"{card}\n{DUT}")
    _write(root, "models/models.cir", ".include corner.inc\n")
    _write(root, "models/models.lib", SECTION.format(".include corner.inc\n"))
    _write(root, "corner.inc", NEAR)
    _write(root, "models/corner.inc", FAR)
    return body(root, '.include "blk/f.cir"')


def _second_path(root: Path) -> Path:
    """``b/`` is searched only because ``b/common.cir``, a link to a file
    already read, is included from there."""
    _write(root, "a/common.cir", "* common\n")
    _write(root, "b/params.cir", NEAR)
    os.symlink("../a/common.cir", root / "b" / "common.cir")
    _write(root, "c/bias.cir", "* bias\n")
    _write(root, "c/params.cir", FAR)
    names = ("a/common.cir", "b/common.cir", "c/bias.cir", "params.cir")
    return body(root, *(f".include {name}" for name in names), DUT.rstrip())


#: The issue's letter, or a name for a layout found in review -> ``(build(root)
#: -> netlist, current without the override in mA)``. The override must read a
#: quarter of it.
OVERRIDE_LAYOUTS: dict[str, tuple[Callable[[Path], Path], float]] = {
    "A": (lambda root: _nested_param(root, far=True), -1.0),
    "B": (lambda root: _nested_param(root, far=False), -1.0),
    "C": (lambda root: _unedited_sibling(root, far=True), -1.0),
    "D": (lambda root: _unedited_sibling(root, far=False), -1.0),
    "E": (lambda root: _nested_definition(root, far=False), -1.0),
    "F": (lambda root: _nested_definition(root, far=True), -1.0),
    "G": (lambda root: _nested_library(root, near=True), -1.0),
    "H": (lambda root: _nested_library(root, near=False), -0.5),
    "I": (_flat_library, -1.0),
    "K": (_replacement_directory, -1.0),
    "variable": (
        lambda root: _nested_variable(root, ".include $KLT_TEST_MODELS/models.cir"),
        -1.0,
    ),
    "variable-quoted": (
        lambda root: _nested_variable(root, ".inc '$KLT_TEST_MODELS/models.cir'"),
        -1.0,
    ),
    "variable-relative": (
        lambda root: _nested_variable(root, ".include $KLT_TEST_SUBDIR/models.cir"),
        -1.0,
    ),
    "variable-library": (
        lambda root: _nested_variable(root, '.lib "$KLT_TEST_MODELS/models.lib" tt'),
        -1.0,
    ),
    "second-path": (_second_path, -1.0),
}


def _touched(root: Path) -> dict[str, str]:
    """An edit that changes no circuit, but shifts the directives' lines."""
    return {"sub/frag.cir": "* edited\n" + (root / "sub/frag.cir").read_text()}


def _edited_include(root: Path) -> tuple[Path, dict[str, str]]:
    return _nested_param(root, far=True), _touched(root)


def _edited_instance(root: Path) -> tuple[Path, dict[str, str]]:
    _write(root, "sub/frag.cir", ".include deep/inst.cir\n")
    _write(root, "deep/inst.cir", "XR d 0 dut r=1k\n")
    netlist = _write(
        root,
        "body.cir",
        "* body\n.include sub/frag.cir\nV1 d 0 1\n"
        ".subckt dut a b r=1\nR1 a b {r}\n.ends\n",
    )
    return netlist, {"deep/inst.cir": "XR d 0 dut r=4k\n"}


def _edited_library(root: Path) -> tuple[Path, dict[str, str]]:
    return _nested_library(root, near=True), _touched(root)


#: The shared closure writer's cases -> ``(build(root) -> (netlist, {file:
#: edited text}), current of the copy in mA)``. The caller edits the netlist
#: itself as well, as ``mismatch_sensitivity`` always does.
WRITER_LAYOUTS: dict[
    str, tuple[Callable[[Path], tuple[Path, dict[str, str]]], float]
] = {
    "S1": (_edited_include, -1.0),
    "S2": (_edited_instance, -0.25),
    "S3": (_edited_library, -1.0),
}
