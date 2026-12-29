"""Issue #11968: the #2363 physical-only pass classifies cell models through
one pass over each source (``functional_verification_sdf_module_index``)
instead of one ``\\bmodule\\s+<cell>\\b.*?\\bendmodule\\b`` scan per distinct
cell name. What is pinned here is that the classification is *unchanged* --
every shape the issue lists, checked against the per-cell regex it
replaces, and on random texts -- and that classifying every cell reads each
source once, by counting the scans rather than by timing them.
"""

from __future__ import annotations

import random
import re
from unittest.mock import Mock

import pytest

from klayout_tools import functional_verification_sdf as sdf
from klayout_tools import functional_verification_sdf_module_index as module_index

_DIODE = "module diode (DIODE);\n  input DIODE;\nendmodule\n"
_WITH_OUTPUT = "module diode (DIODE, OUT);\n  input DIODE;\n  output OUT;\nendmodule\n"

#: The issue's "behaviour to preserve" list, one shape per case:
#: ``(cell, sources, expected)``.
_CASES = [
    pytest.param("diode", [_DIODE], True, id="one_timing_empty_definition"),
    pytest.param("diode", [_DIODE, _DIODE], True, id="two_files_both_empty"),
    pytest.param("diode", [_DIODE, _WITH_OUTPUT], False, id="second_file_output"),
    pytest.param("diode", [_WITH_OUTPUT, _DIODE], False, id="first_file_output"),
    pytest.param(
        "diode",
        ["module diode (DIODE);\n  input DIODE;\n  specify\n  endspecify\nendmodule\n"],
        False,
        id="specify_block",
    ),
    pytest.param("diode", [_WITH_OUTPUT], False, id="output_port"),
    pytest.param(
        "diode",
        ["module diode (DIODE);\n  inout DIODE;\nendmodule\n"],
        False,
        id="inout_port",
    ),
    pytest.param(
        "diode",
        [
            "// output and inout are only mentioned here\n"
            "module diode (DIODE);\n  input DIODE; // output\nendmodule\n"
        ],
        True,
        id="keyword_only_in_comments",
    ),
    pytest.param(
        "diode",
        ["/* module diode (DIODE);\n  input DIODE;\nendmodule */\n"],
        True,
        id="whole_definition_inside_a_comment_counts",
    ),
    pytest.param(
        "diode",
        ["/* module diode (DIODE, OUT);\n  output OUT;\nendmodule */\n"],
        False,
        id="whole_definition_inside_a_comment_is_read",
    ),
    pytest.param(
        "diode",
        ["module diode (DIODE);\n  input DIODE;\n"],
        False,
        id="header_no_endmodule",
    ),
    pytest.param(
        "diode",
        [
            "module diode ();\n  module diode (OUT);\n    output OUT;\n  endmodule\n"
            "endmodule\nmodule diode ();\nendmodule\n"
        ],
        False,
        id="nested_header_absorbed_into_the_first_chunk",
    ),
    pytest.param(
        "diode",
        [
            "module diode ();\n  // module diode (OUT);\nendmodule\n"
            "module diode ();\nendmodule\n"
        ],
        True,
        id="repeated_header_inside_own_chunk",
    ),
    pytest.param(
        "diode",
        [
            "module other ();\n  // module diode (output OUT);\nendmodule\n"
            "module diode ();\nendmodule\n"
        ],
        False,
        id="header_inside_another_modules_chunk_is_found",
    ),
    pytest.param(
        "diode",
        [
            "module other ();\n  // module diode ();\nendmodule\n"
            "module diode ();\nendmodule\n"
        ],
        True,
        id="header_inside_another_modules_chunk_empty",
    ),
    pytest.param(
        "\\diode",
        ["module \\diode (DIODE);\n  input DIODE;\nendmodule\n"],
        True,
        id="escaped",
    ),
    pytest.param(
        "\\diode",
        ["module \\diode (DIODE, OUT);\n  output OUT;\nendmodule\n"],
        False,
        id="escaped_with_output",
    ),
    pytest.param(
        "diode",
        ["module diode_x (OUT);\n  output OUT;\nendmodule\n"],
        False,
        id="longer_name",
    ),
    pytest.param("diode", ["module other ();\nendmodule\n"], False, id="no_definition"),
    pytest.param("diode", [], False, id="no_sources"),
]


def _scan_chunks(cell: str, text: str) -> list[str]:
    """The per-cell scan the index stands in for: the shared chunk template,
    whose leading ``\\b`` makes every miss a full scan of the text (issue
    #11968), run through ``finditer`` over the whole text."""
    pattern = re.compile(
        module_index._VERILOG_MODULE_CHUNK_TEMPLATE.format(name=re.escape(cell)),
        re.DOTALL,
    )
    return [match.group(0) for match in pattern.finditer(text)]


def _scan_is_physical_only(cell: str, texts: list[str]) -> bool:
    """The predicate as it was before the index, on top of that scan."""
    found = False
    for text in texts:
        for chunk in _scan_chunks(cell, text):
            found = True
            stripped = re.sub(r"/\*.*?\*/|//[^\n]*", " ", chunk, flags=re.DOTALL)
            if re.search(r"\b(?:specify|output|inout)\b", stripped):
                return False
    return found


def _classify(cell: str, texts: list[str]) -> bool:
    """The predicate over one index per text, as the pass builds them."""
    indexes = [module_index._VerilogModuleIndex(text) for text in texts]
    return sdf._sdf_cell_model_is_physical_only(cell, indexes)


@pytest.mark.parametrize(("cell", "texts", "expected"), _CASES)
def test_classification_is_unchanged(cell: str, texts: list[str], expected: bool):
    """Every shape the issue lists classifies as before: against the
    hand-written expectation, and against the per-cell regex it replaces."""
    assert _classify(cell, texts) == expected
    assert _scan_is_physical_only(cell, texts) == expected


@pytest.mark.parametrize(("cell", "texts", "expected"), _CASES)
def test_chunks_are_the_per_cell_regex_chunks(
    cell: str, texts: list[str], expected: bool
):
    for text in texts:
        index = module_index._VerilogModuleIndex(text)
        assert list(index.chunks(cell)) == _scan_chunks(cell, text)


_NAMES = [
    "foo",
    "bar",
    "foo_",
    "foo1",
    "fo",
    "foo$",
    "\\foo",
    "foo.bar",
    "foo[1]",
    "café",
]
_CELLS = _NAMES + ["module", "endmodule", "", " foo", "foo ", "FOO", "foo\\"]
_NAMED = [
    "module {n} (\n",
    "module {n}\n",
    "module  {n} ",
    "module\n{n}(",
    "module{n}",
    "module {n}",
    "module {n} (input a, output y);\nendmodule\n",
    "module {n} (input a);\nendmodule\n",
    "module {n} /* output */ ;\nendmodule\n",
    "module {n} // output\n;\nendmodule\n",
    "// module {n} output;\n",
    "/* module {n} ; endmodule */\n",
    "/* module {n} (output o); */ endmodule\n",
    "  {n} u (.a(a));\n",
    "`module {n}\n",
    "$module {n} endmodule\n",
]
_BARE = [
    "input a;\n",
    "output b;\n",
    "inout c;\n",
    "wire w;\n",
    "specify\n",
    "endspecify\n",
    "endmodule\n",
    "endmodule",
    "xendmodule ",
    " endmoduley\n",
    "/* output */\n",
    "// inout\n",
    "/* module",
    " endmodule */\n",
    "// module",
    "`ifdef X\n",
    "`endif\n",
    "module",
    "module ",
    "module\n",
    "module module ",
    "module endmodule ",
    "endmodule module ",
    " ",
    "\n",
    "(\n",
    ");\n",
]


def _random_text(rnd: random.Random) -> str:
    pieces = []
    for _ in range(rnd.randrange(0, 30)):
        if rnd.random() < 0.4:
            pieces.append(rnd.choice(_NAMED).format(n=rnd.choice(_NAMES)))
        else:
            pieces.append(rnd.choice(_BARE))
    return "".join(pieces)


def test_chunks_match_the_regex_on_random_texts():
    """Seeded, so a mismatch reproduces: the index proposes exactly the
    chunks the per-cell regex finds, for plain and non-plain names alike."""
    rnd = random.Random(11968)
    for _ in range(400):
        text = _random_text(rnd)
        index = module_index._VerilogModuleIndex(text)
        for cell in _CELLS:
            assert list(index.chunks(cell)) == _scan_chunks(cell, text), (cell, text)


def test_classification_matches_the_regex_on_random_source_sets():
    rnd = random.Random(1168)
    for _ in range(150):
        texts = [_random_text(rnd) for _ in range(rnd.randrange(1, 4))]
        for cell in _CELLS:
            expected = _scan_is_physical_only(cell, texts)
            assert _classify(cell, texts) == expected, (cell, texts)


def _write_sources(path, cells: int) -> list[str]:
    """A gate-level top instantiating ``cells`` distinct timing-empty cells,
    beside a second source that defines none of them."""
    path.mkdir()
    top = path / "top.v"
    top.write_text(
        "module top (a);\n  input a;\n"
        + "".join(f"  cell{index} u{index} (.a(a));\n" for index in range(cells))
        + "endmodule\n"
        + "".join(
            f"module cell{index} (a);\n  input a;\nendmodule\n"
            for index in range(cells)
        ),
        encoding="utf-8",
    )
    library = path / "lib.v"
    library.write_text("module lib (a);\n  input a;\nendmodule\n", encoding="utf-8")
    return [str(top), str(library)]


class _CountingRe:
    """Stands in for a module's ``re``: every pattern it compiles is wrapped
    so that the unanchored ``finditer``/``search`` calls made with it -- the
    full scans of a text -- can be counted, while everything else (``DOTALL``,
    ``escape``, ...) is the real module's."""

    def __init__(self, compiled: list[Mock]) -> None:
        self._compiled = compiled

    def __getattr__(self, name: str):
        return getattr(re, name)

    def compile(self, pattern: str, flags: int = 0) -> Mock:
        wrapped = Mock(wraps=re.compile(pattern, flags))
        self._compiled.append(wrapped)
        return wrapped


def _scans_while_collecting(monkeypatch, tmp_path, cells: int) -> tuple[int, set[str]]:
    """How many unanchored ``finditer``/``search`` passes over the sources
    the pass made while classifying ``cells`` cells, and what it returned:
    counted through the module's ``re`` and its compiled patterns, never
    by the clock."""
    compiled: list[Mock] = []
    regex = _CountingRe(compiled)
    header = Mock(wraps=module_index._VERILOG_MODULE_HEADER_RE)
    endmodule = Mock(wraps=module_index._VERILOG_ENDMODULE_RE)
    monkeypatch.setattr(module_index, "re", regex)
    monkeypatch.setattr(module_index, "_VERILOG_MODULE_HEADER_RE", header)
    monkeypatch.setattr(module_index, "_VERILOG_ENDMODULE_RE", endmodule)
    monkeypatch.setattr(sdf, "re", regex)

    sources = _write_sources(tmp_path / str(cells), cells)
    names = sdf._collect_sdf_physical_only_instances(sources, "top")
    scans = header.finditer.call_count + endmodule.finditer.call_count
    scans += sum(
        pattern.finditer.call_count + pattern.search.call_count for pattern in compiled
    )
    return scans, names


def test_classifying_every_cell_reads_each_source_once(monkeypatch, tmp_path):
    """The number of full scans of the sources does not grow with the
    number of distinct cell names: one header pass and one ``endmodule``
    pass per source, whatever the cell count. The per-cell scan this
    replaced made one per cell per source."""
    few, many = (_scans_while_collecting(monkeypatch, tmp_path, n) for n in (8, 200))

    assert few[0] == many[0] == 2 * 2
    assert few[1] == {f"u{index}" for index in range(8)}
    assert many[1] == {f"u{index}" for index in range(200)}


def test_the_collectors_shape_with_per_instance_wrappers(tmp_path):
    """The request the issue measured: a flat top beside a file of
    per-instance wrapper modules, each with a ``specify`` block, and a
    handful of timing-empty cells. Only the latter's instances come back."""
    wrappers = 300
    source = tmp_path / "top.v"
    source.write_text(
        "module top (a, y);\n  input a;\n  output y;\n"
        + "".join(
            f"  klt_cond_wrap_lib_w{index} w{index} (.a(a), .y(y));\n"
            for index in range(wrappers)
        )
        + "".join(f"  diode ant{index} (.DIODE(a));\n" for index in range(3))
        + "endmodule\n"
        + "module diode (DIODE);\n  input DIODE;\nendmodule\n",
        encoding="utf-8",
    )
    generated = tmp_path / "wrappers.v"
    generated.write_text(
        "".join(
            f"module klt_cond_wrap_lib_w{index} (input a, output y);\n  specify\n"
            f"    (a => y) = (1, 1);\n  endspecify\n"
            f"  lib klt_cond_inner (.a(a), .y(y));\nendmodule\n"
            for index in range(wrappers)
        ),
        encoding="utf-8",
    )

    assert sdf._collect_sdf_physical_only_instances(
        [str(source), str(generated)], "top"
    ) == {"ant0", "ant1", "ant2"}
