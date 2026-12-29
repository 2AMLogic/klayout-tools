"""Issue #11246's placement half, ``functional_verification_sdf_cond_placement``:
where :func:`_locate` finds a wrapped instance's declaration in the
annotation scope, and at what cost -- one pass over the scope's chunk for
every cell, not one per cell (issue #11654). The uncovered shapes through
the pass itself are ``test_functional_verification_sdf_cond_uncovered.py``'s;
the escaped-identifier shapes (issue #11653) through the pass are
``test_functional_verification_sdf_cond_wrapper_escaped.py``'s.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from klayout_tools import functional_verification_sdf_cond_placement as placement
from klayout_tools.functional_verification_sdf_cond_model import mask_escaped_names
from klayout_tools.functional_verification_sdf_cond_plan import _Uncovered

_NOT_ONCE = "cellx u is not declared once as a plain single instance in module 'top'"
_NOT_ITEM = (
    "instance 'u' of cellx is not a module item of its own in the annotation scope"
)


def _scope_of(chunk: str, offset: int = 0) -> placement._Scope:
    return placement._Scope(0, chunk, offset, "top", mask_escaped_names(chunk))


def _locate(
    scope: placement._Scope, celltype: str, instance: str
) -> tuple[int, int, int]:
    """:func:`placement._locate` under SDF's default divider."""
    return placement._locate(scope, celltype, instance, ".")


def _scope(body: str, offset: int = 0) -> tuple[placement._Scope, str]:
    """A scope module holding ``body`` between its port list and its
    ``endmodule``, at ``offset`` in its source, and its chunk."""
    chunk = (
        "module top (a, b, y);\n  input a;\n  input b;\n  output y;\n"
        + body
        + "endmodule\n"
    )
    return _scope_of(chunk, offset), chunk


def _at(chunk: str, declaration: str, offset: int = 0) -> tuple[int, int, int]:
    """``(source index, start, end)`` of the ``cellx`` of the last
    ``declaration`` in ``chunk``."""
    start = chunk.rindex(declaration)
    return 0, offset + start, offset + start + len("cellx")


@pytest.mark.parametrize(
    ("body", "declaration"),
    [
        ("  cellx u (.A(a), .B(b), .Y(y));\n", "cellx u ("),
        ("  cellx\n\t u\n    (.A(a));\n", "cellx"),
        ("  cellx   u\t(.A(a))\n\n  ;\n", "cellx   u\t("),
        ("  wire w;cellx u (.A(a));\n", "cellx u ("),
        ("  wire w;\n\n        \n  cellx u (.A(a));\n", "cellx u ("),
    ],
    ids=[
        "plain",
        "newlines-between-tokens",
        "blanks-around-the-parens",
        "right-after-a-semicolon",
        "after-a-blanked-comment",
    ],
)
def test_the_one_plain_declaration_is_located_at_its_type_token(body, declaration):
    scope, chunk = _scope(body, offset=53)
    assert _locate(scope, "cellx", "u") == _at(chunk, declaration, 53)


@pytest.mark.parametrize(
    "decoy",
    [
        "  a.cellx u (.A(a));\n",
        "  $cellx u (.A(a));\n",
        "  cellx$ u (.A(a));\n",
        "  xcellx u (.A(a));\n",
        "  cellx_y u (.A(a));\n",
        "  cellx u1 (.A(a));\n",
    ],
    ids=[
        "dot-prefixed-type",
        "dollar-prefixed-type",
        "dollar-in-type",
        "type-with-a-prefix",
        "type-with-a-suffix",
        "instance-that-extends-it",
    ],
)
def test_a_near_miss_is_not_counted(decoy):
    scope, chunk = _scope(decoy + "  cellx u (.A(a));\n")
    assert _locate(scope, "cellx", "u") == _at(chunk, "cellx u (")


@pytest.mark.parametrize(
    "body",
    [
        "",
        "  a.cellx u (.A(a));\n",
        "  $cellx u (.A(a));\n",
        "  cellx u1 (.A(a));\n",
        "  cellx u (.A(a));\n  cellx\n    u (.A(a));\n",
    ],
    ids=["absent", "dot-prefixed", "dollar-prefixed", "instance-prefix", "twice"],
)
def test_no_or_several_plain_declarations_are_uncovered(body):
    scope, _ = _scope(body)
    with pytest.raises(_Uncovered) as refused:
        _locate(scope, "cellx", "u")
    assert str(refused.value) == _NOT_ONCE


@pytest.mark.parametrize(
    "chunk",
    [
        "  cellx u (.A(a)), v (.A(a));\n",
        "  cellx u (.A(a)) , v (.A(a));\n",
        "if (a) begin\n  cellx u (.A(a));\nend\n",
        "cellx u (.A(a));",
        "  wire w;\n  cellx u (.A(a))",
        "  wire w;\n  cellx u (.A(a))\n\n  ",
    ],
    ids=[
        "instance-list",
        "instance-list-with-a-blank",
        "inside-a-generate-block",
        "nothing-precedes-it",
        "nothing-follows-it",
        "no-semicolon-after-it",
    ],
)
def test_a_declaration_that_is_not_a_module_item_is_uncovered(chunk):
    with pytest.raises(_Uncovered) as refused:
        _locate(_scope_of(chunk), "cellx", "u")
    assert str(refused.value) == _NOT_ITEM


@pytest.mark.parametrize(
    ("celltype", "instance"),
    [("a.b", "u"), ("cellx", "\\a.b"), ("cellx", "u[0]")],
    ids=["celltype", "escaped-hierarchical-path", "unescaped-brackets"],
)
def test_names_that_are_not_plain_identifiers_are_never_located(celltype, instance):
    scope, _ = _scope(f"  {celltype} {instance} (.A(a));\n")
    with pytest.raises(_Uncovered) as refused:
        _locate(scope, celltype, instance)
    assert str(refused.value) == (
        f"{celltype} {instance} is not declared once as a plain single instance "
        "in module 'top'"
    )


@pytest.mark.parametrize(
    ("instance", "declared"),
    [
        ("q\\[0\\]", "\\q[0] "),
        ("u\\$1", "u$1 "),
        ("u\\$1", "\\u$1 "),
        ("x\\(y", "\\x(y "),
    ],
    ids=["escaped", "bare-spelling", "escaped-simple", "paren-in-name"],
)
def test_an_escaped_instance_is_located_through_the_index(instance, declared):
    scope, chunk = _scope(f"  cellx {declared}(.A(a));\n", offset=7)
    assert _locate(scope, "cellx", instance) == _at(chunk, "cellx ", 7)


def test_both_spellings_of_one_simple_name_are_two_declarations():
    scope, _ = _scope("  cellx u$1 (.A(a));\n  cellx \\u$1 (.A(a));\n")
    with pytest.raises(_Uncovered) as refused:
        _locate(scope, "cellx", "u\\$1")
    assert "is not declared once" in str(refused.value)


def test_the_index_holds_every_declaration_head_by_pair_in_file_order():
    scope, chunk = _scope(
        "  cellx u (.A(a));\n  cellx_y v (.A(a));\n  cellx u1 (.A(a));\n"
        "  cellx\n  u (.A(a));\n"
    )
    assert scope.declarations() == {
        ("module", "top"): [(0, chunk.index("("))],
        ("cellx", "u"): [
            (chunk.index("cellx u ("), chunk.index("cellx u (") + 8),
            (chunk.index("cellx\n  u ("), chunk.index("cellx\n  u (") + 10),
        ],
        ("cellx_y", "v"): [
            (chunk.index("cellx_y v ("), chunk.index("cellx_y v (") + 10)
        ],
        ("cellx", "u1"): [(chunk.index("cellx u1 ("), chunk.index("cellx u1 (") + 9)],
    }
    assert scope.declarations() is scope.declarations()


def test_locating_every_cell_passes_over_the_scope_chunk_once(monkeypatch):
    class _Chunk(str):
        """Count the characters copied by slicing the chunk."""

        copied = 0

        def __getitem__(self, key):
            piece = super().__getitem__(key)
            if isinstance(key, slice):
                type(self).copied += len(piece)
            return piece

    # The index scans via its compiled pattern. The original per-cell lookup
    # used re.finditer and had no declaration pattern.
    regex_module = Mock(wraps=placement.re)
    pattern = Mock(wraps=getattr(placement, "_DECLARATION_RE", None))
    monkeypatch.setattr(placement, "re", regex_module)
    monkeypatch.setattr(placement, "_DECLARATION_RE", pattern, raising=False)
    chunk = _Chunk(
        "module top (a, b, y);\n  input a;\n  input b;\n  output y;\n"
        + "".join(f"  cellx u{index} (.A(a), .B(b), .Y(y));\n" for index in range(60))
        + "".join(
            f"  cellx \\q[{index}] (.A(a), .B(b), .Y(y));\n" for index in range(60)
        )
        + "endmodule\n"
    )
    scope = placement._Scope(0, chunk, 0, "top", chunk)
    for index in range(60):
        assert _locate(scope, "cellx", f"u{index}") == _at(chunk, f"cellx u{index} (")
        assert _locate(scope, "cellx", f"q\\[{index}\\]") == _at(
            chunk, f"cellx \\q[{index}] ("
        )
    assert pattern.finditer.call_count + regex_module.finditer.call_count == 1
    assert _Chunk.copied <= len(chunk)
