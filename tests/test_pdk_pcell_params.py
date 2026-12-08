"""The parameter declarations ``klt gen --pdk-pcell`` describes and checks.

:mod:`klayout_tools.pdk_pcell_params` was split out of
:mod:`klayout_tools.pdk_pcell` for the file-size ratchet when issue #9390
added choice parameters (whose tests live in
``tests/test_gen_pdk_pcell_choices.py``). Its other request spellings -- the
``TypeLayer`` object form, a parameter with no JSON spelling, a non-JSON
default -- had no test of their own before the split. These pin them through
the public ``generate_pdk_pcell`` / ``list_pdk_pcells`` paths, so the move
is verified by behaviour rather than by inspection.
"""

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.pdk_pcell import (
    PdkPCellError,
    generate_pdk_pcell,
    list_pdk_pcells,
)
from klayout_tools.pdk_pcell_params import json_equal
from test_gen_pdk_pcell import _make_install, _unique, _write_package
from test_gen_pdk_pcell_choices import _layers

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_VARIANT = "sky130A"

_PARAMS_PACKAGE = '''\
import pya


class {klass}(pya.PCellDeclarationHelper):
    """Toy vendor PCell declaring the parameter kinds a request can name."""

    def __init__(self):
        super().__init__()
        self.param(
            "layer", self.TypeLayer, "Drawing layer", default=pya.LayerInfo(1, 0)
        )
        self.param("table", self.TypeList, "Lookup table", default={{1: "a"}})
        self.param("mark", self.TypeShape, "A marker shape")
        self.param("on_change", self.TypeCallback, "A callback")

    def display_text_impl(self):
        return "{cell}"

    def produce_impl(self):
        index = self.cell.layout().layer(self.layer)
        self.cell.shapes(index).insert(pya.DBox(0, 0, 1.0, 1.0))


class {libklass}(pya.Library):
    def __init__(self):
        super().__init__()
        self.description = "toy vendor PCell library"
        self.layout().register_pcell("{cell}", {klass}())
        self.register("{library}")
'''


def _params_pdk(tmp_path):
    """A fabricated install shipping one toy PyCell package whose single
    PCell declares a layer, a dict-valued list, a shape and a callback.
    Returns ``(root, library, cell)``."""
    root = tmp_path / "pdk_install"
    variant_dir = _make_install(root, _VARIANT)
    library = _unique("params_vendor_lib")
    _write_package(
        variant_dir,
        _unique("paramslib"),
        _PARAMS_PACKAGE.format(
            klass=_unique("ParamsBox"),
            libklass=_unique("ParamsLibrary"),
            library=library,
            cell="ParamsBox",
        ),
    )
    return root, library, "ParamsBox"


def _generate(root, library, cell, output, params):
    return generate_pdk_pcell(
        {
            "pdk_pcell": f"{library}/{cell}",
            "pdk": {"variant": _VARIANT, "root": str(root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )


def _listed_params(root):
    report = list_pdk_pcells(variant=_VARIANT, root=str(root))
    assert report["unavailable"] == []
    assert len(report["libraries"]) == 1
    assert len(report["libraries"][0]["cells"]) == 1
    return {p["name"]: p for p in report["libraries"][0]["cells"][0]["params"]}


def test_layer_param_accepts_a_layer_datatype_object(tmp_path):
    root, library, cell = _params_pdk(tmp_path)
    output = tmp_path / "out.gds"

    _generate(root, library, cell, output, {"layer": {"layer": 67, "datatype": 20}})

    assert _layers(output) == ["67/20"]


@pytest.mark.parametrize(
    "spec",
    [
        {"layer": "67", "datatype": 20},
        {"layer": 67, "datatype": 20.5},
        {"layer": 67.0, "datatype": 20},
        {},
    ],
    ids=repr,
)
def test_layer_datatype_object_requires_integers(tmp_path, spec):
    root, library, cell = _params_pdk(tmp_path)
    output = tmp_path / "out.gds"

    with pytest.raises(PdkPCellError, match=r"params\.layer must be a layer string"):
        _generate(root, library, cell, output, {"layer": spec})

    assert not output.exists()


def test_out_of_range_layer_number_is_an_application_error(tmp_path):
    """KLayout itself raises from ``LayerInfo.from_string`` on this one; the
    request still fails as a param error, never a traceback."""
    root, library, cell = _params_pdk(tmp_path)
    output = tmp_path / "out.gds"

    with pytest.raises(PdkPCellError, match=r"params\.layer is not a valid layer"):
        _generate(root, library, cell, output, {"layer": "9" * 25})

    assert not output.exists()


@pytest.mark.parametrize(
    ("name", "type_name"), [("mark", "shape"), ("on_change", "callback")]
)
def test_parameter_with_no_json_spelling_cannot_be_set(tmp_path, name, type_name):
    root, library, cell = _params_pdk(tmp_path)
    output = tmp_path / "out.gds"

    with pytest.raises(PdkPCellError) as excinfo:
        _generate(root, library, cell, output, {name: "x"})

    assert (
        f"PDK PCell '{library}/{cell}': params.{name} has PCell parameter type "
        f"'{type_name}', which has no JSON spelling"
    ) in str(excinfo.value)
    assert not output.exists()
    listed = _listed_params(root)[name]
    assert listed["type"] == type_name
    assert listed["settable"] is False
    assert listed["choices"] == []


def test_list_pdk_pcells_renders_a_non_json_default(tmp_path):
    """KLayout keeps a dict ``TypeList`` default a dict; JSON needs string
    keys, and every nested value is rendered the same way."""
    root, _library, _cell = _params_pdk(tmp_path)

    assert _listed_params(root)["table"]["default"] == {"1": "a"}


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("6V", "6V"),
        (5, 5),
        (5, 5.0),
        (None, None),
        ([1, [2.0, "x"]], [1, [2, "x"]]),
        ({"a": [1], "b": None}, {"b": None, "a": [1.0]}),
        ((1, 2), [1, 2]),
        (True, True),
        ([False, [True]], [False, [True]]),
    ],
    ids=repr,
)
def test_json_equal_matches_the_same_json_value(left, right):
    assert json_equal(left, right)
    assert json_equal(right, left)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (True, 1),
        (False, 0),
        (0, None),
        ([True], [1]),
        ({"a": [False]}, {"a": [0]}),
        ("5", 5),
        ("5V", 5),
        ([1], [1, 1]),
        ([1], 1),
        ([], {}),
        ({"a": 1}, {"b": 1}),
        ({"a": 1}, {"a": 1, "b": 2}),
        # An explicit id: ``ids=repr`` of a bare ``object()`` is its heap
        # address, which differs per xdist worker and aborts collection.
        pytest.param("9/1", object(), id="'9/1'-non-json-object"),
    ],
    ids=repr,
)
def test_json_equal_keeps_bool_and_shape_apart_at_every_depth(left, right):
    """Python's ``==`` equates ``True`` with ``1``; a choice match must not,
    at any nesting level. A non-JSON operand is unequal, never an error."""
    assert not json_equal(left, right)
    assert not json_equal(right, left)
