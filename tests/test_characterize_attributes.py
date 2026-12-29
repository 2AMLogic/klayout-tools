"""``area`` and ``footprint`` on a ``klt characterize`` cell (issue #11723).

Both used to reach the Liberty writer as the request gave them: a string
``area`` raised a bare ``TypeError`` from ``format_number`` and NaN a
``LibertyWriteError`` -- both *after* every simulation had been paid for --
while ``-1`` and ``true`` were written as ``area : -1;`` and ``area : 1;``
without complaint. They are now refused when the cell is resolved, before a
deck is built, and an optional ``footprint`` is written as the cell's
``cell_footprint``. The rejection tests use ``_never_simulate`` to assert
validation happens before simulation. The round-trip test uses ngspice
and Statime on the worked characterization example.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import characterize, characterize_attributes, liberty_writer
from klayout_tools.cli import main

BAD_AREAS = [
    pytest.param(None, id="null"),
    pytest.param("6.6", id="string"),
    pytest.param(True, id="true"),
    pytest.param(False, id="false"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="-inf"),
    pytest.param(-1.0, id="negative"),
    pytest.param(10**400, id="huge-int"),
    pytest.param([6.6], id="array"),
    pytest.param({"um2": 6.6}, id="object"),
]

BAD_FOOTPRINTS = [
    pytest.param(None, id="null"),
    pytest.param("", id="empty"),
    pytest.param("   ", id="blank"),
    pytest.param("inv\nname", id="newline"),
    pytest.param("inv\x00name", id="nul"),
    pytest.param("inv\ud800", id="surrogate"),
    pytest.param(1, id="number"),
    pytest.param(True, id="boolean"),
    pytest.param(["inv_1"], id="array"),
    pytest.param({"name": "inv_1"}, id="object"),
]


@pytest.fixture
def _never_simulate(monkeypatch):
    def refuse(**_kwargs):
        raise AssertionError("a bad cell attribute reached simulation")

    monkeypatch.setattr(characterize, "_characterize_cell", refuse)


def _netlist(tmp_path: Path) -> str:
    path = tmp_path / "cells.spice"
    path.write_text(
        ".subckt inv_demo Y A VDD VSS\n"
        "MN Y A VSS VSS nfet_demo w=1u l=0.15u\n"
        "MP Y A VDD VDD pfet_demo w=2u l=0.15u\n"
        ".ends inv_demo\n"
        "\n"
        ".subckt nand2_demo Y A B VDD VSS\n"
        "MN0 Y A net1 VSS nfet_demo w=2u l=0.15u\n"
        "MN1 net1 B VSS VSS nfet_demo w=2u l=0.15u\n"
        "MP0 Y A VDD VDD pfet_demo w=2u l=0.15u\n"
        "MP1 Y B VDD VDD pfet_demo w=2u l=0.15u\n"
        ".ends nand2_demo\n"
    )
    return str(path)


def _inv_cell(tmp_path: Path) -> dict:
    return {
        "name": "inv_demo",
        "netlist": _netlist(tmp_path),
        "pins": [
            {"name": "A", "direction": "input", "capacitance_pf": 0.002},
            {"name": "Y", "direction": "output", "function": "!A"},
        ],
        "power_pins": {"vdd": "VDD", "gnd": "VSS"},
    }


def _nand2_cell(tmp_path: Path) -> dict:
    return {
        "name": "nand2_demo",
        "netlist": _netlist(tmp_path),
        "pins": [
            {"name": "A", "direction": "input", "capacitance_pf": 0.002},
            {"name": "B", "direction": "input", "capacitance_pf": 0.002},
            {"name": "Y", "direction": "output", "function": "!(A*B)"},
        ],
        "power_pins": {"vdd": "VDD", "gnd": "VSS"},
    }


def _request(tmp_path: Path, cell: dict) -> dict:
    return {
        "cell": cell,
        "corner": {"name": "tt", "supply_v": 1.8, "temperature_c": 25},
        "grid": {"input_transition_ns": [0.02, 0.08], "output_load_pf": [0.005, 0.03]},
    }


def _batch_request(tmp_path: Path, *cells: dict) -> dict:
    request = _request(tmp_path, cells[0])
    request.pop("cell")
    request["cells"] = list(cells)
    return request


def _refused(tmp_path: Path, request: dict, match: str) -> None:
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    with pytest.raises(characterize.CharacterizeError, match=match):
        characterize.run_characterize(str(path))


# --------------------------------------------------------------------------- #
# ``characterize_attributes.resolve``
# --------------------------------------------------------------------------- #


def test_resolve_returns_each_attribute_as_given_or_none_when_omitted():
    error_cls = characterize.CharacterizeError
    resolve = characterize_attributes.resolve
    assert resolve({}, "request.cell", error_cls) == (None, None)
    assert resolve({"area": 6.6}, "request.cell", error_cls) == (6.6, None)
    assert resolve({"footprint": "inv_1"}, "request.cell", error_cls) == (
        None,
        "inv_1",
    )
    assert resolve({"area": 6.6, "footprint": "inv_1"}, "request.cell", error_cls) == (
        6.6,
        "inv_1",
    )
    # Zero is a non-negative number, and an integer is a JSON number.
    assert resolve({"area": 0}, "request.cell", error_cls) == (0.0, None)
    assert resolve({"area": 7}, "request.cell", error_cls) == (7.0, None)


@pytest.mark.parametrize("bad", BAD_AREAS)
def test_resolve_refuses_an_area_that_is_not_a_finite_non_negative_number(bad):
    with pytest.raises(
        characterize.CharacterizeError,
        match=r"request\.cells\[1\]\.area must be a finite, non-negative number",
    ):
        characterize_attributes.resolve(
            {"area": bad}, "request.cells[1]", characterize.CharacterizeError
        )


@pytest.mark.parametrize("bad", BAD_FOOTPRINTS)
def test_resolve_refuses_a_footprint_that_is_not_a_non_blank_string(bad):
    with pytest.raises(
        characterize.CharacterizeError,
        match=r"request\.cell\.footprint must be a non-empty string",
    ):
        characterize_attributes.resolve(
            {"footprint": bad}, "request.cell", characterize.CharacterizeError
        )


# --------------------------------------------------------------------------- #
# Through ``run_characterize``: refused before any simulation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad", BAD_AREAS)
@pytest.mark.usefixtures("_never_simulate")
def test_run_refuses_a_bad_area_before_any_simulation(tmp_path, bad):
    cell = _inv_cell(tmp_path)
    cell["area"] = bad
    _refused(tmp_path, _request(tmp_path, cell), r"request\.cell\.area")


@pytest.mark.parametrize("bad", BAD_FOOTPRINTS)
@pytest.mark.usefixtures("_never_simulate")
def test_run_refuses_a_bad_footprint_before_any_simulation(tmp_path, bad):
    cell = _inv_cell(tmp_path)
    cell["footprint"] = bad
    _refused(tmp_path, _request(tmp_path, cell), r"request\.cell\.footprint")


@pytest.mark.parametrize("bad", [None, "6.6", -1.0, True, float("nan")])
@pytest.mark.usefixtures("_never_simulate")
def test_run_names_the_batch_entry_whose_area_is_bad(tmp_path, bad):
    """The first cell is fine; the second is not. Every cell is resolved
    before any is simulated, so the refusal names ``cells[1]`` and the good
    cell's simulation never starts."""
    good, bad_cell = _inv_cell(tmp_path), _nand2_cell(tmp_path)
    good["area"] = 3.6
    bad_cell["area"] = bad
    _refused(
        tmp_path,
        _batch_request(tmp_path, good, bad_cell),
        r"request\.cells\[1\]\.area",
    )


@pytest.mark.parametrize("bad", [None, "", "inv\rname"])
@pytest.mark.usefixtures("_never_simulate")
def test_run_names_the_batch_entry_whose_footprint_is_bad(tmp_path, bad):
    good, bad_cell = _inv_cell(tmp_path), _nand2_cell(tmp_path)
    good["footprint"] = "inv_1"
    bad_cell["footprint"] = bad
    _refused(
        tmp_path,
        _batch_request(tmp_path, good, bad_cell),
        r"request\.cells\[1\]\.footprint",
    )


@pytest.mark.parametrize(
    ("field", "literal", "expected"),
    [
        ("area", '"6.6"', "request.cell.area must be a finite, non-negative number"),
        ("area", "-1", "request.cell.area must be a finite, non-negative number"),
        ("area", "NaN", "request.cell.area must be a finite, non-negative number"),
        ("footprint", '""', "request.cell.footprint must be a non-empty string"),
    ],
)
@pytest.mark.usefixtures("_never_simulate")
def test_a_bad_attribute_in_the_request_file_is_refused_through_the_cli(
    tmp_path, capsys, field, literal, expected
):
    """The literal is spliced into the file text, so this is exactly what an
    agent's hand-written request carries -- not a Python value."""
    request = _request(tmp_path, _inv_cell(tmp_path))
    request["cell"][field] = "@@"
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request).replace('"@@"', literal))

    exit_code = main(["characterize", str(path), "--format", "json"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["error"]["command"] == "characterize"
    assert expected in error["error"]["message"]


# --------------------------------------------------------------------------- #
# Emission: the resolved cell, the ``Cell`` model and the rendered text
# --------------------------------------------------------------------------- #


def _result(cell: dict) -> dict:
    """A ``_characterize_cell``-shaped result with no arcs and no tables."""
    return {
        "cell": cell,
        "arcs": (),
        "tables": {},
        "power_tables": {},
        "pin_capacitance": {},
        "leakage": {"cell_leakage_power_pw": None, "states": []},
        "async_arcs": None,
    }


def test_a_resolved_cell_carries_its_area_and_footprint_into_the_liberty_cell(
    tmp_path,
):
    spec = _inv_cell(tmp_path)
    spec.update(area=6.6, footprint="inv_1")
    resolved = characterize._resolve_cell_spec(spec, str(tmp_path), "request.cell")
    assert (resolved["area"], resolved["footprint"]) == (6.6, "inv_1")

    cell = characterize._build_liberty_cell(
        result=_result(resolved), grid={"output_load_pf": (0.005, 0.03)}
    )
    assert (cell.area, cell.footprint) == (6.6, "inv_1")

    bare = characterize._resolve_cell_spec(
        _inv_cell(tmp_path), str(tmp_path), "request.cell"
    )
    assert (bare["area"], bare["footprint"]) == (None, None)
    cell = characterize._build_liberty_cell(
        result=_result(bare), grid={"output_load_pf": (0.005, 0.03)}
    )
    assert (cell.area, cell.footprint) == (None, None)


def _table() -> liberty_writer.Table2D:
    return liberty_writer.Table2D((0.01, 0.02), (0.005, 0.01), ((0.1, 0.2), (0.3, 0.4)))


def _pin_cell(*args, **attributes) -> liberty_writer.Library:
    arc = liberty_writer.TimingArc(
        related_pin="A",
        timing_sense="negative_unate",
        cell_rise=_table(),
        cell_fall=_table(),
        rise_transition=_table(),
        fall_transition=_table(),
    )
    pins = (
        liberty_writer.Pin("A", "input"),
        liberty_writer.Pin("Y", "output", function="!A", arcs=(arc,)),
    )
    return liberty_writer.Library(
        name="unit_lib",
        operating_conditions=liberty_writer.OperatingConditions("tt", 1.0, 25.0, 1.8),
        cells=(liberty_writer.Cell("inv_demo", pins, *args, **attributes),),
    )


def _cell_lines(library: liberty_writer.Library) -> list[str]:
    text = liberty_writer.render_library(library)
    start = text.index("  cell (inv_demo) {")
    return text[start:].splitlines()[:-1]


def test_positional_cell_leakage_power_still_renders():
    lines = _cell_lines(_pin_cell(1.0, 0.5))
    assert lines[:3] == [
        "  cell (inv_demo) {",
        "    area : 1;",
        "    cell_leakage_power : 0.5;",
    ]


@pytest.mark.parametrize("area", [None, 3.6])
def test_a_cell_without_a_footprint_renders_exactly_as_before(area):
    """With or without an ``area``, a ``Cell`` that carries no footprint
    renders exactly the lines it did before the attribute existed: a
    footprint, when given, is the one line it adds -- right after the
    ``area`` -- and nothing else."""
    without = _cell_lines(_pin_cell(area=area, footprint=None))
    with_footprint = _cell_lines(_pin_cell(area=area, footprint="inv_1"))
    assert not any("cell_footprint" in line for line in without)
    assert ("    area : 3.6;" in without) is (area is not None)
    [footprint_line] = [line for line in with_footprint if "cell_footprint" in line]
    index = with_footprint.index(footprint_line)
    assert index == (2 if area is not None else 1)
    assert footprint_line == '    cell_footprint : "inv_1";'
    assert with_footprint[:index] + with_footprint[index + 1 :] == without


def test_a_footprint_is_written_as_an_escaped_string_after_the_area():
    assert _cell_lines(_pin_cell(area=3.6, footprint='in"v\\_1'))[:3] == [
        "  cell (inv_demo) {",
        "    area : 3.6;",
        '    cell_footprint : "in\\"v\\\\_1";',
    ]
    assert _cell_lines(_pin_cell(footprint="inv_1"))[:2] == [
        "  cell (inv_demo) {",
        '    cell_footprint : "inv_1";',
    ]


@SKIP_NO_NGSPICE
def test_escaped_footprint_round_trips_through_statime(tmp_path):
    pytest.importorskip("klt_statime_native")
    example = Path(__file__).parent.parent / "examples" / "characterize"
    workdir = tmp_path / "characterize"
    shutil.copytree(example, workdir)
    path = workdir / "request.json"
    request = json.loads(path.read_text())
    request["cell"]["footprint"] = 'in"v\\_1'
    path.write_text(json.dumps(request))

    report = characterize.run_characterize(str(path))
    roundtrip = report["liberty"]["roundtrip"]
    assert roundtrip["status"] == "pass", roundtrip["message"]
    assert (
        r'cell_footprint : "in\"v\\_1";' in Path(report["liberty"]["path"]).read_text()
    )
