"""DEF statement terminator checks and their public CLI behavior."""

from __future__ import annotations

import builtins
import json
from pathlib import Path

import pytest

from klayout_tools import place_and_route_def_syntax
from klayout_tools.cli import main
from klayout_tools.place_and_route_base import PlaceAndRouteError
from test_place_and_route_from_def import (
    _build_env,
    _fail_if_openroad_invoked,
    _run_cli_json,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# Issue #8289: KLayout's DEF reader tolerates an empty statement -- a `;`
# with no token since the previous `;` -- that the reference flow (Magic)
# refuses, so a klt-only consumer could not tell a valid DEF from one the
# flow rejects. The merge now refuses it before the read, naming the line.
_STRAY_MESSAGE = "has an empty statement (stray ';') at line {}"


def _check(def_path: Path) -> None:
    place_and_route_def_syntax._reject_def_empty_statements(str(def_path))


@pytest.mark.parametrize(
    ("text", "stray_line"),
    [
        ("A ; ;\n", 1),  # the reported shape: `... STEP 6900 ; ;`
        ("A ;;\n", 1),  # adjacent terminators
        (";\n", 1),  # the very first statement is empty
        ("A ;\n  ;\n", 2),  # the stray terminator on its own line
        ("A ; # a comment is not a token\n;\n", 2),
        ('A ; "x ; y" ;\n;\n', 2),
        ("A ;\r\n ;\r\n", 2),  # CRLF line endings
        ("A ;\nB ;\n ;;", 3),  # no newline at EOF
        ('"a\\\\" ; ;\n', 1),  # `\\` is one escaped backslash, so the `"` closes
        ("A \\# ; ;\n", 1),  # an escaped `#` does not start a comment
    ],
)
def test_stray_terminator_check_flags_empty_statements(tmp_path, text, stray_line):
    def_path = tmp_path / "stray.def"
    def_path.write_bytes(text.encode("utf-8"))

    with pytest.raises(PlaceAndRouteError) as excinfo:
        _check(def_path)

    assert str(excinfo.value) == f"DEF '{def_path}' {_STRAY_MESSAGE.format(stray_line)}"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n \n",
        "A ;\nB ;\n",
        "A ; B ;\n",  # several statements on one line
        # `;` alone on its own line after a multi-line statement
        "- n1\n  ( inst1 A )\n  + ROUTED M3 ( 1 2 ) ( 3 4 )\n;\n",
        'A ; "x ; y"\n ;\n',  # `;` inside a string, then the terminator on its own line
        'A ; # ; ; " here\nB ;\n',  # terminators and a quote inside a comment
        'BUSBITCHARS ";[" ;\nA ;\n',  # `;` inside a string
        'DESIGN "a ;\nb" ;\nA ;\n',  # a string spanning two lines
        "DESIGN a\\;b ;\nA ;\n",  # an escaped `;` inside a name
        "DESIGN a\\; ;\nA ;\n",  # ... right before the statement's own terminator
        'DESIGN a\\"b ;\nA ;\n',  # an escaped quote does not open a string
        "A \\#b ;\nB ;\n",  # an escaped `#` does not start a comment
        "A ;\r\nB ;\r\n",  # CRLF line endings
        "A ;\nB ;",  # no newline at EOF
    ],
)
def test_stray_terminator_check_accepts_legal_layouts(tmp_path, text):
    def_path = tmp_path / "legal.def"
    def_path.write_bytes(text.encode("utf-8"))

    _check(def_path)


def test_stray_terminator_check_streams_the_def(tmp_path, monkeypatch):
    """A DEF can be far too large to hold in memory: the scan iterates the
    handle line by line and never reads it whole."""

    class _NoWholeRead:
        def __init__(self, handle):
            self._handle = handle

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._handle)

        def read(self, size=-1):
            assert size > 0, "whole-file read"
            return self._handle.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            self._handle.close()

    def_path = tmp_path / "big.def"
    def_path.write_text("A ;\nB ;\nC ;\n", encoding="utf-8")
    real_open = builtins.open
    monkeypatch.setattr(
        place_and_route_def_syntax,
        "open",
        lambda *args, **kwargs: _NoWholeRead(real_open(*args, **kwargs)),
        raising=False,
    )

    _check(def_path)


@pytest.mark.parametrize(
    ("text", "statements"),
    [
        ("A ; B ;", ["A ;", "B ;"]),
        ("- n1 ; END NETS SPECIALNETS 1 ;", ["- n1 ;", "END NETS", "SPECIALNETS 1 ;"]),
        ("- n1 ; END\nPINS END DESIGN", ["- n1 ;", "END PINS", "END DESIGN"]),
        ('A ; # END NETS ; "\nB ;', ["A ;", "B ;"]),
        ('P "x ;\nEND NETS # y" ;', ['P "x ; END NETS # y" ;']),
        # `#`, `"`, `'` and `;` inside a name, and escapes, are part of it
        (
            "a#b c\"d e'f g;h i\\;j \\# k ;",
            ["a#b c\"d e'f g;h i\\;j \\# k ;"],
        ),
        ('a\\; "q\\" ; END NETS" ;', ['a\\; "q\\" ; END NETS" ;']),
        # a `;` glued to a name, backslashes or not, ends no statement
        ("A a; B \\; C \\\\; D ;", ["A a; B \\; C \\\\; D ;"]),
        ('A "a"; B ;', ['A "a";', "B ;"]),
        # a backslash takes a line break into the string; either quote opens one
        ('P "x\\\ny ; END NETS" ;', ['P "x\\ y ; END NETS" ;']),
        ("P 'x ; END NETS\\\n\\' y' ;", ["P 'x ; END NETS\\ \\' y' ;"]),
        # `END <section>` inside a statement is two names
        ("( END NETS ) ;", ["( END NETS ) ;"]),
        ("A ; + PROPERTY END DESIGN ;", ["A ;", "+ PROPERTY END DESIGN ;"]),
        # ... and closes a section wherever a statement may start
        (
            "PROPERTYDEFINITIONS END PROPERTYDEFINITIONS PINS 0 ; # c\nEND PINS",
            ["PROPERTYDEFINITIONS", "END PROPERTYDEFINITIONS", "PINS 0 ;", "END PINS"],
        ),
    ],
)
def test_def_statement_lines_breaks_only_between_statements(text, statements):
    laid_out = place_and_route_def_syntax.def_statement_lines(text)

    assert [line.strip() for line in laid_out.splitlines() if line.strip()] == (
        statements
    )


def _def_line_of(text: str, prefix: str) -> int:
    return next(
        index
        for index, line in enumerate(text.splitlines(), start=1)
        if line.startswith(prefix)
    )


def test_cli_rejects_a_def_with_a_stray_statement_terminator(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path = _build_env(tmp_path, monkeypatch)
    _fail_if_openroad_invoked(monkeypatch)
    text = Path(def_path).read_text(encoding="utf-8")
    die_area = "DIEAREA ( 0 0 ) ( 4000 4000 ) ;"
    stray_line = _def_line_of(text, "DIEAREA")
    Path(def_path).write_text(text.replace(die_area, f"{die_area} ;"), encoding="utf-8")

    code = main(
        ["place-and-route", request_path, "--from-def", def_path, "--format", "json"]
    )
    captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    # The merge's own pass lines precede the envelope (issue #10927); the
    # envelope is the last object on stderr that starts at column 0.
    err_payload = json.loads(captured.err[captured.err.rindex("\n{") + 1 :])
    assert err_payload["schema_version"] == 1
    assert err_payload["error"]["command"] == "place-and-route"
    assert err_payload["error"]["message"] == (
        f"DEF '{def_path}' {_STRAY_MESSAGE.format(stray_line)}"
    )
    assert not list(tmp_path.rglob("*_from_def.gds"))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("  + USE POWER ;", "  + USE POWER\n ;"),  # `;` on its own line
        ('VERSION 5.8 ;\nDIVIDERCHAR "/" ;', 'VERSION 5.8 ; DIVIDERCHAR "/" ;'),
        ("DESIGN top ;", 'DESIGN top ; # ; ; " ;'),
        ('BUSBITCHARS "[]" ;', 'BUSBITCHARS ";[" ;'),  # `;` inside a string
    ],
)
def test_cli_merges_legal_def_layouts_unchanged(
    tmp_path, monkeypatch, capsys, old, new
):
    """Every legal way a DEF can lay out its `;` still merges, to the same
    bytes as the plain fixture."""
    request_path, def_path = _build_env(tmp_path, monkeypatch)
    _fail_if_openroad_invoked(monkeypatch)
    plain = _run_cli_json(capsys, request_path, def_path)
    plain_gds = Path(plain["gds_path"]).read_bytes()

    text = Path(def_path).read_text(encoding="utf-8")
    assert old in text
    Path(def_path).write_text(text.replace(old, new), encoding="utf-8")
    report = _run_cli_json(capsys, request_path, def_path)

    assert report["status"] == "ok"
    assert Path(report["gds_path"]).read_bytes() == plain_gds
