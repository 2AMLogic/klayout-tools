"""Tests for the ``klt polygons`` CLI surface (issue #11108): the shared JSON
envelope, the ``--layer``/``--region`` spellings, the exit-code contract of
``docs/cli/polygons.md``, the response schema and run-to-run determinism.

``tests/test_polygons.py`` covers what the report means.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

from helpers.polygons_fixture import (
    POLY,
    VIA,
    build_fixture,
    build_two_top_fixture,
)
from klayout_tools.cli import main
from klayout_tools.polygons import (
    DEFAULT_MAX_POLYGONS,
    DEFAULT_MAX_VERTICES,
    polygons_report,
)

_ROOT = Path(__file__).resolve().parents[1]
_SCHEMA = json.loads(
    (_ROOT / "docs" / "schemas" / "polygons-response.schema.json").read_text()
)
_REQUIRED = [
    ["schema_version"],
    ["file"],
    ["dbu_um"],
    ["top_cell"],
    ["region_um"],
    ["max_polygons"],
    ["max_vertices"],
    ["truncated"],
    ["layers"],
    ["layers", 0, "layer"],
    ["layers", 0, "merged_area_um2"],
    ["layers", 0, "vertex_count"],
    ["layers", 0, "polygons"],
    ["layers", 0, "polygons", 0, "hull_um"],
    ["layers", 0, "polygons", 0, "holes_um"],
]


@pytest.fixture
def fixture(tmp_path) -> str:
    path = tmp_path / "fixture.gds"
    build_fixture(path)
    return str(path)


def _json(capsys, argv: list[str]) -> tuple[int, dict]:
    """Run ``klt <argv> --format json`` and parse the envelope's stream: stdout
    on success, stderr alone on failure."""
    code = main([*argv, "--format", "json"])
    captured = capsys.readouterr()
    if code == 0:
        assert captured.err == ""
        return code, json.loads(captured.out)
    assert captured.out == ""
    return code, json.loads(captured.err)


def _layer(payload: dict, pair: tuple[int, int]) -> dict:
    return next(e for e in payload["layers"] if (e["layer"], e["datatype"]) == pair)


# --- Envelope and selectors -------------------------------------------------


def test_cli_emits_the_library_report_in_the_shared_envelope(fixture, capsys):
    code, payload = _json(capsys, ["polygons", fixture])

    assert code == 0
    assert payload == polygons_report(fixture)
    assert payload["schema_version"] == 1


def test_cli_layer_is_repeatable_and_sorted(fixture, capsys):
    code, payload = _json(
        capsys, ["polygons", fixture, "--layer", "68/44", "--layer", "66/20"]
    )

    assert code == 0
    assert [(e["layer"], e["datatype"]) for e in payload["layers"]] == [POLY, VIA]


def test_cli_layer_tolerates_surrounding_whitespace(fixture, capsys):
    code, payload = _json(capsys, ["polygons", fixture, "--layer", " 68/44 "])

    assert code == 0
    assert [(e["layer"], e["datatype"]) for e in payload["layers"]] == [VIA]


def test_cli_region_takes_both_spellings(fixture, capsys):
    _, commas = _json(capsys, ["polygons", fixture, "--region", "0,0,2.5,2.5"])
    _, inline = _json(capsys, ["polygons", fixture, "--region", "[0, 0, 2.5, 2.5]"])

    assert commas == inline
    assert commas["region_um"] == [0.0, 0.0, 2.5, 2.5]
    assert _layer(commas, VIA)["polygons"][0]["holes_um"] == []


def test_cli_caps_are_passed_through(fixture, capsys):
    _, payload = _json(
        capsys,
        ["polygons", fixture, "--max-polygons", "1", "--max-vertices", "0"],
    )

    assert payload["max_polygons"] == 1
    assert payload["max_vertices"] == 0
    assert payload["truncated"] is True
    assert all(len(e["polygons"]) == 1 for e in payload["layers"])


def test_cli_top_selects_the_cell(tmp_path, capsys):
    path = tmp_path / "two.gds"
    build_two_top_fixture(path)

    code, payload = _json(capsys, ["polygons", str(path), "--top", "TOP2"])

    assert code == 0
    assert payload["top_cell"] == "TOP2"
    assert [(e["layer"], e["datatype"]) for e in payload["layers"]] == [(11, 0)]


# --- Errors -----------------------------------------------------------------


def test_cli_errors_exit_1_with_the_documented_envelope(fixture, capsys, tmp_path):
    two = tmp_path / "two.gds"
    build_two_top_fixture(two)
    cases = [
        (
            ["polygons", fixture, "--layer", "99/0"],
            ["layer 99/0 not found in '", "fixture.gds'"],
        ),
        (
            ["polygons", fixture, "--layer", "68"],
            [
                "--layer must be '<layer>/<datatype>' with integer layer/datatype "
                "(got '68')"
            ],
        ),
        (
            ["polygons", fixture, "--region", "0,0,0,5"],
            [
                "--region must have right > left and top > bottom, got "
                "[0.0, 0.0, 0.0, 5.0]"
            ],
        ),
        (
            ["polygons", fixture, "--region", "0,0,5"],
            [
                "--region must be a JSON array of four numbers "
                "[left, bottom, right, top]"
            ],
        ),
        (
            ["polygons", fixture, "--region", "abc"],
            ["--region must be an inline JSON array of four numbers"],
        ),
        (
            ["polygons", str(two)],
            ["two.gds' has 2 top cells (TOP1, TOP2); pass --top to select one"],
        ),
        (
            ["polygons", str(two), "--top", "TOP9"],
            ["cell 'TOP9' not found in '", "two.gds'"],
        ),
        (
            ["polygons", fixture, "--max-polygons", "-1"],
            ["max_polygons must be >= 0 (0 = no cap), got -1"],
        ),
        (
            ["polygons", fixture, "--max-vertices", "-1"],
            ["max_vertices must be >= 0 (0 = no cap), got -1"],
        ),
        (
            ["polygons", str(tmp_path / "missing.gds")],
            ["file not found: ", "missing.gds"],
        ),
    ]
    for argv, fragments in cases:
        code, payload = _json(capsys, argv)

        assert code == 1, argv
        assert set(payload) == {"schema_version", "error"}
        assert payload["schema_version"] == 1
        assert payload["error"]["command"] == "polygons"
        message = payload["error"]["message"]
        assert all(fragment in message for fragment in fragments), (argv, message)


def test_cli_usage_errors_exit_2(fixture, capsys):
    for argv in (
        ["polygons", fixture, "--max-polygons", "many"],
        ["polygons", fixture, "--max-vertices", "1.5"],
        ["polygons", fixture, "--format", "yaml"],
        ["polygons"],
    ):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 2, argv


# --- Schema, determinism, text ----------------------------------------------


@pytest.mark.parametrize(
    "extra",
    ([], ["--region", "0,0,2.5,2.5"], ["--layer", "67/20"], ["--max-polygons", "1"]),
)
def test_json_response_schema(fixture, capsys, extra):
    """Real ``--format json`` output validates against the shipped response
    schema, and deleting each required field breaks it."""
    code, payload = _json(capsys, ["polygons", fixture, *extra])

    assert code == 0
    jsonschema.Draft202012Validator.check_schema(_SCHEMA)
    jsonschema.validate(payload, _SCHEMA, cls=jsonschema.Draft202012Validator)
    broken_paths = 0
    for path in _REQUIRED:
        broken = json.loads(json.dumps(payload))
        target = broken
        for key in path[:-1]:
            try:
                target = target[key]
            except IndexError:
                break  # an empty layer has no polygons[0] to speak of
        else:
            del target[path[-1]]
            broken_paths += 1
            with pytest.raises(jsonschema.ValidationError):
                jsonschema.validate(
                    broken, _SCHEMA, cls=jsonschema.Draft202012Validator
                )
    assert broken_paths >= 9


def test_two_runs_give_byte_identical_json(fixture):
    """Two separate processes, under different hash seeds, print the same
    bytes."""
    outs = []
    for seed in ("1", "2"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        outs.append(
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "klayout_tools.cli",
                    "polygons",
                    fixture,
                    "--format",
                    "json",
                ],
                capture_output=True,
                env=env,
                check=True,
            ).stdout
        )
    assert outs[0] == outs[1]
    assert json.loads(outs[0])["layers"] == polygons_report(fixture)["layers"]


def test_text_format_lists_each_layer(fixture, capsys):
    assert main(["polygons", fixture]) == 0
    lines = capsys.readouterr().out.splitlines()

    assert lines[:3] == [f"file: {fixture}", "top: TOP", "dbu_um: 0.001"]
    assert lines[4].split() == [
        "layer",
        "datatype",
        "merged_area_um2",
        "polygons",
        "vertices",
        "returned",
    ]
    assert [tuple(line.split()) for line in lines[6:]] == [
        ("66", "20", "6.0", "3", "14", "3"),
        ("68", "20", "12.25", "2", "12", "2"),
        ("68", "44", "8.0", "1", "8", "1"),
    ]


def test_text_format_reports_the_region(fixture, capsys):
    assert main(["polygons", fixture, "--region", "0,0,2.5,2.5"]) == 0
    out = capsys.readouterr().out

    assert out.splitlines()[3] == "region_um: (0.0,0.0)-(2.5,2.5)"
    assert "truncated" not in out


def test_text_format_reports_truncation(fixture, capsys):
    assert main(["polygons", fixture, "--max-polygons", "1"]) == 0
    out = capsys.readouterr().out

    assert out.rstrip().endswith(
        "(output truncated at --max-polygons 1 / --max-vertices 10000; see JSON counts)"
    )


def test_text_format_error(fixture, capsys):
    assert main(["polygons", fixture, "--layer", "99/0"]) == 1
    captured = capsys.readouterr()

    assert captured.out == ""
    assert captured.err.startswith("klt polygons: layer 99/0 not found in")


# --- Docs and help ------------------------------------------------------------


def test_help_snapshot_names_the_flags():
    snapshot = (_ROOT / "tests" / "data" / "cli_help" / "polygons.txt").read_text()

    for flag in (
        "--top",
        "--layer",
        "--region",
        "--max-polygons",
        "--max-vertices",
        "--format",
    ):
        assert flag in snapshot
    assert f"default {DEFAULT_MAX_POLYGONS}" in snapshot
    assert f"default {DEFAULT_MAX_VERTICES}" in snapshot


def test_inspect_doc_links_to_the_new_verb():
    inspect = (_ROOT / "docs" / "cli" / "inspect.md").read_text()
    assert "](polygons.md)" in inspect
    assert (_ROOT / "docs" / "cli" / "polygons.md").is_file()
    assert (_ROOT / "docs" / "schemas" / "polygons-response.schema.json").is_file()
