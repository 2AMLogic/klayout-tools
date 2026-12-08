"""Choice parameters whose declared values are not plain strings (issue #9390).

``tests/test_gen_pdk_pcell_choices.py`` covers the string choices gf180mcu
declares. A vendor may declare other choice values -- a ``pya.LayerInfo``, an
integer, a float, a list -- and KLayout hands ``produce_impl`` exactly the
declared object, so two things must hold for them:

* a request is matched against the choice's **listed spelling** (what
  ``--list-pdk-pcells`` shows), never by ``==`` against the raw declared
  object: ``LayerInfo.__eq__`` raises ``TypeError`` for a string, so a request
  for *any* choice declared after a ``LayerInfo`` used to be a traceback;
* the vendor receives its **declared** value, not the caller's spelling of it:
  ``5.0`` for the declared integer ``5`` must arrive as ``5``, and ``[true]``
  is not the declared list ``[1]`` -- a vendor that branches on the type
  silently draws different geometry otherwise.

The toy vendor records, per call, the type name and ``str()`` of every value
KLayout handed ``produce_impl`` in a module-level ``RECEIVED`` list.
"""

import json
import sys

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.pdk_pcell import (
    PdkPCellError,
    generate_pdk_pcell,
    list_pdk_pcells,
)
from test_gen_pdk_pcell import _make_install, _unique, _write_package

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_VARIANT = "gf180mcuD"

_VALUES_PACKAGE = '''\
import pya

RECEIVED = []


def _typed(value):
    return None if value is None else [type(value).__name__, str(value)]


class {klass}(pya.PCellDeclarationHelper):
    """Toy vendor PCell whose choice values are not all strings."""

    def __init__(self):
        super().__init__()
        mode = self.param("mode", self.TypeList, "Mode")
        mode.add_choice("Layer nine", pya.LayerInfo(9, 1))
        mode.add_choice("Auto", "auto")
        count = self.param("count", self.TypeList, "Count")
        count.add_choice("one", 1)
        count.add_choice("five", 5)
        scale = self.param("scale", self.TypeList, "Scale")
        scale.add_choice("two", 2.0)
        seq = self.param("seq", self.TypeList, "Sequence")
        seq.add_choice("one", [1])
        seq.add_choice("two-three", [2, 3])

    def display_text_impl(self):
        return "{cell}"

    def produce_impl(self):
        RECEIVED.append(
            {{
                "mode": _typed(self.mode),
                "count": _typed(self.count),
                "scale": _typed(self.scale),
                "seq": _typed(self.seq),
            }}
        )
        layout = self.cell.layout()
        self.cell.shapes(layout.layer(pya.LayerInfo(1, 0))).insert(
            pya.DBox(0, 0, 1.0, 1.0)
        )


class {libklass}(pya.Library):
    def __init__(self):
        super().__init__()
        self.description = "toy vendor PCell library"
        self.layout().register_pcell("{cell}", {klass}())
        self.register("{library}")
'''

_DEFAULTS = {"mode": None, "count": None, "scale": None, "seq": None}


def _values_pdk(tmp_path):
    """A fabricated install shipping one toy PyCell package whose choice
    parameters declare a LayerInfo, integers, a float and lists. Returns
    ``(root, package, library, cell)``."""
    root = tmp_path / "pdk_install"
    variant_dir = _make_install(root, _VARIANT)
    package = _unique("valueslib")
    library = _unique("values_vendor_lib")
    _write_package(
        variant_dir,
        package,
        _VALUES_PACKAGE.format(
            klass=_unique("ValuesFet"),
            libklass=_unique("ValuesLibrary"),
            library=library,
            cell="ValuesFet",
        ),
    )
    return root, package, library, "ValuesFet"


def _generate(root, library, cell, output, params):
    return generate_pdk_pcell(
        {
            "pdk_pcell": f"{library}/{cell}",
            "pdk": {"variant": _VARIANT, "root": str(root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )


def _cli(root, library, cell, output, params):
    return main(
        [
            "gen",
            "--pdk-pcell",
            f"{library}/{cell}",
            "--params",
            json.dumps(params),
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


def _assert_received(package, **expected):
    """The vendor was handed exactly ``expected`` (typed) on every call."""
    received = sys.modules[package].RECEIVED
    assert received
    for entry in received:
        assert entry == {**_DEFAULTS, **expected}


# --------------------------------------------------------------------------- #
# A LayerInfo choice: matched by its listed spelling, through the CLI
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("spelling", "received"),
    [("9/1", ["LayerInfo", "9/1"]), ("auto", ["str", "auto"])],
)
def test_cli_selects_a_choice_declared_beside_a_layer_info(
    tmp_path, capsys, spelling, received
):
    """Both choices, the ``LayerInfo`` and the ordinary string that follows
    it, are selectable -- the vendor gets the ``LayerInfo`` object for ``"9/1"``
    and the string for ``"auto"``."""
    root, package, library, cell = _values_pdk(tmp_path)
    output = tmp_path / "a.gds"

    exit_code = _cli(root, library, cell, output, {"mode": spelling})

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["gds_path"] == str(output)
    _assert_received(package, mode=received)


@pytest.mark.parametrize(
    "value",
    ["9/2", "nope", "", 9, ["9/1"], {"layer": 9, "datatype": 1}],
    ids=repr,
)
def test_cli_refuses_a_non_member_of_a_layer_info_choice(tmp_path, capsys, value):
    """A request that is no listed choice is an application error naming the
    choices as listed -- never a ``TypeError`` out of ``LayerInfo.__eq__``."""
    root, package, library, cell = _values_pdk(tmp_path)
    output = tmp_path / "a.gds"

    exit_code = _cli(root, library, cell, output, {"mode": value})

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)["error"]
    assert err["command"] == "gen"
    assert "params.mode" in err["message"]
    assert "'9/1', 'auto'" in err["message"]
    assert "Traceback" not in captured.err
    assert sys.modules[package].RECEIVED == []
    assert not output.exists()


def test_every_listed_choice_is_accepted_as_listed(tmp_path):
    """The listing is the contract: each ``choices`` entry of every choice
    parameter, passed back as ``--params`` says, selects that choice."""
    root, package, library, cell = _values_pdk(tmp_path)
    report = list_pdk_pcells(variant=_VARIANT, root=str(root))
    params = {p["name"]: p for p in report["libraries"][0]["cells"][0]["params"]}
    assert {name: p["choices"] for name, p in params.items()} == {
        "mode": ["9/1", "auto"],
        "count": [1, 5],
        "scale": [2.0],
        "seq": [[1], [2, 3]],
    }

    for index, (name, param) in enumerate(params.items()):
        for choice in param["choices"]:
            sys.modules[package].RECEIVED.clear()
            _generate(root, library, cell, tmp_path / f"{index}.gds", {name: choice})
            assert sys.modules[package].RECEIVED[-1][name] is not None


# --------------------------------------------------------------------------- #
# The vendor receives its declared value, not the caller's spelling of it
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "request_value", "received"),
    [
        ("count", 5, ["int", "5"]),
        ("count", 5.0, ["int", "5"]),
        ("scale", 2.0, ["float", "2.0"]),
        ("scale", 2, ["float", "2.0"]),
        ("seq", [1], ["list", "[1]"]),
        ("seq", [1.0], ["list", "[1]"]),
        ("seq", [2.0, 3], ["list", "[2, 3]"]),
    ],
    ids=repr,
)
def test_accepted_numeric_choice_arrives_in_its_declared_type(
    tmp_path, name, request_value, received
):
    root, package, library, cell = _values_pdk(tmp_path)

    _generate(root, library, cell, tmp_path / "a.gds", {name: request_value})

    _assert_received(package, **{name: received})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("count", True),
        ("count", False),
        ("seq", [True]),
        ("seq", [2, True]),
        ("seq", [[1]]),
        ("seq", [1, 1]),
        ("seq", []),
        ("scale", [2.0]),
    ],
    ids=repr,
)
def test_bool_and_shape_are_kept_apart_from_numbers_at_every_depth(
    tmp_path, name, value
):
    """``true`` is not the choice ``1`` and ``[true]`` is not ``[1]``: Python's
    ``==`` equates them, a vendor branching on the type does not."""
    root, package, library, cell = _values_pdk(tmp_path)
    output = tmp_path / "a.gds"

    with pytest.raises(PdkPCellError, match=rf"params\.{name} is a choice parameter"):
        _generate(root, library, cell, output, {name: value})

    assert sys.modules[package].RECEIVED == []
    assert not output.exists()
