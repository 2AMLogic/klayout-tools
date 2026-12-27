"""`klt gen --pdk-pcell` refuses a non-positive gate length on a gf180mcu
guard-ring FET (issue #10768).

open_pdks gf180mcu's ``nfet`` and ``pfet`` raise ``l`` to the cell's minimum
only when ``volt`` names a choice. With ``volt`` unset and ``bulk`` set to
``"Guard Ring"`` a non-positive ``l`` reaches the draw as given, and once it
is negative enough for the other parameters the guard ring's horizontal
contact count comes out negative -- which KLayout reads as a very large one,
so the draw never returned and kept allocating memory. klt refuses every
``l`` <= 0 in that configuration before the vendor draw starts.

The first part needs no PDK: a toy package under ``tmp_path`` registers the
two cells with the vendor's own declaration, plus one with the same
parameters but no guard ring and one that declares no ``l``, under a unique
library name that is entered into klt's table under the vendor library's own
cells. The toy repeats the vendor's contact-count arithmetic and raises
where the real vendor hangs, so a regressed check fails instead of stalling
the run.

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
_FETS = ("nfet", "pfet")
_OTHER = "other_cell"
_NO_L = "no_l_cell"

_PACKAGE = '''\
import pya

RECEIVED = []


def guard_ring_count(l, ld, nf, w):
    """The vendor's horizontal guard-ring contact count (draw_fet.py), in um,
    for a cell with ``volt`` unset: negative is where KLayout never returns."""
    ld_violat = 0.02 if w < 0.36 and nf == 1 else 0.0
    span = (
        2 * (ld + ld_violat)
        + l
        + 2 * 0.32
        + (nf - 1) * ((ld + ld_violat) + l + 0.15 - 0.07)
    )
    return int((span - 3 * 0.28) / (0.28 + 0.22)) + 1


class {klass}(pya.PCellDeclarationHelper):
    """The vendor's FET declaration, for a cell with or without a guard ring.

    Every cell of this class declares the same parameters: the helper maps a
    parameter name to its position on the class, so a class whose instances
    disagree on their parameters reads one cell's value for another's name.
    """

    def __init__(self, cell, guard_ring):
        super().__init__()
        self.cell_name = cell
        self.guard_ring = guard_ring
        volt = self.param("volt", self.TypeList, "Operating Voltage")
        volt.add_choice("3.3V", "3.3V")
        volt.add_choice("5V", "5V")
        bulk = self.param("bulk", self.TypeList, "Bulk Type")
        bulk.add_choice("None", "None")
        bulk.add_choice("Bulk Tie", "Bulk Tie")
        bulk.add_choice("Guard Ring", "Guard Ring")
        self.param("w", self.TypeDouble, "Width", default=0.22, unit="um")
        self.param("l", self.TypeDouble, "Length", default=0.28, unit="um")
        self.param("ld", self.TypeDouble, "Diffusion Length", default=0.44, unit="um")
        self.param("nf", self.TypeInt, "Number of Fingers", default=1)

    def display_text_impl(self):
        return self.cell_name

    def coerce_parameters_impl(self):
        # The vendor raises l to its minimum for a named volt only.
        if self.volt == "3.3V":
            self.l = max(self.l, 0.28)

    def produce_impl(self):
        RECEIVED.append(
            {{
                "cell": self.cell_name,
                "l": self.l,
                "bulk": self.bulk,
                "volt": self.volt,
                "nf": self.nf,
            }}
        )
        hangs = (
            self.guard_ring
            and self.bulk == "Guard Ring"
            and self.volt not in ("3.3V", "5V")
            and guard_ring_count(self.l, self.ld, self.nf, self.w) < 0
        )
        if hangs:
            raise ValueError("the real vendor never returns from this draw")
        self.cell.shapes(self.layout.layer(pya.LayerInfo(22, 0))).insert(
            pya.DBox(0, 0, 1, 1)
        )


class {nolklass}(pya.PCellDeclarationHelper):
    """A cell that declares no ``l`` at all."""

    def __init__(self):
        super().__init__()
        bulk = self.param("bulk", self.TypeList, "Bulk Type")
        bulk.add_choice("Guard Ring", "Guard Ring")

    def display_text_impl(self):
        return "{no_l}"

    def produce_impl(self):
        RECEIVED.append({{"cell": "{no_l}", "l": None, "bulk": self.bulk}})
        self.cell.shapes(self.layout.layer(pya.LayerInfo(22, 0))).insert(
            pya.DBox(0, 0, 1, 1)
        )


class {libklass}(pya.Library):
    def __init__(self):
        super().__init__()
        self.description = "toy gf180mcu library"
        for cell in {fets!r}:
            self.layout().register_pcell(cell, {klass}(cell, True))
        self.layout().register_pcell("{other}", {klass}("{other}", False))
        self.layout().register_pcell("{no_l}", {nolklass}())
        self.register("{library}")


{libklass}()
'''


def _toy_pdk(tmp_path):
    """A fabricated install shipping the toy library.

    Returns ``(root, package, library)``.
    """
    root = tmp_path / "pdk_install"
    package = _unique("fetlib")
    library = _unique("toy_gf180mcu_klayoutapi")
    _write_package(
        _make_install(root, _VARIANT),
        package,
        _PACKAGE.format(
            klass=_unique("ToyFet"),
            nolklass=_unique("ToyNoLength"),
            libklass=_unique("ToyFetLibrary"),
            library=library,
            fets=_FETS,
            other=_OTHER,
            no_l=_NO_L,
        ),
    )
    return root, package, library


@pytest.fixture
def toy(tmp_path, monkeypatch):
    """The toy install with its library under the vendor library's rule."""
    root, package, library = _toy_pdk(tmp_path)
    monkeypatch.setitem(
        pdk_pcell_checks._GUARD_RING_LENGTH_CELLS,
        library,
        pdk_pcell_checks._GUARD_RING_LENGTH_CELLS[_VENDOR_LIBRARY],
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


#: Every refused request: a guard ring, ``volt`` unset and ``l`` <= 0, at
#: the default ``nf`` and at ``nf`` = 5.
_REFUSED = [
    {"bulk": "Guard Ring", "l": -2},
    {"bulk": "Guard Ring", "l": 0},
    {"bulk": "Guard Ring", "l": -1},
    {"bulk": "Guard Ring", "l": -2, "nf": 5},
    {"bulk": "Guard Ring", "l": 0, "nf": 5},
    {"bulk": "Guard Ring", "l": -1, "nf": 5},
    {"bulk": "Guard Ring", "l": -0.5},
]

#: Every accepted request, each with the ``l`` the vendor is drawn at.
_DRAWN = [
    ({"bulk": "Guard Ring", "l": 1}, 1.0),
    ({"bulk": "Guard Ring", "l": 0.28}, 0.28),
    ({"bulk": "Guard Ring"}, 0.28),
    ({"bulk": "Guard Ring", "l": -2, "volt": "3.3V"}, 0.28),
    ({"bulk": "Bulk Tie", "l": -2}, -2.0),
    ({"bulk": "None", "l": -2}, -2.0),
    ({"l": -2}, -2.0),
]


@pytest.mark.parametrize("cell", _FETS)
@pytest.mark.parametrize("params", _REFUSED)
def test_a_nonpositive_length_with_a_guard_ring_is_refused_before_the_draw(
    tmp_path, toy, cell, params
):
    root, package, library = toy
    output = tmp_path / "cell.gds"

    with pytest.raises(PdkPCellError) as excinfo:
        _generate(root, library, cell, output, params)

    message = str(excinfo.value)
    assert message.startswith(
        f"PDK PCell '{library}/{cell}': params.l={params['l']:g} um must be positive "
    )
    assert _received(package) == []
    assert not output.exists()


def test_the_error_says_why_and_how_to_avoid_it(tmp_path, toy):
    root, _package, library = toy

    with pytest.raises(PdkPCellError) as excinfo:
        _generate(
            root,
            library,
            "nfet",
            tmp_path / "cell.gds",
            {"bulk": "Guard Ring", "l": -2},
        )

    assert str(excinfo.value) == (
        f"PDK PCell '{library}/nfet': params.l=-2 um must be positive with bulk "
        "'Guard Ring' and volt unset -- the vendor raises l to its minimum only "
        "when volt is set, and without that a non-positive l can turn its "
        "guard-ring contact count negative, which KLayout reads as a very large "
        "one, so the draw never returns (issue #10768). Pass a positive l, or "
        "set volt"
    )


@pytest.mark.parametrize("cell", _FETS)
@pytest.mark.parametrize("params, drawn_l", _DRAWN)
def test_anything_else_reaches_the_vendor(tmp_path, toy, cell, params, drawn_l):
    root, package, library = toy
    output = tmp_path / "cell.gds"

    _generate(root, library, cell, output, params)

    assert [received["l"] for received in _received(package)] == [drawn_l]
    assert output.is_file()


def test_another_cell_in_the_library_is_not_checked(tmp_path, toy):
    """The same parameters in a cell klt has no entry for reach its vendor."""
    root, package, library = toy

    _generate(
        root, library, _OTHER, tmp_path / "cell.gds", {"bulk": "Guard Ring", "l": -2}
    )

    assert _received(package) == [
        {"cell": _OTHER, "l": -2.0, "bulk": "Guard Ring", "volt": None, "nf": 1}
    ]


def test_another_library_is_not_checked(tmp_path):
    """The same names in a library klt has no entry for reach its vendor."""
    root, package, library = _toy_pdk(tmp_path)

    with pytest.raises(PdkPCellError, match="failed while producing"):
        _generate(
            root,
            library,
            "nfet",
            tmp_path / "cell.gds",
            {"bulk": "Guard Ring", "l": -2},
        )

    assert _received(package) == [
        {"cell": "nfet", "l": -2.0, "bulk": "Guard Ring", "volt": None, "nf": 1}
    ]


def test_a_cell_that_declares_no_l_is_not_checked(tmp_path, monkeypatch):
    """A table entry whose declaration has no ``l`` has no length to refuse."""
    root, package, library = _toy_pdk(tmp_path)
    monkeypatch.setitem(
        pdk_pcell_checks._GUARD_RING_LENGTH_CELLS, library, (*_FETS, _NO_L)
    )
    output = tmp_path / "cell.gds"

    _generate(root, library, _NO_L, output, {"bulk": "Guard Ring"})

    assert _received(package) == [{"cell": _NO_L, "l": None, "bulk": "Guard Ring"}]
    assert output.is_file()


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_refusal_is_an_application_error(tmp_path, toy, capsys, fmt):
    root, _package, library = toy
    output = tmp_path / "cell.gds"

    exit_code = main(
        ["gen", "--pdk", _VARIANT, "--pdk-root", str(root)]
        + ["--pdk-pcell", f"{library}/pfet", "--params", '{"bulk":"Guard Ring","l":0}']
        + ["-o", str(output), "--format", fmt]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    if fmt == "json":
        envelope = json.loads(captured.err)
        assert envelope["schema_version"] == 1
        assert envelope["error"]["command"] == "gen"
        assert "params.l=0 um must be positive " in envelope["error"]["message"]
    else:
        assert captured.err.startswith("klt gen: PDK PCell ")
        assert "params.l=0 um must be positive " in captured.err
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

#: ``klt`` under a 4 GB address-space cap: the hang allocates memory without
#: end.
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
    return subprocess.run(argv, capture_output=True, text=True, timeout=30)


@needs_pdk
@pytest.mark.parametrize("cell", _FETS)
@pytest.mark.parametrize("params", _REFUSED)
def test_real_install_refuses_a_nonpositive_length(tmp_path, cell, params):
    output = tmp_path / "cell.gds"

    proc = _klt_gen(cell, output, params)

    assert proc.returncode == 1, proc.stderr
    assert proc.stdout == ""
    message = json.loads(proc.stderr)["error"]["message"]
    assert message.startswith(
        f"PDK PCell '{_VENDOR_LIBRARY}/{cell}': params.l={params['l']:g} um must be "
        "positive "
    )
    assert not output.exists()


@needs_pdk
@pytest.mark.parametrize("cell", _FETS)
@pytest.mark.parametrize(
    "params",
    [
        {"bulk": "Guard Ring", "l": 1},
        {"bulk": "Guard Ring", "l": 0.28},
        {"bulk": "Guard Ring"},
        {"bulk": "Guard Ring", "l": -2, "volt": "3.3V"},
        {"bulk": "Bulk Tie", "l": -2},
        {"bulk": "None", "l": -2},
    ],
)
def test_real_install_draws_what_is_not_refused(tmp_path, cell, params):
    output = tmp_path / "cell.gds"

    proc = _klt_gen(cell, output, params)

    assert proc.returncode == 0, proc.stderr
    assert output.stat().st_size > 0
