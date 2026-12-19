"""A vendor PCell ``TypeList`` parameter that declares choices (issue #9390).

gf180mcu's KLayout-API library declares its choice parameters -- ``nfet`` /
``pfet`` ``volt`` and ``bulk``, ``cap_nmos_*`` ``volt``, the resistor
``res_type`` -- as ``TypeList`` plus ``add_choice(...)``, and compares them
against a string inside ``produce_impl`` (``if self.volt == "6V"``). KLayout
hands such a parameter whatever value it was given, unchecked, so only the
choice value *itself* selects a choice: the JSON array every ``TypeList``
parameter used to accept here reached the vendor as a list, matched none of
its comparisons, and silently drew the default-choice device.

Split out of ``tests/test_gen_pdk_pcell.py`` for that file's file-size
ratchet (issue #2766); the install/registration helpers are imported from
it, so the public ``generate_pdk_pcell`` / ``list_pdk_pcells`` paths are
exercised against a fabricated library mirroring the vendor declaration:
``TypeList`` parameters with no explicit default whose choices are added
afterwards, a plain ``TypeList`` beside them, and a module-level
``RECEIVED`` list recording, one dict per call, exactly what KLayout handed
the vendor declaration's ``produce_impl``.
"""

import json
import sys

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.pdk_pcell import (
    PdkPCellError,
    generate_pdk_pcell,
    list_pdk_pcells,
)
from test_gen_pdk_pcell import _make_install, _toy_pdk, _unique, _write_package

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_VARIANT = "gf180mcuD"

_CHOICE_PACKAGE = '''\
import pya

RECEIVED = []


class {klass}(pya.PCellDeclarationHelper):
    """Toy vendor PCell with choice parameters."""

    def __init__(self):
        super().__init__()
        self.param("w", self.TypeDouble, "Width (um)", default=1.0)
        volt = self.param("volt", self.TypeList, "Operating Voltage")
        volt.add_choice("3.3V", "3.3V")
        volt.add_choice("5V", "5V")
        volt.add_choice("6V", "6V")
        ivolt = self.param("ivolt", self.TypeList, "Integer choice")
        ivolt.add_choice("1V", 1)
        ivolt.add_choice("5V", 5)
        self.param("stack", self.TypeList, "Plain list", default=[1, 2])
        bulk = self.param("bulk", self.TypeList, "Bulk tie", hidden=True)
        bulk.add_choice("none", "none")
        bulk.add_choice("tie", "tie")

    def display_text_impl(self):
        return "{cell}"

    def produce_impl(self):
        RECEIVED.append(
            {{
                "volt": self.volt,
                "ivolt": self.ivolt,
                "stack": self.stack,
                "bulk": self.bulk,
            }}
        )
        layout = self.cell.layout()
        self.cell.shapes(layout.layer(pya.LayerInfo(1, 0))).insert(
            pya.DBox(0, 0, self.w, 1.0)
        )
        if self.volt == "6V":
            self.cell.shapes(layout.layer(pya.LayerInfo(67, 20))).insert(
                pya.DBox(0, 0, self.w, 1.0)
            )


class {libklass}(pya.Library):
    def __init__(self):
        super().__init__()
        self.description = "toy vendor PCell library"
        self.layout().register_pcell("{cell}", {klass}())
        self.register("{library}")
'''

_DEFAULTS = {"volt": None, "ivolt": None, "stack": [1, 2], "bulk": None}


def _choice_pdk(tmp_path):
    """A fabricated install shipping one toy PyCell package with choice
    parameters. Returns ``(root, package, library, cell)``."""
    root = tmp_path / "pdk_install"
    variant_dir = _make_install(root, _VARIANT)
    package = _unique("choicelib")
    library = _unique("choice_vendor_lib")
    _write_package(
        variant_dir,
        package,
        _CHOICE_PACKAGE.format(
            klass=_unique("ChoiceFet"),
            libklass=_unique("ChoiceLibrary"),
            library=library,
            cell="ChoiceFet",
        ),
    )
    return root, package, library, "ChoiceFet"


def _generate(root, library, cell, output, params=None):
    request = {
        "pdk_pcell": f"{library}/{cell}",
        "pdk": {"variant": _VARIANT, "root": str(root)},
        "options": {"output": str(output)},
    }
    if params is not None:
        request["params"] = params
    return generate_pdk_pcell(request)


def _assert_received(package, **expected):
    """The vendor declaration was handed exactly ``expected`` -- on every
    call KLayout made to ``produce_impl``."""
    received = sys.modules[package].RECEIVED
    assert received
    for entry in received:
        assert entry == {**_DEFAULTS, **expected}


def _layers(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return sorted(info.to_s() for info in layout.layer_infos())


# --------------------------------------------------------------------------- #
# --pdk-pcell: a choice is selected by its value, anything else is refused
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("choice", ["3.3V", "5V", "6V"])
def test_choice_string_reaches_the_vendor_declaration(tmp_path, choice):
    root, package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "fet.gds"

    report = _generate(root, library, cell, output, {"volt": choice})

    assert output.is_file()
    assert report["warnings"] == []
    _assert_received(package, volt=choice)


def test_choice_string_selects_the_requested_device_geometry(tmp_path):
    """The issue's own observation, on the toy vendor: the marker a 6 V
    device requires is present for the choice string and nothing else."""
    root, _package, library, cell = _choice_pdk(tmp_path)

    _generate(root, library, cell, tmp_path / "six_volt.gds", {"volt": "6V"})
    _generate(root, library, cell, tmp_path / "default.gds")
    _generate(root, library, cell, tmp_path / "three3.gds", {"volt": "3.3V"})

    assert _layers(tmp_path / "six_volt.gds") == ["1/0", "67/20"]
    assert _layers(tmp_path / "default.gds") == ["1/0"]
    assert _layers(tmp_path / "three3.gds") == ["1/0"]


@pytest.mark.parametrize(
    "value",
    [
        ["6V"],
        [1],
        [],
        ["6V", "5V"],
        "nope",
        "",
        6,
        True,
        None,
        {"value": "6V"},
    ],
    ids=repr,
)
def test_anything_but_a_choice_value_is_refused(tmp_path, value):
    root, package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "fet.gds"

    with pytest.raises(PdkPCellError) as excinfo:
        _generate(root, library, cell, output, {"volt": value})

    message = str(excinfo.value)
    assert f"PDK PCell '{library}/{cell}': params.volt" in message
    for choice in ("3.3V", "5V", "6V"):
        assert repr(choice) in message
    assert sys.modules[package].RECEIVED == []
    assert not output.exists()


def test_default_request_leaves_the_vendor_default_untouched(tmp_path):
    root, package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "fet.gds"

    _generate(root, library, cell, output)

    _assert_received(package)
    assert _layers(output) == ["1/0"]


def test_non_string_choice_matches_on_value_not_description(tmp_path):
    """KLayout's ``add_choice(description, value)``: the value is what the
    vendor compares against, so the description is not an accepted spelling.
    JSON ``true`` never selects the int choice it equals in Python."""
    root, package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "fet.gds"

    _generate(root, library, cell, output, {"ivolt": 5})

    _assert_received(package, ivolt=5)
    assert type(sys.modules[package].RECEIVED[-1]["ivolt"]) is int

    for value in ("5V", True, [5]):
        with pytest.raises(PdkPCellError, match=r"params\.ivolt.*1, 5\b"):
            _generate(root, library, cell, output, {"ivolt": value})


def test_hidden_choice_parameter_selects_like_any_other(tmp_path):
    root, package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "fet.gds"

    _generate(root, library, cell, output, {"bulk": "tie"})

    _assert_received(package, bulk="tie")

    with pytest.raises(PdkPCellError, match=r"params\.bulk.*'none', 'tie'"):
        _generate(root, library, cell, tmp_path / "refused.gds", {"bulk": ["tie"]})
    assert not (tmp_path / "refused.gds").exists()


def test_type_list_without_choices_still_takes_an_array(tmp_path):
    root, package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "fet.gds"

    _generate(root, library, cell, output, {"stack": [3, 4, 5]})

    _assert_received(package, stack=[3, 4, 5])

    with pytest.raises(PdkPCellError, match="params.stack must be an array"):
        _generate(root, library, cell, output, {"stack": "x"})


def test_other_param_types_are_unchanged_alongside_a_choice(tmp_path):
    root, package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "fet.gds"

    report = _generate(root, library, cell, output, {"w": 2.0, "volt": "5V"})

    _assert_received(package, volt="5V")
    assert report["bbox_um"]["x1"] == pytest.approx(2.0)
    assert _layers(output) == ["1/0"]


# --------------------------------------------------------------------------- #
# --list-pdk-pcells: `choices` makes the spelling discoverable
# --------------------------------------------------------------------------- #


def _listed_params(root, variant):
    report = list_pdk_pcells(variant=variant, root=str(root))
    assert report["unavailable"] == []
    assert len(report["libraries"]) == 1
    assert len(report["libraries"][0]["cells"]) == 1
    return {p["name"]: p for p in report["libraries"][0]["cells"][0]["params"]}


def test_list_pdk_pcells_reports_choices(tmp_path):
    root, _package, _library, _cell = _choice_pdk(tmp_path)

    params = _listed_params(root, _VARIANT)

    assert params["volt"]["choices"] == ["3.3V", "5V", "6V"]
    assert params["volt"]["type"] == "list"
    assert params["volt"]["default"] is None
    assert params["volt"]["settable"] is True
    assert params["ivolt"]["choices"] == [1, 5]
    assert params["bulk"]["choices"] == ["none", "tie"]
    assert params["bulk"]["hidden"] is True
    assert params["w"]["choices"] == []
    assert params["stack"]["choices"] == []


def test_list_pdk_pcells_choices_are_empty_for_an_ordinary_library(tmp_path):
    root, _package, _library, _cell = _toy_pdk(tmp_path)

    params = _listed_params(root, "sky130A")

    assert {name: p["choices"] for name, p in params.items()} == {
        "w_um": [],
        "h_um": [],
        "n": [],
        "layer": [],
    }


def test_cli_list_pdk_pcells_json_carries_choices(tmp_path, capsys):
    root, _package, _library, _cell = _choice_pdk(tmp_path)

    exit_code = main(
        [
            "gen",
            "--list-pdk-pcells",
            "--pdk",
            _VARIANT,
            "--pdk-root",
            str(root),
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    data = json.loads(capsys.readouterr().out)
    params = {p["name"]: p for p in data["libraries"][0]["cells"][0]["params"]}
    assert params["volt"]["choices"] == ["3.3V", "5V", "6V"]
    assert params["w"]["choices"] == []


def test_cli_list_pdk_pcells_text_shows_choices(tmp_path, capsys):
    root, _package, _library, _cell = _choice_pdk(tmp_path)

    exit_code = main(
        ["gen", "--list-pdk-pcells", "--pdk", _VARIANT, "--pdk-root", str(root)]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "volt (list, default=None, choices=['3.3V', '5V', '6V'])" in out
    assert "w (double, default=1.0)" in out


# --------------------------------------------------------------------------- #
# CLI: the string spelling generates, the array spelling is an application error
# --------------------------------------------------------------------------- #


def test_cli_pdk_pcell_selects_a_choice(tmp_path, capsys):
    root, _package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "fet_6v.gds"

    exit_code = main(
        [
            "gen",
            "--pdk-pcell",
            f"{library}/{cell}",
            "--params",
            '{"volt":"6V","w":5}',
            "--pdk",
            _VARIANT,
            "--pdk-root",
            str(root),
            "--cell-name",
            "a",
            "-o",
            str(output),
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["warnings"] == []
    assert report["gds_path"] == str(output)
    assert _layers(output) == ["1/0", "67/20"]


def test_cli_pdk_pcell_array_choice_is_application_error(tmp_path, capsys):
    root, _package, library, cell = _choice_pdk(tmp_path)
    output = tmp_path / "a.gds"

    exit_code = main(
        [
            "gen",
            "--pdk-pcell",
            f"{library}/{cell}",
            "--params",
            '{"volt":["6V"],"w":5}',
            "--pdk",
            _VARIANT,
            "--pdk-root",
            str(root),
            "--cell-name",
            "a",
            "-o",
            str(output),
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)["error"]
    assert err["command"] == "gen"
    assert "params.volt" in err["message"]
    assert "'3.3V', '5V', '6V'" in err["message"]
    assert not output.exists()
