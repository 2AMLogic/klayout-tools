"""The load-time rules of a split bond pad (``bond_landing.companion``, issue
#12385): selecting the edge access, the companion's opening and conductor, and
the description errors. The ring-stage behaviour is
``tests/test_chip_ring_split_pad.py``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.chip_split_pad_fixtures import (
    CENTRE_UM,
    LANDING_UM,
    STRIP,
    companion_block,
    split_library,
    write_companion,
)
from helpers.io_library_fixtures import codes
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.chip_check import check_io_library
from klayout_tools.io_library import (
    IoLibraryError,
    load_io_library,
    validate_io_library,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

REPO_ROOT = Path(__file__).resolve().parent.parent
PAD_NAMES = ["mini__pad", "mini__pwr", "mini__gnd"]
_STRIP_RECT = "RECT 5 0 70 3 ;"


@pytest.fixture()
def split(tmp_path):
    _, library, parts = split_library(tmp_path / "pdk_install")
    return library, parts


def _load(library: dict, base: Path = REPO_ROOT) -> dict:
    return load_io_library(library, base_dir=str(base))


def _cells(result: dict) -> dict[str, dict]:
    return {cell["name"]: cell for cell in result["io_library"]["cells"]}


def _named(result: dict) -> list[str]:
    return [f["subjects"][0]["name"] for f in result["findings"]]


def _edit_lef(parts: dict, name: str, old: str, new: str) -> None:
    path = parts["lib"] / "lef" / f"{name}.lef"
    text = path.read_text()
    assert text.count(old) == 1
    path.write_text(text.replace(old, new))


def test_check_selects_the_edge_access_and_lands_on_the_companion(split, tmp_path):
    library, parts = split
    # a relative gds_path resolves against the description's directory
    work = tmp_path / "work"
    work.mkdir()
    shutil.copy(parts["companion"], work / "bondpad.gds")
    library["bond_landing"]["companion"]["gds_path"] = "bondpad.gds"
    (work / "library.json").write_text(json.dumps(library))

    report = check_io_library(str(work / "library.json"))
    assert report["findings"] == [] and report["status"] == "pass"
    loaded = report["stage_result"]["io_library"]
    assert loaded["bond_landing"]["companion"]["gds_path"] == "bondpad.gds"
    cells = {cell["name"]: cell for cell in loaded["cells"]}
    for name in PAD_NAMES:
        # each pin has a second Metal5 rectangle; only the strip is on the edge
        cell = cells[name]
        assert cell["edge_access_um"] == list(STRIP), name
        assert cell["bond_landing_um"] == LANDING_UM, name
        assert cell["bond_center_um"] == CENTRE_UM, name
        assert cell["bond_layer"] == "Metal5"
        assert cell["bond_companion"] == {
            "cell": "bondpad",
            "position_um": CENTRE_UM,
            "opening_um": LANDING_UM,
            "extent_um": [7.5, -60.0, 67.5, 0.0],
            "min_contact_um": 3.0,
        }, name
    assert "edge_access_um" not in cells["mini__fill"]
    assert [e["name"] for e in report["inputs"] if e["role"] == "companion_gds"] == [
        "bondpad.gds"
    ]


def test_a_companion_outside_the_repo_is_reported_by_file_name(split):
    library, parts = split
    result = _load(library)
    block = result["io_library"]["bond_landing"]["companion"]
    assert block["gds_path"] == "bondpad.gds"
    assert result["companions"] == {"bondpad": str(parts["companion"])}
    assert str(parts["companion"]) in result["input_paths"]


def test_the_rule_without_a_companion_is_ambiguous_on_the_same_library(split):
    library, _ = split
    del library["bond_landing"]["companion"]
    result = _load(library)
    assert set(codes(result)) == {"chip.pad_access_ambiguous"}
    assert "matches 2 rectangles" in result["findings"][0]["message"]


@pytest.mark.parametrize(
    ("replacement", "count"),
    [
        (f"{_STRIP_RECT} RECT 0 0 4 4 ;", 2),
        ("RECT 5 0.5 70 3.5 ;", 0),
    ],
    ids=["two-on-the-edge", "none-on-the-edge"],
)
def test_the_edge_access_must_be_exactly_one(split, replacement, count):
    library, parts = split
    _edit_lef(parts, "mini__pad", _STRIP_RECT, replacement)
    result = _load(library)
    assert codes(result) == ["chip.pad_access_ambiguous"]
    message = result["findings"][0]["message"]
    assert f"matches {count} rectangles on the outer edge" in message
    assert "bond_landing_um" not in _cells(result)["mini__pad"]


_SQUARE_40 = [(-20, -20), (20, -20), (20, 20), (-20, 20)]
_L_SHAPE = [(-25, -25), (25, -25), (25, -15), (-15, -15), (-15, 25), (-25, 25)]


@pytest.mark.parametrize(
    ("changes", "code", "words"),
    [
        ({"opening": []}, "chip.bond_opening_missing", "has 0 openings on 37/0"),
        ({"opening": _SQUARE_40}, "chip.bond_opening_undersized", "40 x 40 um"),
        ({"opening": _L_SHAPE}, "chip.bond_opening_undersized", "not a pad opening"),
        (
            {"metal": (40.0, 60.0)},
            "chip.bond_seam_open",
            "does not cover the opening",
        ),
    ],
    ids=["missing", "undersized", "l-shaped", "uncovered"],
)
def test_a_bad_opening_is_a_finding_naming_each_cell(split, changes, code, words):
    library, parts = split
    write_companion(parts["companion"], **changes)
    result = _load(library)
    assert codes(result) == [code] * 3
    assert _named(result) == PAD_NAMES
    assert words in result["findings"][0]["message"]
    assert result["findings"][0]["subjects"][1] == {"kind": "cell", "name": "bondpad"}
    row = next(r for r in result["checks"] if r["name"] == "pad_access")
    assert row["status"] == "fail" and row["finding_count"] == 3


def test_an_octagonal_opening_lands_on_its_inscribed_square(split):
    library, parts = split
    a, b = 25.0, 10.355
    octagon = [
        (-a, -b), (-b, -a), (b, -a), (a, -b),
        (a, b), (b, a), (-b, a), (-a, b),
    ]  # fmt: skip
    write_companion(parts["companion"], opening=octagon)
    result = _load(library)
    assert result["findings"] == []
    cell = _cells(result)["mini__pad"]
    assert cell["bond_companion"]["opening_um"] == LANDING_UM
    assert cell["bond_center_um"] == CENTRE_UM
    x0, y0, x1, y1 = cell["bond_landing_um"]
    assert (x1 - x0, y1 - y0) == pytest.approx((35.355, 35.355), abs=0.005)
    assert ((x0 + x1) / 2, (y0 + y1) / 2) == pytest.approx(tuple(CENTRE_UM))


@pytest.mark.parametrize("outset", [27.0, 30.0], ids=["overlaps", "abuts"])
def test_a_companion_may_abut_or_overlap_the_access(split, outset):
    library, _ = split
    library["bond_landing"]["companion"]["outset_um"] = outset
    assert _load(library)["findings"] == []


@pytest.mark.parametrize(
    ("outset", "expected", "words"),
    [
        (40.0, ["chip.bond_seam_open"], "does not overlap or abut"),
        (20.0, ["chip.bond_pad_misplaced"] * 2, "inside the cell"),
    ],
    ids=["gap", "intrudes"],
)
def test_a_wrong_outset_is_a_finding(split, outset, expected, words):
    library, _ = split
    library["bond_landing"]["companion"]["outset_um"] = outset
    result = _load(library)
    assert codes(result) == expected * 3
    assert words in result["findings"][0]["message"]


def test_an_opening_that_cannot_be_centred_on_the_grid(split):
    library, parts = split
    _edit_lef(parts, "mini__pad", _STRIP_RECT, "RECT 5 0 70.001 3 ;")
    result = _load(library)
    assert codes(result) == ["chip.bond_pad_misplaced"]
    assert "database grid" in result["findings"][0]["message"]


def test_a_landing_layer_the_stackup_does_not_name(split):
    library, parts = split
    _edit_lef(
        parts,
        "mini__pad",
        f"LAYER Metal5 ;\n      {_STRIP_RECT}",
        f"LAYER Bogus ;\n      {_STRIP_RECT}",
    )
    library["cells"][0]["bond_landing"] = {
        **library["bond_landing"],
        "layer": "Bogus",
    }
    result = _load(library)
    assert codes(result) == ["chip.bond_seam_open"]
    assert "not a PDK conductor" in result["findings"][0]["message"]


def test_a_missing_companion_cell_is_a_finding(split):
    library, _ = split
    library["bond_landing"]["companion"]["cell"] = "nope"
    result = _load(library)
    assert codes(result) == ["chip.cell_gds_missing"] * 3
    assert "is not a cell of bondpad.gds" in result["findings"][0]["message"]


def test_what_stops_the_load(split, tmp_path):
    library, parts = split
    block = library["bond_landing"]["companion"]

    block["gds_path"] = str(tmp_path / "absent.gds")
    with pytest.raises(IoLibraryError, match="companion gds_path: file not found"):
        _load(library)

    clash = write_companion(tmp_path / "clash.gds", cell="mini__fill")
    library["bond_landing"]["companion"] = companion_block(clash, cell="mini__fill")
    with pytest.raises(IoLibraryError, match="different cell of the library stream"):
        _load(library)

    library["bond_landing"]["companion"] = companion_block(parts["companion"])
    other = write_companion(tmp_path / "other.gds")
    library["cells"][0]["bond_landing"] = {
        **library["bond_landing"],
        "companion": companion_block(other),
    }
    with pytest.raises(IoLibraryError, match="is named in both"):
        _load(library)


def test_a_companion_needs_the_conductor_model(split):
    library, parts = split
    stream = parts["lib"] / "gds" / "mini_io.gds"
    for cell in library["cells"]:
        for key in ("feeds", "joins", "keeps", "breaks", "pad_current"):
            cell.pop(key, None)
    library["cells"] = library["cells"][:1]
    library["source"] = {"kind": "stream", "gds_path": str(stream)}
    del library["pdk"]
    with pytest.raises(IoLibraryError, match="split pad's 'companion'"):
        _load(library)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda c: c.pop("outset_um"), "outset_um' must be a number"),
        (lambda c: c.update(outset_um=0), "outset_um' must be a number"),
        (lambda c: c.update(min_opening_um=-1), "min_opening_um' must be"),
        (lambda c: c.update(cell=""), "cell' must be a non-empty string"),
        (lambda c: c.pop("gds_path"), "gds_path' must be a non-empty string"),
        (lambda c: c.update(opening_layer=[37]), "opening_layer' must be"),
        (lambda c: c.update(extra=1), "unknown key"),
    ],
)
def test_the_companion_block_is_validated_and_schema_checked(split, mutate, message):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(
        (REPO_ROOT / "docs" / "schemas" / "io-library.schema.json").read_text()
    )
    validator = jsonschema.Draft202012Validator(schema)
    library, _ = split
    assert list(validator.iter_errors(library)) == []
    normalised = validate_io_library(library)
    assert validate_io_library(normalised)["bond_landing"] == library["bond_landing"]

    mutate(library["bond_landing"]["companion"])
    assert list(validator.iter_errors(library))
    with pytest.raises(IoLibraryError, match=message):
        validate_io_library(library)
