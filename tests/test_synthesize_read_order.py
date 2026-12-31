"""The order `klt synthesize` reads the cell library, `sources` and macro
declarations in (issue #12331).

Yosys numbers its generated names from one global counter, so this order
decides the numbers in `netlist_name_map`. `docs/cli/synthesize.md` states it;
these tests read the order out of that page and compare every script that
elaborates the sources against it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from itertools import groupby
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools import synthesize_elaborated as se
from klayout_tools.synthesize_arithmetic_stages import _probe_add_widths
from klayout_tools.synthesize_memory import memory_evidence_script_text

_DOCS = Path(__file__).resolve().parents[1] / "docs" / "cli" / "synthesize.md"

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

#: How the docs, the generated scripts and the elaborated-design script's
#: RTLIL interfaces name the cell library and the macro declarations.
_CELL_NAMES = ("<liberty path>", "cells.lib", "out_0.il")
_MACRO_NAMES = (
    "<macro blackbox>",
    "<macro liberty>",
    "rom.v",
    "sram.lib",
    "out_1.il",
)

_SOURCES = ["/repo/a.v", "/repo/b.v"]
_LIBERTY = "/pdk/cells.lib"
_MACROS = (
    {"cell": "rom", "source": "verilog_blackbox", "path": "/repo/rom.v"},
    {"cell": "sram", "source": "liberty", "path": "/pdk/sram.lib"},
)
_PARAMETERS = {"W": 8}


def _phases(lines: list[str]) -> list[str]:
    """The front-end phases of a script, in order, up to ``hierarchy``."""
    kinds: list[str] = []
    for line in lines:
        line = line.split("  #")[0].strip()  # the docs' trailing comments
        if line.startswith("hierarchy "):
            kinds.append("hierarchy")
            break
        if line.startswith("chparam "):
            kinds.append("chparam")
        elif line.startswith("setattr -mod -unset whitebox"):
            kinds.append("unset-whitebox")
        elif line.startswith("read_verilog -nowb "):
            kinds.append("source")
        elif line.startswith(("read_liberty ", "read_verilog ", "read_rtlil ")):
            is_cell = any(name in line for name in _CELL_NAMES)
            is_macro = any(name in line for name in _MACRO_NAMES)
            assert is_cell != is_macro, f"unrecognised read: {line}"
            kinds.append("cell" if is_cell else "macro")
    return [kind for kind, _ in groupby(kinds)]


def _read_files(lines: list[str]) -> list[str]:
    """The file names read before ``hierarchy``, in order."""
    names: list[str] = []
    for line in lines:
        if line.startswith("hierarchy "):
            break
        if line.startswith("read_"):
            names.append(Path(line.split()[-1]).name)
    return names


def _doc_section(heading: str) -> str:
    text = _DOCS.read_text(encoding="utf-8")
    body = text.split(f"\n{heading}\n", 1)[1]
    return re.split(r"\n##+ ", body, maxsplit=1)[0]


def _fenced(section: str, language: str = "") -> list[str]:
    """The bodies of ``section``'s code blocks fenced as ``language``."""
    blocks = re.findall(r"^```(\w*)\n(.*?)^```$", section, re.MULTILINE | re.DOTALL)
    return [body for fence, body in blocks if fence == language]


def _documented_phases() -> list[str]:
    script = _fenced(_doc_section("## Generated `.ys` script"))[0]
    return _phases(script.splitlines())


def _mapping_script(tmp_path: Path, monkeypatch) -> list[str]:
    path = tmp_path / "synth_top.ys"
    synthesize._write_script(
        script_path=str(path),
        sources=_SOURCES,
        hdl_toplevel="top",
        liberty_path=_LIBERTY,
        stats_path=str(tmp_path / "stats.json"),
        netlist_path=str(tmp_path / "netlist.v"),
        macro_inputs=_MACROS,
        parameters=_PARAMETERS,
    )
    return path.read_text(encoding="utf-8").splitlines()


def _memory_script(tmp_path: Path, monkeypatch) -> list[str]:
    return memory_evidence_script_text(
        sources=_SOURCES,
        hdl_toplevel="top",
        blackbox_list_path=str(tmp_path / "blackboxes.txt"),
        elaborated_stats_path=str(tmp_path / "elaborated.json"),
        pre_lowering_stats_path=str(tmp_path / "pre.json"),
        liberty_path=_LIBERTY,
        library_cells_path=str(tmp_path / "cells.txt"),
        macro_inputs=_MACROS,
        parameters=_PARAMETERS,
    ).splitlines()


def _probe_script(tmp_path: Path, monkeypatch) -> list[str]:
    def fake_yosys(script_path: str, **_: object) -> str:
        Path(script_path).with_suffix(".json").write_text('{"modules": {}}')
        return ""

    monkeypatch.setattr(synthesize, "_run_yosys", fake_yosys)
    _probe_add_widths(
        resolved_sources=_SOURCES,
        hdl_toplevel="top",
        output_dir=str(tmp_path),
        min_width=1,
        macro_inputs=_MACROS,
        parameters=_PARAMETERS,
    )
    return (tmp_path / "probe_top.ys").read_text(encoding="utf-8").splitlines()


def _elaborated_scripts(tmp_path: Path) -> tuple[list[str], list[str]]:
    discover, design, _ = se.elaborated_script_lines(
        sources=_SOURCES,
        hdl_toplevel="top",
        liberty_path=_LIBERTY,
        cells_path=str(tmp_path / "out.il"),
        elaborated_path=str(tmp_path / "out.json"),
        macro_inputs=_MACROS,
        parameters=_PARAMETERS,
    )
    return discover, design


def _discovery_script(tmp_path: Path, monkeypatch) -> list[str]:
    return _elaborated_scripts(tmp_path)[0]


def _design_script(tmp_path: Path, monkeypatch) -> list[str]:
    return _elaborated_scripts(tmp_path)[1]


def test_documented_order_is_cell_library_then_sources_then_macros():
    assert _documented_phases() == [
        "cell",
        "source",
        "unset-whitebox",
        "macro",
        "chparam",
        "hierarchy",
    ]


@pytest.mark.parametrize(
    ("build", "reads_cell_library"),
    [
        (_mapping_script, True),
        (_memory_script, True),
        (_probe_script, False),
        (_discovery_script, True),
        (_design_script, True),
    ],
    ids=["mapping", "memory", "arithmetic-probe", "discovery", "design"],
)
def test_script_reads_in_the_documented_order(
    tmp_path, monkeypatch, build, reads_cell_library
):
    lines = build(tmp_path, monkeypatch)

    documented = _documented_phases()
    if not reads_cell_library:
        documented.remove("cell")
    assert _phases(lines) == documented
    # Request order within `sources` and within `macros`.
    files = _read_files(lines)
    if build is _design_script:  # the liberties arrive as extracted RTLIL
        expected = ["out_0.il", "a.v", "b.v", "rom.v", "out_1.il"]
    else:
        expected = ["cells.lib", "a.v", "b.v", "rom.v", "sram.lib"]
    assert files == (expected if reads_cell_library else expected[1:])


def _run_yosys_script(directory: Path, lines: list[str]) -> list[str]:
    """The ``inc`` function variables a documented example script lists."""
    (directory / "example.ys").write_text("\n".join(lines) + "\n")
    result = subprocess.run(
        ["yosys", "-s", "example.ys"],
        cwd=directory,
        capture_output=True,
        text=True,
        check=True,
    )
    return sorted(re.findall(r"^top/(inc\$func\$\S+\.a)$", result.stdout, re.M))


@needs_yosys
def test_documented_example_reproduces_the_netlist_name_map_counter(tmp_path):
    section = _doc_section("### Read order and generated-name numbers")
    top, macro = _fenced(section, "verilog")
    example = _fenced(section)[0].splitlines()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "top.v").write_text(top)
    (tmp_path / "src" / "mymacro.v").write_text(macro)
    (tmp_path / "cells.lib").write_text(
        "library(t) { cell(BUF) { pin(A) { direction: input; } "
        'pin(Y) { direction: output; function: "A"; } } }\n'
    )
    (tmp_path / "request.json").write_text(
        json.dumps(
            {
                "sources": ["src/top.v"],
                "hdl_toplevel": "top",
                "pdk": {"cell_library": "generic"},
                "macros": [{"cell": "mymacro", "verilog_blackbox": "src/mymacro.v"}],
                "synthesis": {"preserve_state": True},
            }
        )
    )
    script = [line.replace("<liberty path>", "cells.lib") for line in example]

    report = synthesize.run_synthesize(str(tmp_path / "request.json"))
    documented = _run_yosys_script(tmp_path, script)

    mapped = [v for v in report["netlist_name_map"].values() if v.endswith(".a")]
    assert documented == mapped
    # The order matters for this design: a macro-first read renumbers it.
    macro_read = "read_verilog -lib src/mymacro.v"
    macro_first = [macro_read, *(line for line in script if line != macro_read)]
    renumbered = _run_yosys_script(tmp_path, macro_first)
    assert len(renumbered) == 1
    assert renumbered != documented
