"""The die and request documents and the ``klt chip ring`` CLI contract
(issue #11568), none of which needs a PDK install.

Also the committed Chipathon 2026 die example: its pad centres and corner
placements against the YosysHQ ``padring`` DEF they were taken from
(``tests/data/chip/padring_chipathon2026_2935.def``), and its alternative
block slots.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from helpers.chip_ring_fixtures import die, request, ring_library, write_documents
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.chip_assign import assign
from klayout_tools.chip_die import load_die
from klayout_tools.chip_model import ChipError
from klayout_tools.chip_request import geometry_findings, validate_request
from klayout_tools.cli import main

REPO_ROOT = Path(__file__).resolve().parent.parent
DIE_FILE = REPO_ROOT / "examples" / "chip" / "dies" / "chipathon2026_2935.json"
REQUEST_FILE = REPO_ROOT / "examples" / "chip" / "eh_ring.json"
PADRING_DEF = REPO_ROOT / "tests" / "data" / "chip" / "padring_chipathon2026_2935.def"
SCHEMAS = REPO_ROOT / "docs" / "schemas"


def _load(path: Path) -> dict:
    return json.loads(path.read_text())


def _schema_errors(name: str, document: dict) -> list:
    jsonschema = pytest.importorskip("jsonschema")
    schema = _load(SCHEMAS / name)
    jsonschema.Draft202012Validator.check_schema(schema)
    return list(jsonschema.Draft202012Validator(schema).iter_errors(document))


@pytest.mark.parametrize("make", [die, lambda: _load(DIE_FILE)])
def test_die_documents_satisfy_the_published_schema_and_the_loader(make):
    assert _schema_errors("chip-die.schema.json", make()) == []
    assert load_die(make())[1] == []


@pytest.mark.parametrize("make", [lambda: request("/pdk"), lambda: _load(REQUEST_FILE)])
def test_requests_satisfy_the_published_schema_and_the_loader(make):
    assert _schema_errors("chip-request.schema.json", make()) == []
    assert validate_request(make()) and geometry_findings(make()) == []


@pytest.mark.parametrize(
    ("change", "path"),
    [
        (lambda d: d.update(die_size_um=[1000, 1000]), "die_size_um"),
        (lambda d: d["pads"][0].update(x=12.5), "pads[0].x"),
        (lambda d: d["blocks"][0].update(origin_um=[0, 0]), "blocks[0].origin_um"),
        (lambda d: d["blocks"][0].update(size_um=[5, 5]), "blocks[0].size_um"),
        (
            lambda d: d["power_domains"][0]["pads"][0].update(center=[1, 2]),
            "power_domains[0].pads[0].center",
        ),
    ],
)
def test_a_request_cannot_carry_geometry(change, path):
    document = request("/pdk")
    change(document)
    findings = geometry_findings(document)
    assert [f["code"] for f in findings] == ["chip.request_geometry_not_allowed"]
    assert f"'{path}'" in findings[0]["message"]
    assert _schema_errors("chip-request.schema.json", document)


def test_block_pin_names_and_the_block_gap_are_not_geometry():
    document = request("/pdk")
    document["minimum_block_gap_um"] = 12
    document["blocks"][0]["supplies"] = {"x": "vdd", "origin": "vss"}
    document["pads"][0]["cell_overrides"] = {"OE": "1"}
    assert geometry_findings(document) == []


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.pop("die"),
        lambda d: d.update(schema="klt.chip.request/2"),
        lambda d: d.update(extra=1),
        lambda d: d.update(name="has space"),
        lambda d: d.update(minimum_block_gap_um=-1),
        lambda d: d.update(power_domains=[]),
        lambda d: d["pads"][0].update(io_type="power"),
        lambda d: d["pads"][0].update(net="a.b"),
        lambda d: d["blocks"][0].update(supplies={}),
        lambda d: d["blocks"][0].update(
            layout={"path": "a.gds", "content_hash": "sha256:" + "0" * 64}
        ),
    ],
)
def test_an_invalid_request_is_an_error_and_fails_the_schema_too(change):
    document = request("/pdk")
    change(document)
    with pytest.raises(ChipError):
        validate_request(document)
    assert _schema_errors("chip-request.schema.json", document)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda d: d["pad_slots"][0].update(center_um=[402.501, 32]),
            "not a multiple of grid_um",
        ),
        (lambda d: d.update(pin_count=4), "unknown field"),
        (lambda d: d["block_slots"][0].update(pin_count=4), "unknown field"),
        (lambda d: d["corner_slots"][0].update(orientation="R90"), "expected one of"),
        (lambda d: d.update(grid_um=0), "must be positive"),
    ],
)
def test_an_invalid_die_is_an_error(change, message):
    document = die()
    change(document)
    with pytest.raises(ChipError, match=message):
        load_die(document)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda d: d["pad_slots"][0].update(center_um=[2000, 32]),
            "lies outside the die outline",
        ),
        (
            lambda d: d["block_slots"][0].update(outline_um=[0, 0, 990, 100]),
            "lies outside the die outline",
        ),
        (lambda d: d["block_slots"][0]["pad_slots"].append("Q1"), "which the die"),
        (lambda d: d["block_slots"][0]["pad_slots"].append("W01"), "twice"),
        (lambda d: d["pad_slots"][1].update(name="S01"), "used twice"),
    ],
)
def test_a_die_that_contradicts_itself_is_a_finding(change, message):
    document = die()
    change(document)
    findings = load_die(document)[1]
    assert findings and {f["code"] for f in findings} == {"chip.die_inconsistent"}
    assert any(message in f["message"] for f in findings)


def _padring_components() -> dict[str, tuple[float, float, str]]:
    found = re.findall(
        r"-\s+(\S+)\s+\S+\s*\n\s*\+ PLACED \( (\d+) (\d+) \)\s+(\S+) ;",
        PADRING_DEF.read_text(),
    )
    # The oracle's database unit is 0.01 um.
    return {
        name: (int(x) / 100, int(y) / 100, orientation)
        for name, x, y, orientation in found
        if not name.startswith("FILLER")
    }


def test_the_chipathon_die_file_matches_the_padring_run():
    """Pad centre: the bond landing centre (37.5, 32) of the 75 x 350 um cell
    under ``padring``'s placement and orientation."""
    turned = {
        "N": (37.5, 32.0),
        "S": (37.5, 318.0),
        "E": (32.0, 37.5),
        "W": (318.0, 37.5),
    }
    oracle = _padring_components()
    document = _load(DIE_FILE)
    assert len(document["pad_slots"]) == 88 and len(document["block_slots"]) == 18
    for slot in document["pad_slots"]:
        x, y, orientation = oracle[slot["name"]]
        dx, dy = turned[orientation]
        assert slot["center_um"] == pytest.approx([x + dx, y + dy], abs=0.005)
    for corner in document["corner_slots"]:
        x, y, orientation = oracle[corner["name"]]
        assert (corner["origin_um"], corner["orientation"]) == ([x, y], orientation)


@pytest.mark.parametrize(
    ("slots", "codes"),
    [
        (("EH",), []),
        (("CH",), []),
        (("EH", "CH"), ["chip.pad_double_assigned"] * 5 + ["chip.block_overlap"]),
    ],
)
def test_chipathon_slot_alternatives(slots, codes):
    """EH and CH share W12-W16 and overlap: either passes, both fail."""
    chip_die, problems = load_die(_load(DIE_FILE))
    assert problems == []
    document = _load(REQUEST_FILE)
    document["blocks"] = [
        {**document["blocks"][0], "id": slot.lower(), "slot": slot} for slot in slots
    ]
    document["pads"] = []
    document["power_domains"][0]["pads"] = []
    library = {"name": "none", "cells": [], "rail_roles": {}, "unused_cell": None}
    findings = assign(chip_die, validate_request(document), library).findings
    # Past the slot selection the empty library has no unused cell.
    found = [f["code"] for f in findings if f["code"] != "chip.unused_cell_invalid"]
    assert found == codes


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


@pytest.fixture()
def documents(tmp_path, pdk_isolation):
    root, library, _ = ring_library(tmp_path / "pdk_install")

    def write(die_doc=None, request_doc=None) -> Path:
        return write_documents(
            tmp_path / "work", library, die_doc or die(), request_doc or request(root)
        )

    write.root = root
    return write


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    code = main(["chip", "ring", *argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_pass_writes_ring_json_identical_to_stdout(documents, tmp_path, capsys):
    out = tmp_path / "out"
    code, stdout, _ = _run(capsys, str(documents()), "-o", str(out), "--format", "json")
    assert code == 0
    report = json.loads(stdout)
    assert report["status"] == "pass"
    assert (out / "ring.json").read_text() == stdout


def test_cli_text_output_and_default_directory(
    documents, tmp_path, capsys, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    code, stdout, _ = _run(capsys, str(documents()))
    assert code == 0 and (tmp_path / "out" / "ring.json").is_file()
    assert "status: pass" in stdout
    assert "ring: 12 pads, 4 corners, 30 fillers, 2 breaks" in stdout
    assert "wrote def: mini_chip.def" in stdout


def test_cli_findings_exit_3(documents, tmp_path, capsys):
    document = request(documents.root)
    del document["power_domains"][0]["pads"][1]
    path = documents(request_doc=document)
    code, stdout, _ = _run(capsys, str(path), "-o", str(tmp_path / "out"))
    assert code == 3
    assert "ERROR chip.domain_missing_ground" in stdout


def test_geometry_is_refused_before_any_file_is_opened(tmp_path, capsys):
    document = request("/nowhere")
    document["die"] = {"path": "missing.json"}
    document["die_size_um"] = [1, 1]
    path = tmp_path / "request.json"
    path.write_text(json.dumps(document))
    code, stdout, _ = _run(
        capsys, str(path), "-o", str(tmp_path / "out"), "--format", "json"
    )
    report = json.loads(stdout)
    assert code == 3
    assert [f["code"] for f in report["findings"]] == [
        "chip.request_geometry_not_allowed"
    ]
    assert [e["role"] for e in report["inputs"]] == ["request"]


@pytest.mark.parametrize("key", ["die", "io_library"])
def test_a_pinned_document_that_changed_fails(documents, tmp_path, capsys, key):
    document = request(documents.root)
    document[key]["content_hash"] = "sha256:" + "0" * 64
    path = documents(request_doc=document)
    code, stdout, _ = _run(
        capsys, str(path), "-o", str(tmp_path / "out"), "--format", "json"
    )
    assert code == 3
    assert [f["code"] for f in json.loads(stdout)["findings"]] == [
        "chip.input_hash_mismatch"
    ]
    assert not (tmp_path / "out" / "mini_chip_padring.gds").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["die"].update(path="nope.json"), "file not found"),
        (lambda d: d["io_library"].update(path="nope.json"), "nope.json"),
        (lambda d: d.update(unknown=True), "unknown field"),
    ],
)
def test_cli_application_errors_exit_1(documents, tmp_path, capsys, change, message):
    document = request(documents.root)
    change(document)
    path = documents(request_doc=document)
    code, stdout, stderr = _run(
        capsys, str(path), "-o", str(tmp_path / "out"), "--format", "json"
    )
    assert code == 1 and stdout == ""
    assert message in json.loads(stderr)["error"]["message"]


def test_an_output_that_is_an_input_is_refused(documents, capsys):
    path = documents()
    die_path = path.parent / "mini_chip.def"
    die_path.write_text(json.dumps(die()))
    document = copy.deepcopy(json.loads(path.read_text()))
    document["die"] = {"path": die_path.name}
    path.write_text(json.dumps(document))
    before = die_path.read_bytes()
    code, _, stderr = _run(capsys, str(path), "-o", str(path.parent))
    assert code == 1 and "refusing to write" in stderr
    assert die_path.read_bytes() == before
