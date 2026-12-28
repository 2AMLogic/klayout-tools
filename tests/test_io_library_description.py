"""The ``klt.io_library/1`` description against its published schema, the
hand validator's refusals and the Liberty helpers (issue #11567). Needs no
PDK: the shipped ``data/io_libraries/gf180mcu_fd_io.json`` against
``docs/schemas/io-library.schema.json`` and the design note's embedded copy
of it, then each refusal. The loader itself is tested on a fabricated install
by ``tests/test_io_library.py`` and ``tests/test_io_library_sources.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.io_library_fixtures import liberty_text
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import io_library
from klayout_tools.io_library import IoLibraryError

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA = REPO_ROOT / "docs" / "schemas" / "io-library.schema.json"
SHIPPED = REPO_ROOT / "data" / "io_libraries" / "gf180mcu_fd_io.json"
DESIGN_NOTE = REPO_ROOT / "docs" / "design" / "chip-assembly.md"

# --------------------------------------------------------------------------- #
# no PDK needed
# --------------------------------------------------------------------------- #


def _design_note_schema() -> dict:
    blocks = [
        json.loads(m.group(1))
        for m in re.finditer(r"```json\n(.*?)```", DESIGN_NOTE.read_text(), re.S)
    ]
    return next(b for b in blocks if b.get("title") == "klt I/O library description")


def test_shipped_schema_is_the_design_note_copy_plus_a_description():
    jsonschema = pytest.importorskip("jsonschema")
    shipped = json.loads(SCHEMA.read_text())
    jsonschema.Draft202012Validator.check_schema(shipped)
    note = _design_note_schema()
    for key in (
        "$schema",
        "$id",
        "title",
        "type",
        "additionalProperties",
        "required",
        "properties",
        "$defs",
    ):
        assert shipped[key] == note[key], key
    assert "docs/cli/chip.md" in shipped["description"]


def test_shipped_description_validates_against_the_schema_and_the_validator():
    jsonschema = pytest.importorskip("jsonschema")
    data = json.loads(SHIPPED.read_text())
    jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text())).validate(data)
    assert io_library.validate_io_library(data)["name"] == "gf180mcu_fd_io"


def test_shipped_description_is_the_filled_in_table_of_section_5():
    cells = {c["name"]: c for c in json.loads(SHIPPED.read_text())["cells"]}
    assert len(cells) == 14
    assert cells["gf180mcu_fd_io__bi_24t"]["pad_current"] == {
        "value": 24,
        "source": "liberty",
        "corner": "tt_025C_3v30",
    }
    assert cells["gf180mcu_fd_io__bi_t"]["pad_current"]["value"] == 16
    for name in ("asig_5p0", "dvdd", "dvss", "in_c", "in_s"):
        assert "pad_current" not in cells[f"gf180mcu_fd_io__{name}"], name
    assert cells["gf180mcu_fd_io__dvdd"]["joins"] == ["DVDD", "VDD"]
    assert cells["gf180mcu_fd_io__dvss"]["joins"] == ["DVSS", "VSS"]
    assert cells["gf180mcu_fd_io__cor"]["esd"]["structures"] == [
        "ESD_CLAMP_COR",
        "comp018green_esd_clamp_v5p0_1",
        "comp018green_esd_clamp_v5p0_2",
        "comp018green_esd_rc_v5p0",
        "comp018green_esd_rc_v5p0_1",
    ]
    assert all(
        cells[f"gf180mcu_fd_io__{n}"]["esd"]["structures"] == []
        for n in ("fill10", "fill5", "fill1", "fillnc", "brk2", "brk5")
    )
    assert cells["gf180mcu_fd_io__brk5"]["breaks"] == ["DVDD", "DVSS", "VDD"]
    assert cells["gf180mcu_fd_io__brk5"]["keeps"] == ["VSS"]


def test_shipped_library_resolves_by_name_without_a_checkout():
    assert io_library.shipped_io_library_path("gf180mcu_fd_io") is not None
    assert io_library.shipped_io_library_path("gf180mcu_fd_io").endswith(
        str(Path("data") / "io_libraries" / "gf180mcu_fd_io.json")
    )
    assert io_library.shipped_io_library_names() == ["gf180mcu_fd_io"]
    assert io_library.shipped_io_library_path("nope") is None


def test_wheel_force_includes_the_io_libraries_directory():
    tomllib = pytest.importorskip("tomllib")
    cfg = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    force = cfg["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force["data/io_libraries"] == "klayout_tools/data/io_libraries"


def _minimal() -> dict:
    return json.loads(SHIPPED.read_text())


@pytest.mark.parametrize(
    "mutate, match",
    [
        (lambda d: d.__setitem__("die_outline_um", [0, 0, 2935, 2935]), "unknown key"),
        (lambda d: d.__setitem__("schema", "klt.chip.request/1"), "'schema' must be"),
        (lambda d: d.pop("bond_landing"), "'bond_landing'"),
        (lambda d: d["rail_roles"].__setitem__("VDD", "signal"), "rail_roles.VDD"),
        (lambda d: d["cells"][8].__setitem__("pad_terminal", "PAD"), "bears no pad"),
        (lambda d: d["cells"][0].pop("pad_terminal"), "pad_terminal"),
        (
            lambda d: d["cells"][0].__setitem__(
                "pad_current", {"value": 1, "source": "liberty"}
            ),
            "corner",
        ),
        (
            lambda d: d["cells"][0].__setitem__(
                "pad_current", {"value": 1, "source": "curated"}
            ),
            "citation",
        ),
        (
            lambda d: d["cells"][0].__setitem__("joins", ["DVDD", "NOPE"]),
            "rail_roles does not carry",
        ),
        (lambda d: d["cells"][0].__setitem__("breaks", ["VDD"]), "breaker"),
        (
            lambda d: d["cells"][0].__setitem__("modes", {"signal_in": {}}),
            "data_terminal",
        ),
        (
            lambda d: d["cells"][0]["modes"]["signal_in"].__setitem__(
                "ties", {"PU": "2"}
            ),
            '"0" or "1"',
        ),
        (
            lambda d: d["cells"][0].__setitem__(
                "esd", {"structures": ["x"], "rating": {"model": "HBM", "kv": 2}}
            ),
            "rating.citation",
        ),
        (lambda d: d["cells"].append(dict(d["cells"][0])), "twice"),
        (lambda d: d["source"].__setitem__("kind", "gds"), "source.kind"),
        (lambda d: d.__setitem__("cells", []), "cells"),
    ],
    ids=[
        "die_geometry",
        "wrong_schema",
        "no_landing",
        "rail_role",
        "non_pad_role_with_terminal",
        "pad_role_needs_terminal_drops",
        "liberty_needs_corner",
        "curated_needs_citation",
        "joins_names_unknown_rail",
        "breaks_on_non_breaker",
        "mode_needs_data_terminal",
        "tie_values",
        "rating_needs_citation",
        "duplicate_cell",
        "source_kind",
        "cells_empty",
    ],
)
def test_validator_refuses(mutate, match):
    data = _minimal()
    mutate(data)
    with pytest.raises(IoLibraryError, match=match):
        io_library.validate_io_library(data)


def test_validator_normalises_absent_optionals():
    data = _minimal()
    del (
        data["pdk"],
        data["pad_label"],
        data["core_label"],
        data["unused_cell"],
        data["filler_policy"],
    )
    out = io_library.validate_io_library(data)
    assert "pdk" not in out and "filler_policy" not in out
    assert out["cells"][0]["esd"] == {
        "structures": ["comp018green_esd_cdm", "pmos_6p0_esd_40"],
        "rating": None,
    }
    assert out["cells"][8]["modes"] == {} and out["cells"][8]["core_terminals"] == []
    assert io_library.validate_io_library(io_library.validate_io_library(data)) == out


@pytest.mark.parametrize(
    "text, amps",
    [
        ("1uA", 1e-6),
        ("1mA", 1e-3),
        ("1A", 1.0),
        (" 100nA ", 1e-7),
        ("1kA", 1e3),
        ("1pA", 1e-12),
    ],
)
def test_current_unit_amps(text, amps):
    assert io_library.current_unit_amps(text, "x.lib") == pytest.approx(amps)


@pytest.mark.parametrize("text", [None, "", "1Volt", "1xA", "many"])
def test_current_unit_amps_never_defaults(text):
    with pytest.raises(IoLibraryError, match="current_unit"):
        io_library.current_unit_amps(text, "x.lib")


def test_drive_current_ma_reads_the_pad_terminal_and_ignores_the_rest(tmp_path):
    from klayout_tools.liberty_parse import parse_liberty_text

    lib = parse_liberty_text(
        liberty_text(
            "  cell(mini__pad) { pin(PAD) { drive_current : 16000.000000; } "
            "pin(A) {} }\n",
            "  cell(mini__pwr) { pin(DVDD) { drive_current : 0; } }\n",
            "  cell(mini__fill) { pin(DVDD) { drive_current : -3; } }\n",
        )
    )

    def ma(cell, pin):
        return io_library.drive_current_ma(lib, cell, pin, current_unit_amps=1e-6)

    assert ma("mini__pad", "PAD") == pytest.approx(16.0)
    assert ma("mini__pwr", "DVDD") is None  # zero: no usable limit
    assert ma("mini__fill", "DVDD") is None  # negative
    assert ma("mini__pad", "A") is None  # attribute absent
    assert ma("mini__pad", "NOPE") is None  # pin absent
    assert ma("mini__none", "PAD") is None  # cell absent


def test_liberty_corner_path_resolves_by_stem_then_by_library_name(tmp_path):
    files = {}
    for stem, body in (
        ("mini_io__tt_025C_3v30", "mini_io__tt_025C_3v30"),
        ("other", "mini_io__ss_125C_4v50"),
    ):
        p = tmp_path / f"{stem}.lib"
        p.write_text(f'library({body}) {{\n  current_unit : "1A";\n}}\n')
        files[stem] = str(p)
    assert (
        io_library.liberty_corner_path(files.values(), "tt_025C_3v30", "mini_io")
        == files["mini_io__tt_025C_3v30"]
    )
    assert (
        io_library.liberty_corner_path([files["other"]], "ss_125C_4v50", "mini_io")
        == files["other"]
    )
    with pytest.raises(
        IoLibraryError,
        match="no Liberty corner 'tt_025C_5v00' among 2 file.s. "
        ".available corners: other, tt_025C_3v30",
    ):
        io_library.liberty_corner_path(files.values(), "tt_025C_5v00", "mini_io")
    with pytest.raises(IoLibraryError, match="no Liberty corner 'x' among 0"):
        io_library.liberty_corner_path([], "x", "mini_io")
