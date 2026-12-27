"""The chip-assembly design note's embedded JSON Schemas are a contract, so
they are checked, not just read (docs/design/chip-assembly.md, issue #11382).

Every fenced json block in the note must parse, the three input-document
schemas must be valid Draft 2020-12, and the note's claims about what each
document refuses must hold against the schemas themselves: a request that
carries slot geometry, a die file that stores a derived pin count, an I/O
library description that carries die geometry, a curated current or an ESD
rating without a citation, and a pad-bearing cell without a pad terminal.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_NOTE = REPO_ROOT / "docs" / "design" / "chip-assembly.md"

_FENCE = re.compile(r"```json\n(.*?)```", re.S)


def _json_blocks() -> list[dict]:
    return [json.loads(m.group(1)) for m in _FENCE.finditer(DESIGN_NOTE.read_text())]


def _schemas() -> dict[str, dict]:
    return {b["title"]: b for b in _json_blocks() if "$schema" in b}


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    duplicated = sorted({k for k in keys if keys.count(k) > 1})
    assert not duplicated, f"duplicate keys in a design-note JSON block: {duplicated}"
    return dict(pairs)


def _hash() -> str:
    return "sha256:" + "0" * 64


def _die() -> dict:
    return {
        "schema": "klt.chip.die/1",
        "name": "mini",
        "outline_um": [0, 0, 1000, 1000],
        "grid_um": 0.005,
        "pad_slots": [
            {"name": "S01", "side": "S", "center_um": [355.0, 37.5]},
            {"name": "W01", "side": "W", "center_um": [37.5, 400.0]},
        ],
        "corner_slots": [{"name": "SW", "origin_um": [0, 0], "orientation": "N"}],
        "block_slots": [
            {
                "name": "A",
                "outline_um": [355, 355, 645, 645],
                "pad_slots": ["S01", "W01"],
                "blockages_um": [[355, 355, 360, 645]],
            }
        ],
    }


def _io_library() -> dict:
    return {
        "schema": "klt.io_library/1",
        "name": "gf180mcu_fd_io",
        "pdk": {"variant": "gf180mcuD"},
        "source": {"kind": "pdk_library", "library": "gf180mcu_fd_io"},
        "rail_roles": {
            "DVDD": "power",
            "DVSS": "ground",
            "VDD": "power",
            "VSS": "ground",
        },
        "pad_label": [81, 10],
        "core_label": [36, 10],
        "unused_cell": "gf180mcu_fd_io__asig_5p0",
        "filler_policy": {
            "order": [
                "gf180mcu_fd_io__fill10",
                "gf180mcu_fd_io__fill5",
                "gf180mcu_fd_io__fill1",
                "gf180mcu_fd_io__fillnc",
            ]
        },
        "cells": [
            {
                "name": "gf180mcu_fd_io__bi_24t",
                "role": "signal_bidir",
                "pad_terminal": "PAD",
                "core_terminals": ["A", "Y", "CS", "SL", "IE", "OE", "PU", "PD"],
                "pad_current": {
                    "value": 24.0,
                    "source": "liberty",
                    "corner": "tt_025C_3v30",
                },
                "esd": {
                    "structures": ["comp018green_esd_cdm", "pmos_6p0_esd"],
                    "rating": None,
                },
            },
            {
                "name": "gf180mcu_fd_io__asig_5p0",
                "role": "analog",
                "pad_terminal": "ASIG5V",
                "core_terminals": ["ASIG5V"],
                "esd": {"structures": ["comp018green_esd_hbm"]},
            },
            {
                "name": "gf180mcu_fd_io__dvdd",
                "role": "power",
                "pad_terminal": "DVDD",
                "feeds": "DVDD",
                "esd": {"structures": ["comp018green_esd_clamp_v5p0_DVDD"]},
            },
            {
                "name": "gf180mcu_fd_io__brk5",
                "role": "breaker",
                "breaks": ["DVDD", "DVSS", "VDD"],
                "keeps": ["VSS"],
            },
        ],
    }


def _request() -> dict:
    return {
        "schema": "klt.chip.request/1",
        "name": "two_block_demo",
        "pdk": {"variant": "gf180mcuD"},
        "die": {"path": "dies/mini.json", "content_hash": _hash()},
        "io_library": {"path": "io/gf180mcu_fd_io.json", "content_hash": _hash()},
        "power_domains": [
            {
                "name": "core",
                "supplies": [
                    {"rail": "VDD", "net": "VDD", "fed_by": "DVDD"},
                    {"rail": "VSS", "net": "VSS", "fed_by": "DVSS"},
                ],
                "pads": [
                    {"slot": "W01", "cell": "gf180mcu_fd_io__dvdd", "rail": "DVDD"}
                ],
            }
        ],
        "blocks": [
            {
                "id": "bandgap",
                "slot": "A",
                "domain": "core",
                "layout": {"path": "bandgap_top.gds", "content_hash": _hash()},
                "top": "bandgap_top",
                "socket": {"path": "bandgap_top.socket.json"},
                "reference": {"path": "bandgap_top.ref.spice", "top": "BANDGAP_TOP"},
                "supplies": {"vdd": "VDD", "vss": "VSS"},
            }
        ],
        "pads": [
            {
                "slot": "S01",
                "io_type": "analog",
                "connects": {"block": "bandgap", "pin": "vref"},
                "current": {"value_ma": 0, "citation": "voltage reference"},
            }
        ],
    }


def _validator(title: str):
    jsonschema = pytest.importorskip("jsonschema")
    return jsonschema.Draft202012Validator(_schemas()[title])


def _error_paths(title: str, instance: dict) -> set[str]:
    return {
        "/".join(str(p) for p in error.path)
        for error in _validator(title).iter_errors(instance)
    }


def test_every_json_block_parses_without_duplicate_keys():
    blocks = [
        json.loads(m.group(1), object_pairs_hook=_no_duplicate_keys)
        for m in _FENCE.finditer(DESIGN_NOTE.read_text())
    ]
    assert len(blocks) == 4
    assert sorted(_schemas()) == [
        "klt I/O library description",
        "klt chip die description",
        "klt chip request",
    ]


def test_embedded_schemas_are_valid_draft_2020_12():
    jsonschema = pytest.importorskip("jsonschema")
    for title, schema in _schemas().items():
        jsonschema.Draft202012Validator.check_schema(schema)
        assert schema["additionalProperties"] is False, title


@pytest.mark.parametrize(
    "make, title",
    [
        (_die, "klt chip die description"),
        (_io_library, "klt I/O library description"),
        (_request, "klt chip request"),
    ],
)
def test_minimal_documents_validate(make, title):
    assert _error_paths(title, make()) == set()


def test_die_file_refuses_a_stored_pin_count():
    die = _die()
    die["pin_count"] = [2]
    assert _error_paths("klt chip die description", die) == {""}


def test_request_refuses_every_geometry_key():
    title = "klt chip request"
    for mutate in (
        lambda r: r.__setitem__("die_size_um", [0, 0, 2935, 2935]),
        lambda r: r["pads"][0].__setitem__("x", 355.0),
        lambda r: r["blocks"][0].__setitem__("origin_um", [350, 1475]),
        lambda r: r["blocks"][0].__setitem__("size_um", [605, 495]),
    ):
        request = _request()
        mutate(request)
        assert _error_paths(title, request), "geometry slipped into the request"
    assert _error_paths(title, _request()) == set()


def test_io_library_refuses_die_geometry():
    library = _io_library()
    library["die_outline_um"] = [0, 0, 2935, 2935]
    assert _error_paths("klt I/O library description", library) == {""}


@pytest.mark.parametrize(
    "strip",
    [lambda c: c.__setitem__("pad_terminal", "PAD"), lambda c: c.pop("pad_terminal")],
    ids=["keeps", "drops"],
)
def test_pad_bearing_roles_need_a_pad_terminal(strip):
    library = _io_library()
    cell = library["cells"][2]
    cell["role"] = "signal_out"
    strip(cell)
    errors = _error_paths("klt I/O library description", library)
    assert errors == (set() if "pad_terminal" in cell else {"cells/2"})


def test_curated_facts_need_a_citation():
    title = "klt I/O library description"
    library = _io_library()
    library["cells"][0]["pad_current"] = {"value": 24.0, "source": "curated"}
    assert _error_paths(title, library) == {"cells/0/pad_current"}
    library = _io_library()
    library["cells"][0]["esd"]["rating"] = {"model": "HBM", "kv": 2.0}
    assert _error_paths(title, library) == {"cells/0/esd/rating"}
    library = _io_library()
    library["cells"][0]["esd"]["rating"] = {
        "model": "HBM",
        "kv": 2.0,
        "citation": "DRM table",
    }
    assert _error_paths(title, library) == set()


def test_power_pads_live_in_power_domains_not_pads():
    request = _request()
    request["pads"][0]["io_type"] = "power"
    assert _error_paths("klt chip request", request) == {"pads/0/io_type"}
    request = _request()
    request["pads"][0]["current"] = {"value_ma": 1}
    assert _error_paths("klt chip request", request) == {"pads/0/current"}


def test_design_note_names_the_pinned_reuse_and_the_two_blocks():
    text = DESIGN_NOTE.read_text()
    for needle in (
        "klt chip <check|ring|interface|assemble|signoff|run>",
        "klt.chip.die/1",
        "klt.io_library/1",
        "klt.chip.request/1",
        "place_and_route_gds_merge.read_routed_def",
        "layout.abstract_cells",
        "chip.lvs.missing_port",
        "`gf180-bandgap`",
        "`gf180-temp-por`",
        "`gf180-io-ring`",
    ):
        assert needle in text, needle
    roadmap = (REPO_ROOT / "ROADMAP.md").read_text()
    later, _, not_planned = roadmap.partition("## Not planned")
    assert "Chip assembly" in later and "docs/design/chip-assembly.md" in later
    assert "chip assembly" not in not_planned.lower()
