"""File and request handling at the public arithmetic generator entry point."""

import json

import pytest

from klayout_tools.arith_gen import (
    ArithGenError,
    cell_map_for_architecture,
    run_arith_gen,
)


def test_read_bare_cell_map(tmp_path):
    cell_map = cell_map_for_architecture("ripple", 4)
    path = tmp_path / "map.json"
    path.write_text(json.dumps(cell_map))
    result = run_arith_gen(
        cell_map_path=str(path), output_dir=str(tmp_path), include_cell_map=True
    )
    assert result["architecture"] == "custom"
    assert result["width"] == 4
    assert result["cell_map"] == cell_map


def test_reject_object_without_cell_map(tmp_path):
    path = tmp_path / "map.json"
    path.write_text(json.dumps({"architecture": "ripple"}))
    with pytest.raises(ArithGenError) as error:
        run_arith_gen(cell_map_path=str(path), output_dir=str(tmp_path))
    assert (
        str(error.value)
        == f"cell map file '{path}' is a JSON object with no 'cell_map' key"
    )


def test_named_architecture_requires_width(tmp_path):
    with pytest.raises(ArithGenError, match="--width is required with --arch"):
        run_arith_gen(architecture="ripple", output_dir=str(tmp_path))


def test_existing_file_blocks_output_directory(tmp_path):
    output = tmp_path / "adder"
    output.write_text("existing file")
    with pytest.raises(ArithGenError) as error:
        run_arith_gen(architecture="ripple", width=4, output_dir=str(output))
    assert f"could not create output directory '{output}'" in str(error.value)
    assert output.read_text() == "existing file"


def test_existing_directory_blocks_verilog_output(tmp_path):
    verilog_path = tmp_path / "adder.v"
    verilog_path.mkdir()
    with pytest.raises(ArithGenError) as error:
        run_arith_gen(
            architecture="ripple",
            width=4,
            module_name="adder",
            output_dir=str(tmp_path),
        )
    assert f"could not write '{verilog_path}'" in str(error.value)
    assert verilog_path.is_dir()
