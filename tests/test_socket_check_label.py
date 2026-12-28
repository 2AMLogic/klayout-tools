"""Per-pin ``label`` on a socket descriptor's pins (issue #8370).

``pins[].name`` is the *published* interface name -- what ``klt lef-abstract``
writes as ``PIN <name>`` and what every diagnostic reports. An optional
``pins[].label`` names the *physical* text drawn in the layout, so a block
whose internal labels differ from its integrator-facing contract can still be
checked: the ``pins`` check and the ``power_ports`` facts (one shared matcher)
look up ``label`` when it is declared, else ``name`` as before.

Fixtures mirror the issue's reproduction: three met1 rectangles reaching the
left outline edge, labelled on 68/5 (the sky130 68/5-over-68/20 convention) --
two carry ``ROLE_VDD`` and publish as ``PORT0``/``PORT1``, one carries
``ROLE_GND`` and publishes as ``RETURN``.
"""

from __future__ import annotations

import json

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.socket_check import SocketCheckError, run_socket_check
from test_socket_check import (
    MET1,
    MET1_LABEL,
    _basic_descriptor,
    _load_schema,
    _write_layout,
    _write_socket,
)

#: ``(published name, layout text, use, metal box in um)`` -- every box
#: touches the left outline edge (x0 = 0), so each is an edge-accessible port.
PORTS = (
    ("PORT0", "ROLE_VDD", "POWER", (0.0, 7.0, 1.0, 8.0)),
    ("PORT1", "ROLE_VDD", "POWER", (0.0, 4.0, 1.0, 5.0)),
    ("RETURN", "ROLE_GND", "GROUND", (0.0, 1.0, 1.0, 2.0)),
)

WITHOUT_LABEL = {name: {"label": None} for name, _text, _use, _box in PORTS}


def _dbu(um: float) -> int:
    return round(um * 1000)


def _roles_layout(extra_texts: tuple[tuple[str, float, float], ...] = ()) -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    met1 = layout.layer(*MET1)
    label_layer = layout.layer(*MET1_LABEL)
    for _name, text, _use, (x0, y0, x1, y1) in PORTS:
        top.shapes(met1).insert(kdb.Box(_dbu(x0), _dbu(y0), _dbu(x1), _dbu(y1)))
        top.shapes(label_layer).insert(
            kdb.Text(
                text, kdb.Trans(kdb.Vector(_dbu((x0 + x1) / 2), _dbu((y0 + y1) / 2)))
            )
        )
    for text, x, y in extra_texts:
        top.shapes(label_layer).insert(
            kdb.Text(text, kdb.Trans(kdb.Vector(_dbu(x), _dbu(y))))
        )
    return layout


def _roles_descriptor(**overrides) -> dict:
    """The three-port descriptor, with the `power_ports` check requested.
    ``overrides`` maps a published name to a dict merged into that pin --
    e.g. ``PORT1={"x": 0.6}`` shifts one expected position,
    ``PORT1={"label": None}`` drops one label."""
    pins = []
    for name, text, use, (x0, y0, x1, y1) in PORTS:
        pin = {
            "name": name,
            "label": text,
            "layer": list(MET1_LABEL),
            "metal_layer": list(MET1),
            "x": (x0 + x1) / 2,
            "y": (y0 + y1) / 2,
            "use": use,
        }
        pin.update(overrides.get(name, {}))
        pins.append(pin)
    return _basic_descriptor(pins=pins, reserved_layers=[], budgets=[], power_ports={})


def _run_roles(tmp_path, *, extra_texts=(), **overrides) -> dict:
    layout_path = _write_layout(_roles_layout(extra_texts), tmp_path)
    socket_path = _write_socket(_roles_descriptor(**overrides), tmp_path)
    return run_socket_check(layout_path, socket_path)


def _check(report: dict, name: str) -> dict:
    return next(c for c in report["checks"] if c["name"] == name)


def _ports(report: dict) -> dict:
    return {port["name"]: port for port in report["power_ports"]["ports"]}


# ---------------------------------------------------------------------------
# positive: published names + per-pin label
# ---------------------------------------------------------------------------


def test_label_matches_layout_text_and_every_check_passes(tmp_path):
    report = _run_roles(tmp_path)

    assert report["status"] == "pass"
    pins = _check(report, "pins")
    assert pins["status"] == "pass"
    assert pins["violation_count"] == 0
    assert _check(report, "outline")["status"] == "pass"
    assert _check(report, "power_ports")["status"] == "pass"


def test_two_published_pins_may_share_one_physical_label(tmp_path):
    """``ROLE_VDD`` is drawn twice, once per location; ``PORT0`` and
    ``PORT1`` both declare it, and each is told apart by its own position.
    A document-level label->name map could not express this (issue #8370)."""
    descriptor = _roles_descriptor()
    labels = [pin["label"] for pin in descriptor["pins"]]
    assert labels == ["ROLE_VDD", "ROLE_VDD", "ROLE_GND"]

    ports = _ports(_run_roles(tmp_path))

    assert [ports[name]["label_found"] for name in ("PORT0", "PORT1")] == [True, True]
    assert ports["PORT0"]["x_um"] == 0.5 and ports["PORT0"]["y_um"] == 7.5
    assert ports["PORT1"]["x_um"] == 0.5 and ports["PORT1"]["y_um"] == 4.5


def test_power_ports_facts_carry_published_name_and_label_found(tmp_path):
    ports = _ports(_run_roles(tmp_path))

    assert sorted(ports) == ["PORT0", "PORT1", "RETURN"]
    for name, port in ports.items():
        assert port["name"] == name
        assert port["label_found"] is True
        assert port["label_reason"] is None
        assert port["geometry_source"] == "drawn"


# ---------------------------------------------------------------------------
# negative: one location broken, the others stay valid
# ---------------------------------------------------------------------------


def test_wrong_layer_on_one_label_keeps_other_locations_valid(tmp_path):
    report = _run_roles(tmp_path, PORT1={"layer": [67, 5]})

    pins = _check(report, "pins")
    assert pins["status"] == "fail"
    assert pins["violation_count"] == 1
    violation = pins["violations"][0]
    assert violation["pin"] == "PORT1"
    assert violation["reason"] == "wrong_layer"
    assert violation["expected"]["layer"] == "67/5"
    assert violation["expected"]["label"] == "ROLE_VDD"
    # Every matching label found, regardless of position: both ROLE_VDD.
    assert [a["layer"] for a in violation["actual"]] == ["68/5", "68/5"]
    assert [a["y_um"] for a in violation["actual"]] == [4.5, 7.5]


def test_shifted_position_beyond_tolerance_is_misplaced(tmp_path):
    report = _run_roles(tmp_path, PORT1={"x": 0.6})

    pins = _check(report, "pins")
    assert [v["pin"] for v in pins["violations"]] == ["PORT1"]
    violation = pins["violations"][0]
    assert violation["reason"] == "misplaced"
    assert violation["expected"]["x_um"] == 0.6
    assert violation["expected"]["label"] == "ROLE_VDD"
    assert [a["x_um"] for a in violation["actual"]] == [0.5, 0.5]


def test_label_matching_no_text_is_missing(tmp_path):
    report = _run_roles(tmp_path, PORT1={"label": "ROLE_VSS"})

    violation = _check(report, "pins")["violations"][0]
    assert violation["pin"] == "PORT1"
    assert violation["reason"] == "missing"
    assert violation["expected"]["label"] == "ROLE_VSS"
    assert violation["actual"] == []


def test_power_ports_follows_the_same_mismatch(tmp_path):
    """One shared matcher: the broken location's fact is ``label_found:
    false`` with the ``pins`` check's own reason, under its published name."""
    report = _run_roles(tmp_path, PORT1={"layer": [67, 5]})

    ports = _ports(report)
    assert ports["PORT1"]["label_found"] is False
    assert ports["PORT1"]["label_reason"] == "wrong_layer"
    assert ports["PORT0"]["label_found"] is True
    assert ports["RETURN"]["label_found"] is True
    check = _check(report, "power_ports")
    assert check["status"] == "fail"
    assert check["violations"] == [
        {"pin": "PORT1", "reason": "missing_label", "use": "POWER"}
    ]


# ---------------------------------------------------------------------------
# legacy: no label -> matched by name, output unchanged
# ---------------------------------------------------------------------------


def test_published_names_without_label_report_missing(tmp_path):
    """The gap the issue reports: the published names are not layout text,
    so every translated pin is ``missing`` although the geometry is right."""
    report = _run_roles(tmp_path, **WITHOUT_LABEL)

    assert _check(report, "outline")["status"] == "pass"
    pins = _check(report, "pins")
    assert pins["status"] == "fail"
    assert [v["pin"] for v in pins["violations"]] == ["PORT0", "PORT1", "RETURN"]
    assert {v["reason"] for v in pins["violations"]} == {"missing"}


def test_name_alone_still_matches_when_it_is_the_layout_text(tmp_path):
    """Legacy rule unchanged: without ``label``, ``name`` is the text."""
    report = _run_roles(
        tmp_path,
        PORT0={"name": "ROLE_VDD", "label": None},
        PORT1={"name": "ROLE_VDD", "label": None},
        RETURN={"name": "ROLE_GND", "label": None},
    )

    assert _check(report, "pins")["status"] == "pass"
    assert _check(report, "power_ports")["status"] == "pass"
    assert sorted(_ports(report)) == ["ROLE_GND", "ROLE_VDD"]


def test_violation_shape_unchanged_for_pin_without_label(tmp_path):
    """Byte-for-byte the pre-issue violation: no ``label`` key anywhere."""
    report = _run_roles(tmp_path, PORT1={"label": None})

    (violation,) = _check(report, "pins")["violations"]
    assert violation == {
        "pin": "PORT1",
        "reason": "missing",
        "expected": {
            "layer": "68/5",
            "x_um": 0.5,
            "y_um": 4.5,
            "tolerance_um": 0.0,
        },
        "actual": [],
    }
    assert set(_ports(report)["PORT1"]) == set(_ports(report)["PORT0"])


def test_label_null_behaves_as_absent(tmp_path):
    report = _run_roles(tmp_path, PORT1={"label": None})

    violations = _check(report, "pins")["violations"]
    assert [v["pin"] for v in violations] == ["PORT1"]
    assert violations[0]["reason"] == "missing"


# ---------------------------------------------------------------------------
# edge cases
# ---------------------------------------------------------------------------


def test_label_equal_to_another_pins_name_matches_only_that_text(tmp_path):
    """A label is looked up as text, never confused with a sibling's
    published ``name``: ``PORT1`` declares ``ROLE_VDD``, and the layout's
    extra ``PORT1`` text is what ``RETURN`` declares as its own label."""
    report = _run_roles(
        tmp_path,
        extra_texts=(("PORT1", 5.5, 7.5),),
        RETURN={"label": "PORT1", "x": 5.5, "y": 7.5},
    )

    assert _check(report, "pins")["status"] == "pass"


def test_label_and_name_matching_mix_freely_across_pins(tmp_path):
    """Each pin is matched on its own rule: ``PORT0`` by its label, the
    middle pin by its renamed ``name`` ``ROLE_GND`` (that text is 3 um below
    where the pin expects it, so it is misplaced -- reported under the
    renamed name), ``RETURN`` by a name that is no layout text at all
    (missing)."""
    report = _run_roles(
        tmp_path,
        PORT1={"label": None, "name": "ROLE_GND"},
        RETURN={"label": None},
    )

    violations = {v["pin"]: v["reason"] for v in _check(report, "pins")["violations"]}
    assert violations == {"ROLE_GND": "misplaced", "RETURN": "missing"}


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_label", [5, "", ["ROLE_VDD"], True])
def test_cli_rejects_non_string_or_empty_label(tmp_path, bad_label):
    layout_path = _write_layout(_roles_layout(), tmp_path)
    socket_path = _write_socket(_roles_descriptor(PORT1={"label": bad_label}), tmp_path)

    with pytest.raises(
        SocketCheckError, match=r"pins\[1\]\.label' must be a non-empty"
    ):
        run_socket_check(layout_path, socket_path)


def test_schema_accepts_label_and_still_rejects_unknown_pin_keys():
    jsonschema.validate(instance=_roles_descriptor(), schema=_load_schema())

    unknown = _roles_descriptor()
    unknown["pins"][0]["colour"] = "red"
    with pytest.raises(jsonschema.exceptions.ValidationError):
        jsonschema.validate(instance=unknown, schema=_load_schema())


@pytest.mark.parametrize("bad_label", ["", 5, ["ROLE_VDD"]])
def test_schema_rejects_empty_or_non_string_label(bad_label):
    broken = _roles_descriptor(PORT1={"label": bad_label})

    with pytest.raises(jsonschema.exceptions.ValidationError):
        jsonschema.validate(instance=broken, schema=_load_schema())


def test_schema_accepts_null_label():
    jsonschema.validate(
        instance=_roles_descriptor(**WITHOUT_LABEL), schema=_load_schema()
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_json_passes_with_label(tmp_path, capsys):
    layout_path = _write_layout(_roles_layout(), tmp_path)
    socket_path = _write_socket(_roles_descriptor(), tmp_path)

    code = main(
        ["socket-check", layout_path, "--socket", socket_path, "--format", "json"]
    )
    data = json.loads(capsys.readouterr().out)

    assert code == 0
    assert data["status"] == "pass"
    assert data["checks"][0] == {
        "name": "pins",
        "status": "pass",
        "violation_count": 0,
        "violations": [],
        "skip_reason": None,
    }


def test_cli_json_reports_published_names_in_violations(tmp_path, capsys):
    layout_path = _write_layout(_roles_layout(), tmp_path)
    socket_path = _write_socket(_roles_descriptor(**WITHOUT_LABEL), tmp_path)

    code = main(
        ["socket-check", layout_path, "--socket", socket_path, "--format", "json"]
    )
    data = json.loads(capsys.readouterr().out)

    assert code == 3
    assert [v["pin"] for v in data["checks"][0]["violations"]] == [
        "PORT0",
        "PORT1",
        "RETURN",
    ]
