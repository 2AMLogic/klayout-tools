"""The ``socket_check`` split into acyclic sibling modules (issue #8584).

``klayout_tools.socket_check`` used to hold three subsystems in one file.
Descriptor validation now lives in ``socket_descriptor``, power-port
measurement and grading in ``socket_power_ports``, and the pin-name heuristic
in ``socket_pin_match``. This is a behaviour-preserving refactor, so the
suites that exercise the verb (``test_socket_check.py``,
``test_socket_check_label.py``) are the primary guard; this file pins the four
properties those suites cannot see:

- the layout's text shapes are walked **once** per run, not once per
  consumer (the ``pins`` check and the ``power_ports`` facts share one index);
- every name consumers import from ``klayout_tools.socket_check`` is still
  there, and is the sibling module's own object (no divergent copies);
- the sibling modules stay acyclic *inside* the verb group, which
  ``import-boundaries.json`` cannot check (it only sees group-to-group
  edges);
- ``_validate_pin`` reports a multi-fault pin's faults in the same order the
  single inlined loop always did.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

import klayout_tools.socket_check as socket_check
import klayout_tools.socket_descriptor as socket_descriptor
import klayout_tools.socket_pin_match as socket_pin_match
import klayout_tools.socket_pins_check as socket_pins_check
import klayout_tools.socket_power_ports as socket_power_ports
from klayout_tools.socket_check import (
    SocketCheckError,
    load_socket_descriptor,
    run_socket_check,
)
from klayout_tools.socket_descriptor import _is_layer_pair, validate_socket_descriptor
from test_socket_check import (
    MET1,
    _basic_descriptor,
    _layout_with_pin,
    _supply_descriptor,
    _supply_layout,
    _write_layout,
    _write_socket,
)

# --------------------------------------------------------------------------- #
# one text walk per run
# --------------------------------------------------------------------------- #


@pytest.fixture
def text_walks(monkeypatch) -> list[int]:
    """One entry per full walk of the layout's text shapes."""
    calls: list[int] = []
    real = socket_check._collect_texts

    def counting(layout, top_cells):
        calls.append(1)
        return real(layout, top_cells)

    monkeypatch.setattr(socket_check, "_collect_texts", counting)
    return calls


def _signal_descriptor(**overrides) -> dict:
    pin = {"name": "SIG", "layer": list(MET1), "x": 1.0, "y": 1.0}
    return _basic_descriptor(pins=[pin], reserved_layers=[], budgets=[], **overrides)


def _walk_case(case: str) -> tuple:
    """``(layout, descriptor)`` for one pin-declaration shape."""
    if case == "pins_omitted":
        descriptor = _basic_descriptor(reserved_layers=[], budgets=[])
        del descriptor["pins"]
        return _layout_with_pin(text="SIG", layer=MET1), descriptor
    if case == "pins_empty":
        descriptor = _basic_descriptor(pins=[], reserved_layers=[], budgets=[])
        return _layout_with_pin(text="SIG", layer=MET1), descriptor
    if case == "signal_only":
        return _layout_with_pin(text="SIG", layer=MET1), _signal_descriptor()
    if case == "supply_graded":
        return _supply_layout(), _supply_descriptor(power_ports={})
    if case == "supply_grading_skipped":
        # No descriptor `power_ports` object and not requested: the facts are
        # still measured, so the label index is still needed.
        return _supply_layout(), _supply_descriptor()
    assert case == "power_only"
    pins = [{"name": "VDD", "layer": list(MET1), "x": 0.5, "y": 4.5, "use": "POWER"}]
    return _supply_layout(), _supply_descriptor(pins=pins, power_ports={})


@pytest.mark.parametrize(
    ("case", "walks"),
    [
        ("pins_omitted", 0),
        ("pins_empty", 0),
        ("signal_only", 1),
        ("supply_graded", 1),
        ("supply_grading_skipped", 1),
        ("power_only", 1),
    ],
)
def test_layout_text_shapes_are_walked_at_most_once(tmp_path, text_walks, case, walks):
    """Before #8584 a supply pin cost two walks: ``power_ports`` indexed the
    texts, then ``pins`` indexed them again. Zero pins cost none."""
    layout, descriptor = _walk_case(case)

    run_socket_check(
        _write_layout(layout, tmp_path), _write_socket(descriptor, tmp_path)
    )

    assert len(text_walks) == walks


def test_shared_index_still_resolves_an_aliased_supply_label(tmp_path, text_walks):
    """The ``pins`` check and the power-port facts read one index, so an
    aliased supply label (``label`` differs from ``name``) must resolve for
    both -- including when power grading is skipped, where the facts are
    measured anyway."""
    pins = [
        {
            "name": "PORT_VDD",
            "label": "VDD",
            "layer": list(MET1),
            "x": 0.5,
            "y": 4.5,
            "use": "POWER",
        },
        {"name": "VSS", "layer": list(MET1), "x": 9.5, "y": 4.5, "use": "GROUND"},
    ]
    report = run_socket_check(
        _write_layout(_supply_layout(), tmp_path),
        _write_socket(_supply_descriptor(pins=pins), tmp_path),
    )

    checks = {c["name"]: c for c in report["checks"]}
    assert checks["pins"]["status"] == "pass"
    assert checks["power_ports"]["status"] == "skipped"
    assert {p["name"]: p["label_found"] for p in report["power_ports"]["ports"]} == {
        "PORT_VDD": True,
        "VSS": True,
    }
    assert len(text_walks) == 1


def test_missing_alias_is_reported_by_both_consumers_from_one_walk(
    tmp_path, text_walks
):
    pins = [
        {
            "name": "VDD",
            "label": "NO_SUCH_TEXT",
            "layer": list(MET1),
            "x": 0.5,
            "y": 4.5,
            "use": "POWER",
        },
        {"name": "VSS", "layer": list(MET1), "x": 9.5, "y": 4.5, "use": "GROUND"},
    ]
    report = run_socket_check(
        _write_layout(_supply_layout(), tmp_path),
        _write_socket(_supply_descriptor(pins=pins, power_ports={}), tmp_path),
    )

    checks = {c["name"]: c for c in report["checks"]}
    assert [v["pin"] for v in checks["pins"]["violations"]] == ["VDD"]
    assert checks["pins"]["violations"][0]["reason"] == "missing"
    vdd = next(p for p in report["power_ports"]["ports"] if p["name"] == "VDD")
    assert vdd["label_found"] is False
    assert vdd["label_reason"] == "missing"
    assert [(v["pin"], v["reason"]) for v in checks["power_ports"]["violations"]] == [
        ("VDD", "missing_label")
    ]
    assert len(text_walks) == 1


def test_declared_power_only_socket_still_reports_no_ground_pin(tmp_path):
    layout, descriptor = _walk_case("power_only")

    report = run_socket_check(
        _write_layout(layout, tmp_path), _write_socket(descriptor, tmp_path)
    )

    check = next(c for c in report["checks"] if c["name"] == "power_ports")
    assert [(v["pin"], v["reason"]) for v in check["violations"]] == [
        (None, "no_ground_pin")
    ]


# --------------------------------------------------------------------------- #
# the public surface of klayout_tools.socket_check is unchanged
# --------------------------------------------------------------------------- #

#: ``(name, defining module)`` for everything the split moved.
MOVED = [
    ("SocketCheckError", socket_descriptor),
    ("SOCKET_SCHEMA", socket_descriptor),
    ("POWER_PORT_EDGES", socket_descriptor),
    ("GROUND_NAME_TOKENS", socket_pin_match),
    ("POWER_NAME_TOKENS", socket_pin_match),
    ("classify_pin_by_name", socket_pin_match),
    ("DEFAULT_POWER_PORT_EDGE_BAND_UM", socket_power_ports),
    ("SUPPLY_PIN_USES", socket_power_ports),
    ("POWER_PORT_REASONS", socket_power_ports),
    ("assess_power_port", socket_power_ports),
    ("grade_power_ports", socket_power_ports),
]


@pytest.mark.parametrize(("name", "home"), MOVED, ids=[m[0] for m in MOVED])
def test_moved_name_is_still_importable_from_socket_check(name, home):
    """Consumers (``lef_abstract``, ``lvs``, ``signoff``) import these from
    ``socket_check``; it must hand back the sibling's own object, never a
    divergent copy -- a second ``SocketCheckError`` class would stop the CLI's
    ``except`` from matching."""
    assert getattr(socket_check, name) is getattr(home, name)


def test_dunder_all_names_all_resolve():
    declared = set(socket_check.__all__)
    assert {name for name, _home in MOVED} <= declared
    assert {"CHECK_NAMES", "load_socket_descriptor", "run_socket_check"} <= declared
    assert all(hasattr(socket_check, name) for name in declared)


# --------------------------------------------------------------------------- #
# the sibling modules are acyclic inside the verb group
# --------------------------------------------------------------------------- #

#: Rank in the verb group's internal import order: a module may import only
#: modules of strictly lower rank, which is what makes the graph acyclic.
RANKS = {
    "socket_pin_match": 0,
    "socket_descriptor": 0,
    "socket_power_ports": 1,
    "socket_pins_check": 2,
    "socket_check": 3,
}


def _imports(module) -> tuple[set[str], set[str]]:
    """``(group_siblings, external_roots)`` imported anywhere in ``module``,
    including function-local imports. Siblings are named without the
    ``klayout_tools.`` prefix."""
    tree = ast.parse(Path(module.__file__).read_text())
    siblings: set[str] = set()
    external: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level == 1 and node.module:
                siblings.add(node.module)
            elif node.level == 1:
                siblings.update(alias.name for alias in node.names)
            elif node.level == 0 and node.module:
                external.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            external.update(alias.name.split(".")[0] for alias in node.names)
    return siblings & set(RANKS), external


@pytest.mark.parametrize(
    "module",
    [
        socket_pin_match,
        socket_descriptor,
        socket_power_ports,
        socket_pins_check,
        socket_check,
    ],
)
def test_group_internal_imports_only_point_to_lower_ranks(module):
    name = module.__name__.rsplit(".", 1)[1]
    siblings, _external = _imports(module)

    assert all(RANKS[s] < RANKS[name] for s in siblings), (name, sorted(siblings))


def test_socket_check_depends_on_every_sibling():
    """The re-exports are only honest while ``socket_check`` imports all
    three siblings it re-exports from; the fourth holds its ``pins`` check."""
    siblings, _external = _imports(socket_check)

    assert siblings == {
        "socket_descriptor",
        "socket_pin_match",
        "socket_pins_check",
        "socket_power_ports",
    }


@pytest.mark.parametrize("module", [socket_descriptor, socket_pin_match])
def test_pure_modules_need_no_klayout_and_no_file_access(module):
    """``socket_descriptor`` validates decoded JSON and ``socket_pin_match``
    reads a pre-built text index: neither needs ``klayout`` or the request
    loader, so the descriptor half stays importable and testable alone."""
    siblings, external = _imports(module)
    tree_source = Path(module.__file__).read_text()

    assert "klayout" not in external
    assert "_paths" not in re.findall(r"from \.(\w+) import", tree_source)


# --------------------------------------------------------------------------- #
# descriptor validation: the entry point and the per-pin split
# --------------------------------------------------------------------------- #


def test_validate_socket_descriptor_matches_the_file_loader(tmp_path):
    descriptor = _basic_descriptor(
        power_ports={"edge_band_um": 1, "edges": ["left"], "allowed_layers": [[68, 20]]}
    )

    from_file = load_socket_descriptor(_write_socket(descriptor, tmp_path))

    assert validate_socket_descriptor(json.loads(json.dumps(descriptor))) == from_file


@pytest.mark.parametrize("value", [[], None, "x", 3, [{"outline": {}}]])
def test_validate_socket_descriptor_rejects_a_non_object(value):
    with pytest.raises(SocketCheckError, match="must decode to a JSON object"):
        validate_socket_descriptor(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([68, 20], True),
        ([0, 0], True),
        ([68], False),
        ([68, 20, 0], False),
        ([68.0, 20], False),
        ([True, 1], False),
        (["68", "20"], False),
        ((68, 20), False),
        ("ab", False),
        (None, False),
    ],
)
def test_is_layer_pair(value, expected):
    assert _is_layer_pair(value) is expected


def _one_pin(**fields) -> dict:
    pin = {"name": "A", "layer": [68, 20], "x": 1.0, "y": 1.0}
    pin.update(fields)
    return {"outline": {"x0": 0, "y0": 0, "x1": 10, "y1": 10}, "pins": [pin]}


#: ``(fields set on one pin, text of the one error that must be reported)``.
#: Each row sets two faults; the earlier field in descriptor order wins, as it
#: did when ``_validate_pins`` was a single loop.
FAULT_ORDER = [
    ({"name": "", "layer": "no"}, "pins[0].name"),
    ({"label": 1, "layer": "no"}, "pins[0].label"),
    ({"layer": "no", "x": "no"}, "pins[0].layer"),
    ({"x": "no", "tolerance_um": -1}, "pins[0].x"),
    ({"y": None, "direction": "BAD"}, "pins[0].y"),
    ({"tolerance_um": -1, "width_um": "w"}, "pins[0].tolerance_um"),
    ({"width_um": "w", "height_um": "h"}, "pins[0].width_um"),
    ({"height_um": "h", "direction": "BAD"}, "pins[0].height_um"),
    ({"direction": "BAD", "use": "BAD"}, "pins[0].direction"),
    ({"use": "BAD", "metal_layer": "bad"}, "pins[0].use"),
    # An integer too large for float() is refused at its own field (issue
    # #8657: the guard is ``is_finite_number``), in descriptor order, so it is
    # reported ahead of the later, ordinary fault rather than crashing at the
    # float() conversion.
    ({"x": 10**400, "direction": "BAD"}, "pins[0].x"),
    ({"tolerance_um": 10**400, "use": "BAD"}, "pins[0].tolerance_um"),
]


@pytest.mark.parametrize(
    ("fields", "reported"),
    FAULT_ORDER,
    ids=[row[1] + str(i) for i, row in enumerate(FAULT_ORDER)],
)
def test_a_multi_fault_pin_reports_the_same_fault_first(fields, reported):
    with pytest.raises(SocketCheckError) as excinfo:
        validate_socket_descriptor(_one_pin(**fields))

    assert re.search(re.escape(reported) + r"'", str(excinfo.value)), str(excinfo.value)


def test_the_first_faulty_pin_is_the_one_reported():
    descriptor = _one_pin(use="BAD")
    descriptor["pins"].append({"name": "B", "layer": "no", "x": 1, "y": 1})

    with pytest.raises(SocketCheckError, match=re.escape("pins[0].use")):
        validate_socket_descriptor(descriptor)


def test_a_valid_pin_is_normalised_field_for_field():
    descriptor = _one_pin(
        label="LBL",
        tolerance_um=2,
        width_um=3,
        height_um=4.5,
        direction="INPUT",
        use="SIGNAL",
        metal_layer=[68, 20],
        x=1,
        y=2,
    )

    (pin,) = validate_socket_descriptor(descriptor)["pins"]

    assert pin == {
        "name": "A",
        "label": "LBL",
        "layer": (68, 20),
        "x": 1.0,
        "y": 2.0,
        "tolerance_um": 2.0,
        "width_um": 3,
        "height_um": 4.5,
        "direction": "INPUT",
        "use": "SIGNAL",
        "metal_layer": (68, 20),
        "conductor_only": False,
    }
    assert isinstance(pin["x"], float) and isinstance(pin["tolerance_um"], float)


def test_an_absent_tolerance_defaults_to_zero_and_size_stays_none():
    (pin,) = validate_socket_descriptor(_one_pin())["pins"]

    assert pin["tolerance_um"] == 0.0
    assert pin["width_um"] is None and pin["height_um"] is None
    assert pin["label"] is None and pin["metal_layer"] is None
    assert pin["conductor_only"] is False
