"""`klt gen --pdk-pcell` refuses a negative gf180mcu array or finger count
(issue #10730).

open_pdks gf180mcu's resistors hand ``array_x`` and ``array_y`` to KLayout's
``CellInstArray``, and its FETs do the same with ``nf``. KLayout reads a
negative count as a very large one, so the draw never returned and kept
allocating memory. klt refuses the request before the vendor draw starts.

The first part needs no PDK: a toy package under ``tmp_path`` registers the
15 affected cells, plus one with an unrelated integer parameter, under a
unique library name that is entered into klt's table under the vendor
library's own parameters. The toy raises where the real vendor hangs, so a
regressed check fails instead of stalling the run.

The second part draws from a real install and skips where there is none (CI
downloads no PDK). Each request runs in its own process under a timeout and,
on Linux, a memory cap.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import pdk_pcell_checks
from klayout_tools.cli import main
from klayout_tools.pdk import PdkNotFoundError, find_pdk, pdk_pcell_libraries
from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell
from test_gen_pdk_pcell import _make_install, _unique, _write_package

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_VARIANT = "gf180mcuD"
_VENDOR_LIBRARY = "gf180mcu_klayoutapi"
_FETS = ("nfet", "pfet", "nfet_06v0_nvt")
_RESISTORS = (
    "metal_resistor",
    "nplus_s_resistor",
    "nplus_u_resistor",
    "npolyf_s_resistor",
    "npolyf_u_resistor",
    "nwell_resistor",
    "pplus_s_resistor",
    "pplus_u_resistor",
    "ppolyf_s_resistor",
    "ppolyf_u_high_Rs_resistor",
    "ppolyf_u_resistor",
    "pwell_resistor",
)
_OTHER = "other_cell"

#: Every ``(cell, parameter)`` pair whose negative value hung.
_COUNTS = [(cell, "nf") for cell in _FETS] + [
    (cell, name) for cell in _RESISTORS for name in ("array_x", "array_y")
]

_PACKAGE = '''\
import pya

RECEIVED = []


class {klass}(pya.PCellDeclarationHelper):
    """A vendor cell whose integer parameters are ``counts``."""

    def __init__(self, cell, counts):
        super().__init__()
        self.cell_name = cell
        self.counts = counts
        for name in counts:
            self.param(name, self.TypeInt, "Count", default=1)

    def display_text_impl(self):
        return self.cell_name

    def produce_impl(self):
        values = {{name: getattr(self, name) for name in self.counts}}
        RECEIVED.append(values)
        if self.cell_name != "other_cell" and min(values.values()) < 0:
            raise ValueError("the real vendor never returns from this draw")
        self.cell.shapes(self.layout.layer(pya.LayerInfo(22, 0))).insert(
            pya.DBox(0, 0, 1, 1)
        )


class {libklass}(pya.Library):
    def __init__(self):
        super().__init__()
        self.description = "toy gf180mcu library"
        for cell in {fets!r}:
            self.layout().register_pcell(cell, {klass}(cell, ["nf"]))
        for cell in {resistors!r}:
            counts = ["array_x", "array_y"]
            self.layout().register_pcell(cell, {klass}(cell, counts))
        self.layout().register_pcell(
            "other_cell", {klass}("other_cell", ["offset"])
        )
        self.register("{library}")


{libklass}()
'''


def _toy_pdk(tmp_path):
    """A fabricated install shipping the toy library.

    Returns ``(root, package, library)``.
    """
    root = tmp_path / "pdk_install"
    package = _unique("countlib")
    library = _unique("toy_gf180mcu_klayoutapi")
    _write_package(
        _make_install(root, _VARIANT),
        package,
        _PACKAGE.format(
            klass=_unique("ToyCount"),
            libklass=_unique("ToyCountLibrary"),
            library=library,
            fets=_FETS,
            resistors=_RESISTORS,
        ),
    )
    return root, package, library


@pytest.fixture
def toy(tmp_path, monkeypatch):
    """The toy install with its library under the vendor library's rule."""
    root, package, library = _toy_pdk(tmp_path)
    monkeypatch.setitem(
        pdk_pcell_checks._COUNT_PARAMS,
        library,
        pdk_pcell_checks._COUNT_PARAMS[_VENDOR_LIBRARY],
    )
    return root, package, library


def _generate(root, library, cell, output, params):
    return generate_pdk_pcell(
        {
            "pdk_pcell": f"{library}/{cell}",
            "pdk": {"variant": _VARIANT, "root": str(root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )


def _received(package):
    return sys.modules[package].RECEIVED


@pytest.mark.parametrize("cell, name", _COUNTS)
@pytest.mark.parametrize("value", [-1, -100])
def test_a_negative_count_is_refused_before_the_draw(tmp_path, toy, cell, name, value):
    root, package, library = toy
    output = tmp_path / "cell.gds"

    with pytest.raises(PdkPCellError) as excinfo:
        _generate(root, library, cell, output, {name: value})

    message = str(excinfo.value)
    assert message.startswith(f"PDK PCell '{library}/{cell}': params.{name}={value} ")
    assert _received(package) == []
    assert not output.exists()


def test_every_negative_count_in_the_request_is_named(tmp_path, toy):
    root, _package, library = toy

    with pytest.raises(PdkPCellError, match="params.array_x=-2, params.array_y=-3 "):
        _generate(
            root,
            library,
            "nplus_u_resistor",
            tmp_path / "cell.gds",
            {"array_y": -3, "array_x": -2},
        )


@pytest.mark.parametrize("cell, name", _COUNTS)
@pytest.mark.parametrize("value", [0, 1, 3])
def test_counts_of_zero_and_above_reach_the_vendor(tmp_path, toy, cell, name, value):
    root, package, library = toy
    output = tmp_path / "cell.gds"

    _generate(root, library, cell, output, {name: value})

    assert [received[name] for received in _received(package)] == [value]
    assert output.is_file()


def test_another_integer_parameter_may_be_negative(tmp_path, toy):
    root, package, library = toy

    _generate(root, library, _OTHER, tmp_path / "cell.gds", {"offset": -1})

    assert _received(package) == [{"offset": -1}]


def test_another_library_is_not_checked(tmp_path):
    """The same names in a library klt has no entry for reach its vendor."""
    root, package, library = _toy_pdk(tmp_path)

    with pytest.raises(PdkPCellError, match="failed while producing"):
        _generate(root, library, "nfet", tmp_path / "cell.gds", {"nf": -1})

    assert _received(package) == [{"nf": -1}]


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_refusal_is_an_application_error(tmp_path, toy, capsys, fmt):
    root, _package, library = toy
    output = tmp_path / "cell.gds"

    exit_code = main(
        ["gen", "--pdk", _VARIANT, "--pdk-root", str(root)]
        + ["--pdk-pcell", f"{library}/nfet", "--params", '{"nf":-1}']
        + ["-o", str(output), "--format", fmt]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    if fmt == "json":
        envelope = json.loads(captured.err)
        assert envelope["schema_version"] == 1
        assert envelope["error"]["command"] == "gen"
        assert "params.nf=-1 " in envelope["error"]["message"]
    else:
        assert captured.err.startswith("klt gen: PDK PCell ")
        assert "params.nf=-1 " in captured.err
    assert not output.exists()


def _real_root():
    """The installed gf180mcuD that ships the vendor library, if any."""
    try:
        if "klayout_api_cells" in pdk_pcell_libraries(variant=_VARIANT):
            return find_pdk(variant=_VARIANT)["root"]
    except PdkNotFoundError:
        pass
    return None


_REAL_ROOT = _real_root()
needs_pdk = pytest.mark.skipif(
    _REAL_ROOT is None, reason=f"no {_VARIANT} PCell library on this host"
)

#: ``klt`` under a 4 GB address-space cap: the hang allocates about 250 MB/s.
_CAPPED_KLT = """\
import sys
if sys.platform == "linux":
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))
from klayout_tools.cli import main
sys.exit(main(sys.argv[1:]))
"""


def _klt_gen(cell, output, params):
    argv = [sys.executable, "-c", _CAPPED_KLT, "gen", "--format", "json"]
    argv += ["--pdk", _VARIANT, "--pdk-root", _REAL_ROOT, "-o", str(output)]
    argv += ["--pdk-pcell", f"{_VENDOR_LIBRARY}/{cell}"]
    argv += ["--params", json.dumps(params)]
    return subprocess.run(argv, capture_output=True, text=True, timeout=60)


@needs_pdk
@pytest.mark.parametrize("cell, name", _COUNTS)
def test_real_install_refuses_a_negative_count(tmp_path, cell, name):
    output = tmp_path / "cell.gds"

    proc = _klt_gen(cell, output, {name: -1})

    assert proc.returncode == 1, proc.stderr
    assert proc.stdout == ""
    message = json.loads(proc.stderr)["error"]["message"]
    assert message.startswith(
        f"PDK PCell '{_VENDOR_LIBRARY}/{cell}': params.{name}=-1 "
    )
    assert not output.exists()


@needs_pdk
@pytest.mark.parametrize(
    "cell, params",
    [
        ("nfet", {"nf": 0}),
        ("nfet", {"nf": 3}),
        ("nplus_u_resistor", {"array_x": 0, "array_y": 0}),
        ("nplus_u_resistor", {"array_x": 3, "array_y": 2}),
        ("metal_resistor", {"array_x": 0, "array_y": 0}),
    ],
)
def test_real_install_draws_counts_of_zero_and_above(tmp_path, cell, params):
    output = tmp_path / "cell.gds"

    proc = _klt_gen(cell, output, params)

    assert proc.returncode == 0, proc.stderr
    assert output.stat().st_size > 0
