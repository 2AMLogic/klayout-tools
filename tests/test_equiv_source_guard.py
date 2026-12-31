"""What ``equiv_source_guard`` reads from Yosys's syntax-tree dump (issue
#11739). No tools are needed: the dumps and the runner are stand-ins.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from klayout_tools.equiv import EquivError
from klayout_tools.equiv_source_guard import (
    SourceFacts,
    read_source_facts,
    scan_sources,
)

_MODULE = "  AST_MODULE <m.v:1.1-2.2> str='\\m'\n"


def _dump(*nodes):
    return _MODULE + "".join(f"    {node}\n" for node in nodes)


@pytest.mark.parametrize(
    "nodes",
    [
        ["AST_WIRE <m.v> str='\\i' input signed port=1"],
        ["AST_TO_SIGNED <m.v>"],
        ["AST_CONSTANT <m.v> bits='11'(2) signed range=[1:0]"],
        ["AST_WIRE <m.v> str='\\b' logic signed range=[7:0]!"],
        ["AST_LOCALPARAM <m.v> str='\\P' signed", "AST_CONSTANT <m.v> bits='1'(1)"],
        [
            "AST_LOCALPARAM <m.v> str='\\B' signed",
            "  AST_RANGE <m.v> signed",
            "    AST_CONSTANT <m.v> bits='1'(32) signed range=[31:0] int=7",
        ],
    ],
    ids=["wire", "cast", "constant", "byte", "parameter", "byte-parameter"],
)
def test_narrow_signed_values_are_noticed(nodes):
    assert read_source_facts(_dump(*nodes)) == SourceFacts(narrow_signed=True)


@pytest.mark.parametrize(
    "nodes",
    [
        ["AST_WIRE <m.v> str='\\k' logic signed range=[31:0]!"],
        ["AST_CONSTANT <m.v> bits='0'(32) signed range=[31:0]"],
        ["AST_MEMORY <m.v> str='\\r' reg signed"],
        [
            "AST_PARAMETER <m.v> str='\\N' signed",
            "  AST_CONSTANT <m.v> bits='1'(32) signed",
            "  AST_RANGE <m.v> signed",
            "    AST_CONSTANT <m.v> bits='1'(32) signed range=[31:0] int=31",
        ],
        ["AST_WIRE <m.v> str='\\signed' input port=1"],
    ],
    ids=["integer", "decimal", "memory", "integer-parameter", "name"],
)
def test_harmless_declarations_are_not(nodes):
    assert read_source_facts(_dump(*nodes)) == SourceFacts()


def test_casex_and_casez_are_noticed():
    assert read_source_facts(_dump("AST_CONDX <m.v>")) == SourceFacts(casex=True)
    assert read_source_facts(_dump("AST_CONDZ <m.v>")) == SourceFacts(casez=True)


def test_a_dump_without_a_module_is_an_error():
    with pytest.raises(EquivError, match="syntax tree"):
        read_source_facts("Parsing Verilog input\n")


def _scan(tmp_path, run, *, parameters=None, output_dir=None):
    side = {"sources": [str(tmp_path / "m.v")], "top": "m"}
    scripts = []

    def run_yosys(script_path, timeout_s, yosys_binary):
        with open(script_path, encoding="utf-8") as handle:
            scripts.append(handle.read())
        return run

    facts = scan_sources(
        (side, {**side, "parameters": parameters}),
        output_dir=str(output_dir or tmp_path),
        timeout_s=1.0,
        yosys_binary="yosys",
        run_yosys=run_yosys,
    )
    return facts, scripts


def _run(**fields):
    return SimpleNamespace(
        **{"timed_out": False, "returncode": 0, "stdout": _dump(), **fields}
    )


def test_each_side_is_parsed_with_the_dump_on(tmp_path):
    facts, scripts = _scan(tmp_path, _run())

    assert facts == SourceFacts()
    assert len(scripts) == 2
    assert all("read_verilog -dump_ast1 -no_dump_ptr " in s for s in scripts)


def test_a_signed_parameter_override_counts(tmp_path):
    facts, _ = _scan(tmp_path, _run(), parameters={"P": "2'sb11"})

    assert facts == SourceFacts(narrow_signed=True)


@pytest.mark.parametrize("failure", [{"timed_out": True}, {"returncode": 1}])
def test_a_parse_that_fails_is_an_error(tmp_path, failure):
    with pytest.raises(EquivError, match="parse the gold sources"):
        _scan(tmp_path, _run(**failure))


def test_a_script_that_cannot_be_written_is_an_error(tmp_path):
    with pytest.raises(EquivError, match="could not write"):
        _scan(tmp_path, _run(), output_dir=tmp_path / "missing")
