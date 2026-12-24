"""Tests for the `klt cut` CLI (issue #9567); the library is in
`tests/test_cut.py`. The fixture is described in
`tests/helpers/cut_fixture.py`.
"""

from __future__ import annotations

import json

import pytest

from helpers.cut_fixture import build_fixture
from helpers.output_alias import ALIAS_KINDS, aliased_output, tree
from klayout_tools.cli import main


def _cut_args(fixture, out_path, *selectors):
    return ["cut", str(fixture), "-o", str(out_path), *selectors]


def test_cli_writes_the_copy_and_reports_json(tmp_path, capsys):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    exit_code = main(
        _cut_args(
            fixture,
            out_path,
            "--top",
            "TOP",
            "--remove-cell",
            "CHILD",
            "--remove-layer",
            "71/20",
            "--remove-box",
            "10,10,20,20",
            "--format",
            "json",
        )
    )

    assert exit_code == 0 and out_path.exists()
    payload = json.loads(capsys.readouterr().out)
    assert (payload["top"], payload["cell"], payload["removed_total"]) == (
        "TOP",
        "CHILD",
        4,
    )
    assert payload["rules"] == [{"layer": [71, 20], "removed": 4}]


def test_cli_takes_repeated_layers_and_the_json_box_spelling(tmp_path, capsys):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    exit_code = main(
        _cut_args(
            fixture,
            out_path,
            "--remove-cell",
            "CHILD",
            "--remove-layer",
            "71/20",
            "--remove-layer",
            "71/5",
            "--remove-box",
            "[10, 10, 20, 20]",
            "--format",
            "json",
        )
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["rules"] == [
        {"layer": [71, 20], "removed": 4},
        {"layer": [71, 5], "removed": 0},
    ]


def test_cli_text_output_states_the_removed_counts(tmp_path, capsys):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    exit_code = main(_cut_args(fixture, out_path, "--remove-layer", "71/20"))

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "cell: TOP" in out and "removed_total: 3" in out
    assert "71/20" in out


def test_cli_nothing_removed_is_an_error_envelope(tmp_path, capsys):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    exit_code = main(
        _cut_args(
            fixture,
            out_path,
            "--remove-layer",
            "71/20",
            "--remove-box",
            "900,900,901,901",
            "--format",
            "json",
        )
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert (error["command"], error["code"]) == ("cut", "nothing_removed")
    assert not out_path.exists()


@pytest.mark.parametrize("kind", ALIAS_KINDS)
def test_cli_output_naming_the_input_is_one_error_envelope(
    tmp_path, capsys, monkeypatch, kind
):
    """Exit 1, one envelope on stderr, and not a byte of the input changed."""
    fixture = tmp_path / "fixture.gds"
    build_fixture(fixture)
    output = aliased_output(fixture, kind, monkeypatch)
    before = tree(tmp_path)

    exit_code = main(
        [*_cut_args(fixture, output, "--remove-layer", "71/20"), "--format", "json"]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "cut"
    assert "must differ from the input" in envelope["error"]["message"]
    assert tree(tmp_path) == before


def test_cli_output_in_other_letter_case_is_one_error_envelope(
    case_insensitive_fs, capsys
):
    fixture = case_insensitive_fs / "fixture.gds"
    build_fixture(fixture)
    before = fixture.read_bytes()

    exit_code = main(
        [
            *_cut_args(
                fixture, fixture.with_name("FIXTURE.GDS"), "--remove-layer", "71/20"
            ),
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    envelope = json.loads(captured.err)
    assert envelope["error"]["command"] == "cut"
    assert "must differ from the input" in envelope["error"]["message"]
    assert fixture.read_bytes() == before


def test_cli_bad_layer_is_an_application_error_in_text_too(tmp_path, capsys):
    fixture, out_path = tmp_path / "fixture.gds", tmp_path / "cut.gds"
    build_fixture(fixture)

    assert main(_cut_args(fixture, out_path, "--remove-layer", "71")) == 1

    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("klt cut: ")
    assert "--remove-layer" in captured.err


@pytest.mark.parametrize("kind", ["missing", "not_a_stream"])
def test_cli_unreadable_input_is_an_application_error(tmp_path, capsys, kind):
    path, out_path = tmp_path / "input.gds", tmp_path / "cut.gds"
    if kind == "not_a_stream":
        path.write_text("this is not a layout stream\n" * 4)

    assert main(_cut_args(path, out_path, "--remove-layer", "71/20")) == 1

    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("klt cut: ")
    assert not out_path.exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["--remove-layer", "71/20"],  # no -o/--output
        ["-o", "out.gds", "--remove-layer", "71/20"],  # no input file
    ],
)
def test_cli_usage_errors_exit_2(argv):
    with pytest.raises(SystemExit) as exc_info:
        main(["cut", *argv])
    assert exc_info.value.code == 2
