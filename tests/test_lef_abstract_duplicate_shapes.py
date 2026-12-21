"""Repeated geometry statements in `klt lef-abstract` (issue #10113): each
distinct statement is written once per `PORT` and per `OBS` layer, and the
report counts what was dropped. Split from `test_lef_abstract.py` to keep that
file under its size ratchet; the PDK fixture helpers are shared, not
duplicated."""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb

import test_lef_abstract as base
from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools.cli import main
from klayout_tools.lef_abstract import LefAbstractError
from klayout_tools.lef_abstract_write import _write_lef, dedupe_emission

_run = base._run
_box_um = base._box_um
LI1_NET = base.LI1_NET
MET1_NET = base.MET1_NET
MET1_PIN = base.MET1_PIN

_PORT_RECT = [0.0, 2.0, 0.2, 3.0]
_STRAP_RECT = [0.0, 2.2, 0.5, 2.8]
_PORT_LINE = "RECT 0.0000 2.0000 0.2000 3.0000 ;"
_STRAP_LINE = "RECT 0.0000 2.2000 0.5000 2.8000 ;"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _sibling_datatype_pin_layout() -> kdb.Layout:
    """One pin whose metal is drawn on both met1 datatypes that map to the
    LEF layer ``met1`` (the drawing purpose and the pin purpose) -- so the
    port box is matched twice -- plus a genuinely distinct strap containing
    the pin point."""
    layout = kdb.Layout()
    layout.dbu = base.DBU_UM
    top = layout.create_cell("ANALOG_BLOCK")
    port = _box_um(*_PORT_RECT)
    top.shapes(layout.layer(*MET1_NET)).insert(port)
    top.shapes(layout.layer(*MET1_PIN)).insert(port)
    top.shapes(layout.layer(*MET1_PIN)).insert(_box_um(*_STRAP_RECT))
    return layout


def _vdd_descriptor(**extra) -> dict:
    return base._basic_descriptor(
        pins=[{"name": "VDD", "layer": list(MET1_PIN), "x": 0.1, "y": 2.5, **extra}]
    )


def _pin_block(lef_text: str, name: str) -> list[str]:
    lines = lef_text.splitlines()
    start = lines.index(f"  PIN {name}")
    return lines[start : lines.index(f"  END {name}", start) + 1]


def _shape_statements(lef_text: str) -> dict[str, list[str]]:
    """``{context: [RECT/POLYGON statement, ...]}`` where a context is one
    ``PORT`` (``"PIN <name> PORT <n>"``) or one ``OBS`` layer -- counted
    inside its own block, since an equal statement on another port or layer
    is independently meaningful."""
    contexts: dict[str, list[str]] = {}
    context: str | None = None
    pin_name = ""
    port_index = 0
    for raw in lef_text.splitlines():
        line = raw.strip()
        if raw.startswith("  PIN "):
            pin_name, port_index = line.split()[1], 0
        elif line == "PORT":
            port_index += 1
            context = f"PIN {pin_name} PORT {port_index}"
        elif line == "OBS":
            context = "OBS"
        elif line.startswith("LAYER ") and context == "OBS":
            context = f"OBS {line.split()[1]}"
        elif line.startswith(("RECT ", "POLYGON ")):
            assert context is not None, line
            contexts.setdefault(context, []).append(line)
        elif line == "END":
            context = None
    return contexts


def _written_statements(tmp_path: Path, **overrides) -> dict[str, list[str]]:
    """Write a LEF through the writer alone with the given ``pin_groups`` /
    ``obs``, so retained lists can be compared against the file they emit."""
    kwargs = {
        "output_path": str(tmp_path / "writer.lef"),
        "macro_name": "analog_block",
        "macro_class": "BLOCK",
        "symmetry": [],
        "width_um": 5.0,
        "height_um": 5.0,
        "foreign_um": (0.0, 0.0),
        "pin_groups": [],
        "obs": [],
        "error": LefAbstractError,
    }
    kwargs.update(overrides)
    _write_lef(**kwargs)
    return _shape_statements(Path(kwargs["output_path"]).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# coincident pin geometry, incl. sibling datatypes (library + CLI path)
# --------------------------------------------------------------------------- #


def test_coincident_pin_metal_on_sibling_datatypes_writes_one_rect_per_shape(
    tmp_path, monkeypatch
):
    report = _run(
        tmp_path,
        monkeypatch,
        layout=_sibling_datatype_pin_layout(),
        descriptor=_vdd_descriptor(),
    )

    pin = report["pins"][0]
    assert pin["geometry_source"] == "drawn"
    # First-occurrence order is kept; the second copy of the port box is gone.
    assert pin["rects_um"] == [_PORT_RECT, _STRAP_RECT]
    assert report["duplicate_shapes_dropped"] == 1
    assert _pin_block(Path(report["output"]).read_text(encoding="utf-8"), "VDD") == [
        "  PIN VDD",
        "    DIRECTION INOUT ;",
        "    USE POWER ;",
        "    PORT",
        "      LAYER met1 ;",
        "        " + _PORT_LINE,
        "        " + _STRAP_LINE,
        "    END",
        "  END VDD",
    ]
    assert report["self_check"]["status"] == "pass"
    # The supply-pin verdict still sees the drawn VDD port; the only finding
    # is the descriptor's missing GROUND pin, which this fixture never had.
    assert [f["code"] for f in report["power_pins"]["findings"]] == ["no_ground_pin"]
    assert report["power_pins"]["pins"] == [
        {
            "name": "VDD",
            "use": "POWER",
            "use_read_back": "POWER",
            "layer": "met1",
            "geometry_source": "drawn",
        }
    ]


def test_coincident_pin_metal_on_sibling_datatypes_coarse_mode_counts_too(
    tmp_path, monkeypatch
):
    report = _run(
        tmp_path,
        monkeypatch,
        layout=_sibling_datatype_pin_layout(),
        descriptor=_vdd_descriptor(),
        obs_mode="coarse",
    )

    assert report["obs_mode"] == "coarse"
    assert report["pins"][0]["rects_um"] == [_PORT_RECT, _STRAP_RECT]
    assert report["duplicate_shapes_dropped"] == 1


def test_cli_json_reports_retained_rects_and_dropped_count(
    tmp_path, monkeypatch, capsys
):
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    base._make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    layout_path = base._write_layout(_sibling_datatype_pin_layout(), tmp_path / "b.gds")
    socket_path = base._write_socket(_vdd_descriptor(), tmp_path / "socket.json")
    output = tmp_path / "out.lef"

    exit_code = main(
        [
            "lef-abstract",
            layout_path,
            "--socket",
            socket_path,
            "--macro-name",
            "analog_block",
            "--cell-library",
            "sky130_fd_sc_hd",
            "--output",
            str(output),
            "--format",
            "json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["pins"][0]["rects_um"] == [_PORT_RECT, _STRAP_RECT]
    assert payload["duplicate_shapes_dropped"] == 1
    assert _shape_statements(output.read_text(encoding="utf-8")) == {
        "PIN VDD PORT 1": [_PORT_LINE, _STRAP_LINE]
    }


# --------------------------------------------------------------------------- #
# equal coordinates in distinct ports / layers stay independently meaningful
# --------------------------------------------------------------------------- #


def test_same_named_entries_keep_an_equal_rect_per_port(tmp_path, monkeypatch):
    """Two socket entries of one net point into the same drawn pad: each
    entry is its own ``PORT``, so both carry the equal ``RECT`` (issue
    #8336's grouping is untouched) and nothing is counted as a duplicate."""
    descriptor = base._basic_descriptor(
        pins=[
            {"name": "VOUT", "layer": list(LI1_NET), "x": 2.5, "y": 0.1},
            {"name": "VDD", "layer": list(MET1_NET), "x": 0.1, "y": 2.2},
            {"name": "VDD", "layer": list(MET1_PIN), "x": 0.1, "y": 2.8},
        ]
    )
    report = _run(tmp_path, monkeypatch, descriptor=descriptor)

    assert [pin["name"] for pin in report["pins"]] == ["VDD", "VDD", "VOUT"]
    assert [pin["rects_um"] for pin in report["pins"]] == [
        [_PORT_RECT],
        [_PORT_RECT],
        [[2.0, 0.0, 3.0, 0.2]],
    ]
    assert report["pin_count"] == 3
    assert report["duplicate_shapes_dropped"] == 0
    lef_text = Path(report["output"]).read_text(encoding="utf-8")
    assert lef_text.count("  PIN VDD\n") == 1
    assert _shape_statements(lef_text) == {
        "PIN VDD PORT 1": [_PORT_LINE],
        "PIN VDD PORT 2": [_PORT_LINE],
        "PIN VOUT PORT 1": ["RECT 2.0000 0.0000 3.0000 0.2000 ;"],
        "OBS met1": ["RECT 1.0000 1.0000 4.0000 1.5000 ;"],
    }


def test_equal_obs_rect_on_two_layers_is_kept_on_both(tmp_path, monkeypatch):
    layout = base._basic_layout()
    top = layout.top_cell()
    shared = _box_um(1.0, 3.0, 2.0, 4.0)
    top.shapes(layout.layer(*MET1_NET)).insert(shared)
    top.shapes(layout.layer(*LI1_NET)).insert(shared)
    report = _run(tmp_path, monkeypatch, layout=layout)

    assert report["duplicate_shapes_dropped"] == 0
    assert report["obs"] == [
        {"layer": "li1", "shape_count": 1},
        {"layer": "met1", "shape_count": 2},
    ]
    assert report["obs_shape_count"] == 3
    line = "RECT 1.0000 3.0000 2.0000 4.0000 ;"
    assert _shape_statements(Path(report["output"]).read_text(encoding="utf-8")) == {
        "PIN VOUT PORT 1": ["RECT 2.0000 0.0000 3.0000 0.2000 ;"],
        "PIN VDD PORT 1": [_PORT_LINE],
        "OBS li1": [line],
        "OBS met1": ["RECT 1.0000 1.0000 4.0000 1.5000 ;", line],
    }


def test_no_duplicates_reports_zero(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch)

    assert report["duplicate_shapes_dropped"] == 0
    assert isinstance(report["duplicate_shapes_dropped"], int)
    assert report["obs_shape_count"] == sum(o["shape_count"] for o in report["obs"])
    assert all(
        len(pin["rects_um"]) == len(set(map(tuple, pin["rects_um"])))
        for pin in report["pins"]
    )


# --------------------------------------------------------------------------- #
# OBS statements that agree at the LEF output precision (library path)
# --------------------------------------------------------------------------- #


def test_obs_rects_that_agree_at_output_precision_are_written_once(
    tmp_path, monkeypatch
):
    """Two disjoint merged slivers in a fine-dbu layout (0.00001 um) whose
    coordinates differ in the database but not at the writer's four-decimal
    precision: both would serialise as the same ``RECT``."""
    layout = kdb.Layout()
    layout.dbu = 1e-5
    top = layout.create_cell("ANALOG_BLOCK")
    met1 = layout.layer(*MET1_NET)
    top.shapes(met1).insert(kdb.Box(100000, 200000, 100001, 300000))
    top.shapes(met1).insert(kdb.Box(100002, 200000, 100003, 300000))
    report = _run(
        tmp_path, monkeypatch, layout=layout, descriptor=base._basic_descriptor(pins=[])
    )

    assert report["obs"] == [{"layer": "met1", "shape_count": 1}]
    assert report["obs_shape_count"] == 1
    assert report["duplicate_shapes_dropped"] == 1
    lef_text = Path(report["output"]).read_text(encoding="utf-8")
    assert _shape_statements(lef_text) == {
        "OBS met1": ["RECT 1.0000 2.0000 1.0000 3.0000 ;"]
    }
    assert report["self_check"]["status"] == "pass"


# --------------------------------------------------------------------------- #
# emission/report boundary: the retained lists are what the writer emits
# --------------------------------------------------------------------------- #

_RECT = {"kind": "rect", "rect_um": [0.1, 0.2, 0.3, 0.4]}
_NEAR_RECT = {"kind": "rect", "rect_um": [0.10004, 0.2, 0.30004, 0.4]}
_POLYGON = {
    "kind": "polygon",
    "points_um": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
}
_NEAR_POLYGON = {
    "kind": "polygon",
    "points_um": [[0.0, 0.00004], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
}
_SAME_CORNERS_AS_POLYGON = {
    "kind": "polygon",
    "points_um": [[0.1, 0.2], [0.3, 0.2], [0.3, 0.4], [0.1, 0.4]],
}
_RECT_LINE = "RECT 0.1000 0.2000 0.3000 0.4000 ;"
_POLYGON_LINE = "POLYGON 0.0000 0.0000 1.0000 0.0000 1.0000 1.0000 0.0000 1.0000 ;"


def test_dedupe_emission_keeps_first_occurrence_per_port_and_layer(tmp_path):
    pins = [
        {
            "name": "A",
            "direction": "INOUT",
            "use": "SIGNAL",
            "lef_layer": "met1",
            "rects_um": [_PORT_RECT, _STRAP_RECT, _PORT_RECT, [0.0, 2.00004, 0.2, 3.0]],
            "rects_dbu": [
                (0, 2000, 200, 3000),
                (0, 2200, 500, 2800),
                (0, 2000, 200, 3000),
                (0, 2000, 200, 3000),
            ],
            "geometry_source": "drawn",
        },
        {
            "name": "B",
            "direction": "INOUT",
            "use": "SIGNAL",
            "lef_layer": "met1",
            "rects_um": [_PORT_RECT],
            "rects_dbu": [(0, 2000, 200, 3000)],
            "geometry_source": "drawn",
        },
    ]
    obs = [
        (
            "met1",
            [
                _RECT,
                _POLYGON,
                _RECT,
                _NEAR_POLYGON,
                _NEAR_RECT,
                _SAME_CORNERS_AS_POLYGON,
                _POLYGON,
            ],
        ),
        ("li1", [_RECT]),
    ]

    kept_pins, kept_obs, dropped = dedupe_emission(pins, obs)

    # PIN A: 2 repeated statements; OBS met1: 4 (a kind is part of the
    # identity, so the same corners as a POLYGON are kept).
    assert dropped == 6
    assert kept_pins[0] == {
        **pins[0],
        "rects_um": [_PORT_RECT, _STRAP_RECT],
        "rects_dbu": [
            (0, 2000, 200, 3000),
            (0, 2200, 500, 2800),
        ],
    }
    # An equal rectangle on another pin is that pin's own statement.
    assert kept_pins[1] == pins[1]
    assert kept_obs == [
        ("met1", [_RECT, _POLYGON, _SAME_CORNERS_AS_POLYGON]),
        ("li1", [_RECT]),
    ]
    # The caller's lists are left alone.
    assert len(pins[0]["rects_um"]) == 4 and len(obs[0][1]) == 7

    # What the boundary retained is exactly what the writer emits.
    statements = _written_statements(
        tmp_path, pin_groups=[[pin] for pin in kept_pins], obs=kept_obs
    )
    assert statements == {
        "PIN A PORT 1": [_PORT_LINE, _STRAP_LINE],
        "PIN B PORT 1": [_PORT_LINE],
        "OBS met1": [
            _RECT_LINE,
            _POLYGON_LINE,
            "POLYGON 0.1000 0.2000 0.3000 0.2000 0.3000 0.4000 0.1000 0.4000 ;",
        ],
        "OBS li1": [_RECT_LINE],
    }
    assert {context: len(lines) for context, lines in statements.items()} == {
        "PIN A PORT 1": len(kept_pins[0]["rects_um"]),
        "PIN B PORT 1": len(kept_pins[1]["rects_um"]),
        **{f"OBS {layer}": len(shapes) for layer, shapes in kept_obs},
    }


def test_dedupe_emission_without_repeats_changes_nothing():
    pins = [
        {
            "name": "A",
            "rects_um": [_PORT_RECT],
            "rects_dbu": [(0, 2000, 200, 3000)],
            "geometry_source": "drawn",
        }
    ]
    obs = [("met1", [_RECT, _POLYGON])]

    kept_pins, kept_obs, dropped = dedupe_emission(pins, obs)

    assert dropped == 0
    assert kept_pins == pins
    assert kept_obs == obs
