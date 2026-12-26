"""`klt gen --pdk-pcell` refuses the gf180mcu diode sizes that never return
(issue #10532).

open_pdks gf180mcu's ``diode_dw2ps`` and ``diode_pw2dw`` derive their
contact-array counts from ``l`` and ``w`` minus fixed enclosures and truncate
toward zero, so below a measured size a count comes out negative. KLayout
reads a negative ``CellInstArray`` count as a very large one and the draw
never returns: at the defaults ``--list-pdk-pcells`` lists (``l`` 0.36 um,
``w`` 0.22 um) the process stays at full CPU, writes no file and prints
nothing. klt refuses those sizes before the vendor draw starts.

Every PDK in the first part is fabricated under ``tmp_path``: a toy package
mirroring the vendor's declaration (a ``volt`` choice parameter with no
default, ``l`` and ``w`` at the vendor's defaults) and its contact-count
arithmetic, registered under a unique library name that is entered into
klt's table under the real cells' limits. Where the real vendor hangs, the
toy raises, so a regressed check fails instead of stalling the run. The
tests against a real install run every size in a fresh process under a
timeout and skip where none is installed (CI downloads no PDK).

``_REFUSED`` is every size at and below a limit of the issue's table, each
with the limit the error must name, and ``_DRAWN`` the sizes just above each
limit, the 2.2 x 2.2 um and 5 x 5 um the issue names, and ``diode_pw2dw``
with only ``w`` given. Both run against the fabricated install and, where
one exists, the real one.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import pdk_pcell_checks
from klayout_tools.cli import main
from klayout_tools.pdk import PdkNotFoundError, find_pdk
from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell
from test_gen_pdk_pcell import _make_install, _toy_pdk, _unique, _write_package

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_VARIANT = "gf180mcuD"
_VENDOR_LIBRARY = "gf180mcu_klayoutapi"
_DW, _PW = "diode_dw2ps", "diode_pw2dw"
_CELLS = (_DW, _PW)
_SIBLING = "diode_nw2ps"
_LOW, _HIGH = {"volt": "3.3V"}, {"volt": "5/6V"}

_DIODE_PACKAGE = '''\
import pya

RECEIVED = []


def number_spc_contacts(box_width, min_enc, cont_spacing, cont_width):
    """The vendor's own helper (draw_diode.py), same arithmetic."""
    spc_cont = box_width - 2 * min_enc
    num_cont = int((spc_cont + cont_spacing) / (cont_width + cont_spacing))
    free_spc = box_width - (num_cont * cont_width + (num_cont - 1) * cont_spacing)
    return num_cont, free_spc


def contact_counts(cell, l, w, volt):
    """The count of each contact array that shrinks with l or w, in um. The
    vendor's other arrays are of fixed width or grow with l and w."""
    contact = lambda box: number_spc_contacts(box, 0.07, 0.25, 0.22)[0]
    if cell == "diode_dw2ps":
        enc = 0.66 if volt == "5/6V" else 0.62
    else:
        enc = 0.16 if volt == "5/6V" else 0.12
    return [contact(l - 2 * enc), contact(w - 2 * enc - 2 * 0.36 - 2 * 0.11)]


def hangs(cell, l, w, volt):
    """Whether the vendor's arithmetic yields a negative contact count."""
    return cell != "diode_nw2ps" and min(contact_counts(cell, l, w, volt)) < 0


class {klass}(pya.PCellDeclarationHelper):
    """The vendor's diode declaration."""

    def __init__(self, cell):
        super().__init__()
        self.cell_name = cell
        volt = self.param("volt", self.TypeList, "Voltage area")
        volt.add_choice("3.3V", "3.3V")
        volt.add_choice("5/6V", "5/6V")
        self.param("l", self.TypeDouble, "Length", default=0.36, unit="um")
        self.param("w", self.TypeDouble, "Width", default=0.22, unit="um")

    def display_text_impl(self):
        return self.cell_name

    def coerce_parameters_impl(self):
        self.l = max(self.l, 0.36)
        self.w = max(self.w, 0.22)

    def produce_impl(self):
        RECEIVED.append(
            {{"cell": self.cell_name, "l": self.l, "w": self.w, "volt": self.volt}}
        )
        if hangs(self.cell_name, self.l, self.w, self.volt):
            raise ValueError(
                "negative contact count: the real vendor hands it to "
                "pya.CellInstArray and never returns"
            )
        self.cell.shapes(self.layout.layer(pya.LayerInfo(22, 0))).insert(
            pya.DBox(0, 0, self.w, self.l)
        )


class {libklass}(pya.Library):
    def __init__(self):
        super().__init__()
        self.description = "toy gf180mcu diode library"
        for cell in ("diode_dw2ps", "diode_pw2dw", "diode_nw2ps"):
            self.layout().register_pcell(cell, {klass}(cell))
        self.register("{library}")


{libklass}()
'''

_REFUSED = [
    (_DW, {}, "l > 0.66 um and w > 1.6 um with volt unset"),
    (_DW, _LOW, "l > 0.66 um and w > 1.6 um with volt '3.3V'"),
    (_DW, {"l": 0.66, "w": 5}, "l > 0.66 um with volt unset"),
    (_DW, {"l": 5, "w": 1.60}, "w > 1.6 um with volt unset"),
    (_DW, {"l": 5}, "w > 1.6 um with volt unset"),
    (_DW, {"l": 1.5, "w": 1.5}, "w > 1.6 um with volt unset"),
    (_DW, {"l": 0.66, "w": 5, **_LOW}, "l > 0.66 um with volt '3.3V'"),
    (_DW, {"l": 5, "w": 1.6, **_LOW}, "w > 1.6 um with volt '3.3V'"),
    (_DW, {"l": 0.74, "w": 5, **_HIGH}, "l > 0.74 um with volt '5/6V'"),
    (_DW, {"l": 5, "w": 1.68, **_HIGH}, "w > 1.68 um with volt '5/6V'"),
    (_DW, _HIGH, "l > 0.74 um and w > 1.68 um with volt '5/6V'"),
    (_DW, {"w": 5, **_HIGH}, "l > 0.74 um with volt '5/6V'"),
    (_PW, {}, "w > 0.6 um with volt unset"),
    (_PW, {"l": 5}, "w > 0.6 um with volt unset"),
    (_PW, {"l": 5, "w": 0.60}, "w > 0.6 um with volt unset"),
    (_PW, _HIGH, "w > 0.68 um with volt '5/6V'"),
    (_PW, {"l": 5, "w": 0.68, **_HIGH}, "w > 0.68 um with volt '5/6V'"),
]

_DRAWN = [
    (_DW, {"l": 0.665, "w": 5}),
    (_DW, {"l": 5, "w": 1.605}),
    (_DW, {"l": 5, "w": 1.605, **_LOW}),
    (_DW, {"l": 0.745, "w": 5, **_HIGH}),
    (_DW, {"l": 5, "w": 1.685, **_HIGH}),
    (_DW, {"l": 2.2, "w": 2.2}),
    (_DW, {"l": 5, "w": 5}),
    (_PW, {"l": 5, "w": 0.605}),
    (_PW, {"w": 5}),
    (_PW, {"w": 5, **_LOW}),
    (_PW, {"l": 5, "w": 0.685, **_HIGH}),
    (_PW, {"w": 5, **_HIGH}),
    (_PW, {"l": 5, "w": 5}),
]


def _case_ids(cases):
    """``dw2ps {'l': 5}``-style ids for ``(cell, params, ...)`` cases."""
    return [f"{cell[6:]} {params}" for cell, params, *_ in cases]


def _diode_pdk(tmp_path, monkeypatch):
    """A fabricated install shipping the toy diode library under a unique
    name, entered into klt's table under the real cells' limits.

    Returns ``(root, package, library)``.
    """
    root = tmp_path / "pdk_install"
    variant_dir = _make_install(root, _VARIANT)
    package = _unique("diodelib")
    library = _unique("toy_gf180mcu_klayoutapi")
    _write_package(
        variant_dir,
        package,
        _DIODE_PACKAGE.format(
            klass=_unique("ToyDiode"),
            libklass=_unique("ToyDiodeLibrary"),
            library=library,
        ),
    )
    for cell in _CELLS:
        monkeypatch.setitem(
            pdk_pcell_checks._SIZE_FLOORS,
            (library, cell),
            pdk_pcell_checks._SIZE_FLOORS[(_VENDOR_LIBRARY, cell)],
        )
    return root, package, library


def _generate(root, library, cell, output, params=None):
    request = {
        "pdk_pcell": f"{library}/{cell}",
        "pdk": {"variant": _VARIANT, "root": str(root)},
        "options": {"output": str(output)},
    }
    if params is not None:
        request["params"] = params
    return generate_pdk_pcell(request)


def _received(package):
    return sys.modules[package].RECEIVED


def _vendor(params):
    """What the vendor's ``produce_impl`` receives for ``params``."""
    return {"cell": None, "l": 0.36, "w": 0.22, "volt": None, **params}


def _assert_refused(excinfo, library, cell, size, limit):
    message = str(excinfo.value)
    assert message.startswith(f"PDK PCell '{library}/{cell}':")
    assert f"{size}." in message
    assert f"It needs {limit}." in message
    assert "issue #10532" in message
    assert "not necessarily a usable or DRC-clean diode" in message


def test_the_table_carries_the_measured_limits():
    assert pdk_pcell_checks._SIZE_FLOORS == {
        (_VENDOR_LIBRARY, _DW): {
            None: {"l": 0.66, "w": 1.60},
            "5/6V": {"l": 0.74, "w": 1.68},
        },
        (_VENDOR_LIBRARY, _PW): {None: {"w": 0.60}, "5/6V": {"w": 0.68}},
    }


@pytest.mark.parametrize("cell", _CELLS)
def test_a_request_without_params_is_refused_before_the_vendor_draws(
    tmp_path, monkeypatch, cell
):
    """The issue's own report: the listed defaults hung with no file and no
    output. The vendor is no longer asked to draw."""
    root, package, library = _diode_pdk(tmp_path, monkeypatch)
    output = tmp_path / "diode.gds"

    with pytest.raises(PdkPCellError, match="size: l=0.36 um"):
        _generate(root, library, cell, output)

    assert _received(package) == []
    assert not output.exists()


@pytest.mark.parametrize("cell, params, limit", _REFUSED, ids=_case_ids(_REFUSED))
def test_every_size_in_the_table_is_refused(tmp_path, monkeypatch, cell, params, limit):
    root, package, library = _diode_pdk(tmp_path, monkeypatch)
    output = tmp_path / "diode.gds"

    with pytest.raises(PdkPCellError) as excinfo:
        _generate(root, library, cell, output, params)

    used = _vendor(params)
    size = ", ".join(
        f"{name}={used[name]:g} um" + ("" if name in params else " (vendor default)")
        for name in ("l", "w")
    )
    _assert_refused(excinfo, library, cell, size, limit)
    assert _received(package) == []
    assert not output.exists()


@pytest.mark.parametrize("cell, params", _DRAWN, ids=_case_ids(_DRAWN))
def test_sizes_above_the_limits_still_draw(tmp_path, monkeypatch, cell, params):
    root, package, library = _diode_pdk(tmp_path, monkeypatch)
    output = tmp_path / "diode.gds"

    report = _generate(root, library, cell, output, params)

    assert output.is_file(), "a size above the limits must draw"
    assert _received(package) == [{**_vendor(params), "cell": cell}]
    assert report["pdk_pcell"]["cell"] == cell
    assert report["warnings"] == []


def test_an_omitted_parameter_counts_at_the_vendor_default(tmp_path, monkeypatch):
    """``{"w":5}`` is refused for ``diode_dw2ps``, whose default ``l`` is
    below its limit, and still draws ``diode_pw2dw``, which has no limit on
    ``l``."""
    root, package, library = _diode_pdk(tmp_path, monkeypatch)

    with pytest.raises(PdkPCellError) as excinfo:
        _generate(root, library, _DW, tmp_path / "dw.gds", {"w": 5})
    _assert_refused(
        excinfo,
        library,
        _DW,
        "l=0.36 um (vendor default), w=5 um",
        "l > 0.66 um with volt unset",
    )
    assert _received(package) == []
    assert not (tmp_path / "dw.gds").exists()

    _generate(root, library, _PW, tmp_path / "pw.gds", {"w": 5})

    assert _received(package) == [{"cell": _PW, "l": 0.36, "w": 5, "volt": None}]
    assert (tmp_path / "pw.gds").is_file()


@pytest.mark.parametrize("cell", _CELLS)
@pytest.mark.parametrize("volt", [None, "5/6V"])
def test_klt_refuses_exactly_what_the_vendor_cannot_draw(
    tmp_path, monkeypatch, cell, volt
):
    """A scan off the exact limits: klt's verdict equals the vendor's own."""
    root, package, library = _diode_pdk(tmp_path, monkeypatch)
    _generate(root, library, _SIBLING, tmp_path / "warm.gds")
    toy = sys.modules[package]
    toy.RECEIVED.clear()
    output = tmp_path / "diode.gds"
    volt_params = {} if volt is None else {"volt": volt}
    sizes = [
        (length, width)
        for length in (0.36, 0.5, 0.7, 1.0, 2.2, 5.0)
        for width in (0.22, 0.4, 0.65, 1.0, 1.65, 2.2, 5.0)
    ]

    refused = set()
    for size in sizes:
        output.unlink(missing_ok=True)
        params = {**volt_params, "l": size[0], "w": size[1]}
        try:
            _generate(root, library, cell, output, params)
        except PdkPCellError as exc:
            assert "does not return" in str(exc)
            refused.add(size)
        assert output.is_file() == (size not in refused), (cell, volt, params)

    hanging = {size for size in sizes if toy.hangs(cell, *size, volt)}
    assert 0 < len(hanging) < len(sizes)
    assert refused == hanging
    assert len(toy.RECEIVED) == len(sizes) - len(hanging)


def test_the_other_cells_of_the_library_are_not_affected(tmp_path, monkeypatch):
    root, package, library = _diode_pdk(tmp_path, monkeypatch)

    _generate(root, library, _SIBLING, tmp_path / "sibling.gds")

    assert _received(package) == [{**_vendor({}), "cell": _SIBLING}]
    assert (tmp_path / "sibling.gds").is_file()


def test_a_library_outside_the_table_is_not_affected(tmp_path):
    root, _package, library, cell = _toy_pdk(tmp_path)

    generate_pdk_pcell(
        {
            "pdk_pcell": f"{library}/{cell}",
            "pdk": {"variant": "sky130A", "root": str(root)},
            "params": {"w_um": 0.22, "h_um": 0.22},
            "options": {"output": str(tmp_path / "toy.gds")},
        }
    )

    assert (tmp_path / "toy.gds").is_file()


def _declared(**defaults):
    """A vendor declaration whose parameters default to ``defaults``."""
    return SimpleNamespace(
        get_parameters=lambda: [
            SimpleNamespace(name=name, default=value)
            for name, value in defaults.items()
        ]
    )


def test_a_size_klt_cannot_read_is_left_to_the_vendor():
    """``l`` with neither a declared default nor a request value cannot be
    compared with a limit, so nothing is refused and the vendor reports the
    request itself."""
    declaration = _declared(volt=None, l=None, w=0.22)

    pdk_pcell_checks.check_pcell_size(_VENDOR_LIBRARY, _DW, declaration, {})

    with pytest.raises(PdkPCellError, match="l > 0.66 um"):
        pdk_pcell_checks.check_pcell_size(
            _VENDOR_LIBRARY, _DW, declaration, {"l": 0.36}
        )


@pytest.mark.parametrize("cell", _CELLS)
@pytest.mark.parametrize("volt", [{}, _LOW, _HIGH], ids=["unset", "3.3V", "5/6V"])
def test_the_size_the_error_suggests_can_be_passed_as_params(cell, volt):
    """The quoted value after ``--params`` is JSON as it stands, with nothing
    stray inside or after the quotes, and is a size klt accepts."""
    declaration = _declared(volt=None, l=0.36, w=0.22)
    with pytest.raises(PdkPCellError) as excinfo:
        pdk_pcell_checks.check_pcell_size(_VENDOR_LIBRARY, cell, declaration, volt)

    quoted = re.search(r"e\.g\. --params '([^']*)'\. ", str(excinfo.value))

    assert quoted, str(excinfo.value)
    suggested = {**volt, **json.loads(quoted.group(1))}
    pdk_pcell_checks.check_pcell_size(_VENDOR_LIBRARY, cell, declaration, suggested)


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_refusal_is_an_application_error_that_writes_no_file(
    tmp_path, monkeypatch, capsys, fmt
):
    root, _package, library = _diode_pdk(tmp_path, monkeypatch)
    output = tmp_path / "diode.gds"

    exit_code = main(
        ["gen", "--pdk-pcell", f"{library}/{_DW}", "--pdk", _VARIANT]
        + ["--pdk-root", str(root), "-o", str(output), "--format", fmt]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "l > 0.66 um and w > 1.6 um" in captured.err
    if fmt == "json":
        error = json.loads(captured.err)
        assert error["schema_version"] == 1
        assert error["error"]["command"] == "gen"
    else:
        assert captured.err.startswith(f"klt gen: PDK PCell '{library}/{_DW}':")
    assert not output.exists()


def _real_root():
    try:
        return find_pdk(variant=_VARIANT)["root"]
    except PdkNotFoundError:
        return None


_REAL_ROOT = _real_root()
needs_pdk = pytest.mark.skipif(
    _REAL_ROOT is None, reason=f"no {_VARIANT} install on this host"
)
_TIMEOUT_S = 60


def _klt_gen(cell, output, params):
    """``klt gen --pdk-pcell <cell>`` in a fresh process, under a timeout:
    if the refusal regresses, the run fails instead of hanging the suite."""
    argv = [
        sys.executable,
        "-m",
        "klayout_tools.cli",
        "gen",
        "--pdk",
        _VARIANT,
        "--pdk-root",
        _REAL_ROOT,
        "--pdk-pcell",
        f"{_VENDOR_LIBRARY}/{cell}",
        "--params",
        json.dumps(params),
        "-o",
        str(output),
        "--format",
        "json",
    ]
    return subprocess.run(argv, capture_output=True, text=True, timeout=_TIMEOUT_S)


@needs_pdk
@pytest.mark.parametrize(
    "cell, params", [case[:2] for case in _REFUSED], ids=_case_ids(_REFUSED)
)
def test_real_install_refuses_each_size_that_hangs(tmp_path, cell, params):
    output = tmp_path / "diode.gds"

    proc = _klt_gen(cell, output, params)

    assert proc.returncode == 1, proc.stderr
    assert proc.stdout == ""
    error = json.loads(proc.stderr)["error"]
    assert error["command"] == "gen"
    assert f"'{_VENDOR_LIBRARY}/{cell}'" in error["message"]
    assert "l=" in error["message"] and "w=" in error["message"]
    assert not output.exists()


@needs_pdk
@pytest.mark.parametrize("cell, params", _DRAWN, ids=_case_ids(_DRAWN))
def test_real_install_draws_each_size_above_the_limits(tmp_path, cell, params):
    output = tmp_path / "diode.gds"

    proc = _klt_gen(cell, output, params)

    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["pdk_pcell"]["cell"] == cell
    assert output.stat().st_size > 0
