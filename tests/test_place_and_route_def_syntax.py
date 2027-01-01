"""DEF statement terminator checks and their public CLI behavior."""

from __future__ import annotations

import builtins
import json
from pathlib import Path

import pytest

from helpers import routed_def_pdn_fixtures as pdn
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


# Issue #12447: the power audit and the blockage audit take a DEF section from
# one reader, so a fix to where a section ends reaches both.
_TWO_RECORDS = "- u1 TAP + PLACED ( 0 0 ) N ;\n- u2 INV\n  + PLACED ( 5 5 ) N ;\n"


def _statements(body: str) -> list[str]:
    return [line.strip() for line in body.splitlines() if line.strip()]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "VERSION 5.8 ;\nDESIGN top ;\nEND DESIGN\n",
        "SPECIALNETS 1 ;\n- VPWR ;\nEND SPECIALNETS\n",  # another section's header
        "COMPONENTS ;\n- u1 TAP ;\nEND COMPONENTS\n",  # no record count
        "# COMPONENTS 1 ;\nEND DESIGN\n",  # not at the start of its line
        "COMPONENTS\n1 ;\n- u1 TAP ;\nEND COMPONENTS\n",  # split over two lines
    ],
)
def test_counted_section_is_none_without_a_header_line(text):
    assert place_and_route_def_syntax.counted_section(text, "COMPONENTS") is None


@pytest.mark.parametrize(
    "rest",
    [
        "END COMPONENTS\nEND DESIGN\n",  # the section's own `END`
        # a missing `END`: the next section's header stops the body ...
        "SPECIALNETS 1 ;\n- VPWR ( * VPWR ) ;\nEND SPECIALNETS\n",
        "PINS\n1 ;\n- gpio + NET p ;\nEND PINS\n",
        "PINS 1\n;\n- gpio + NET p ;\nEND PINS\n",
        "OTHER\n1 ;\n- extra entry ;\nEND OTHER\n",  # unrecognized section name
        "END DESIGN\n",  # ... or the `END` of anything else ...
        "",  # ... or the file does
    ],
)
def test_counted_section_body_stops_at_the_next_section_boundary(rest):
    text = f"DESIGN top ;\n \tCOMPONENTS  2\t; \n{_TWO_RECORDS}{rest}"

    assert place_and_route_def_syntax.counted_section(text, "COMPONENTS") == (
        2,
        "\n" + _TWO_RECORDS,
    )


def test_counted_section_reads_the_named_section_only():
    text = (
        f"COMPONENTS 2 ;\n{_TWO_RECORDS}END COMPONENTS\n"
        "SPECIALNETS 1 ;\n- VPWR ( * VPWR ) + USE POWER ;\nEND SPECIALNETS\n"
    )

    count, body = place_and_route_def_syntax.counted_section(text, "SPECIALNETS")

    assert count == 1
    assert _statements(body) == ["- VPWR ( * VPWR ) + USE POWER ;"]


def test_unrecognized_header_also_ends_an_empty_section():
    text = "COMPONENTS 0 ;\nOTHER 1 ;\n- extra entry ;\nEND OTHER\n"
    assert place_and_route_def_syntax.components_section(text) == "\n"


def test_split_nets_header_cannot_supply_a_missing_special_net():
    text = "SPECIALNETS 2 ;\n- VPWR ;\nNETS\n1 ;\n- signal ;\nEND NETS\n"
    assert place_and_route_def_syntax.counted_section(text, "SPECIALNETS") == (
        2,
        "\n- VPWR ;\n",
    )


@pytest.mark.parametrize(
    "separator",
    ["\r\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"],
)
def test_section_reader_preserves_splitlines_boundaries(separator):
    text = separator.join(
        ["DESIGN top ;", "COMPONENTS 1 ;", "- u1 TAP ;", "END COMPONENTS", "- u2 INV ;"]
    )
    assert place_and_route_def_syntax.components_section(text) == "\n- u1 TAP ;\n"


def test_counted_section_sees_an_inline_end_once_the_def_is_laid_out():
    """`END COMPONENTS` on its last record's line, with the next header
    behind it, closes nothing for a line scan until `def_statement_lines`
    gives both a line of their own (issue #12038). Read raw, the body runs on
    into `NETS`, and the record count refuses it."""
    text = (
        "COMPONENTS 1 ;\n- u1 TAP + PLACED ( 0 0 ) N ; END COMPONENTS NETS 1 ;\n"
        "- n1 ( u1 A ) ;\nEND NETS\n"
    )
    laid_out = place_and_route_def_syntax.def_statement_lines(text)

    count, body = place_and_route_def_syntax.counted_section(laid_out, "COMPONENTS")
    assert (count, _statements(body)) == (1, ["- u1 TAP + PLACED ( 0 0 ) N ;"])
    assert place_and_route_def_syntax.components_section(laid_out) == body

    _count, raw_body = place_and_route_def_syntax.counted_section(text, "COMPONENTS")
    assert "- n1 ( u1 A ) ;" in _statements(raw_body)
    assert place_and_route_def_syntax.components_section(text) is None


@pytest.mark.parametrize(
    ("text", "records"),
    [
        (f"COMPONENTS 2 ;\n{_TWO_RECORDS}END COMPONENTS\n", 2),
        (f"COMPONENTS 2 ;\n{_TWO_RECORDS}", 2),  # cut off after the last record
        ("COMPONENTS 0 ;\nEND COMPONENTS\n", 0),  # a measured "no instances"
        # the next section's records are not counted as components
        (f"COMPONENTS 2 ;\n{_TWO_RECORDS}SPECIALNETS 1 ;\n- VPWR ;\n", 2),
        (f"COMPONENTS 3 ;\n{_TWO_RECORDS}END COMPONENTS\n", None),  # miscounted
        ("COMPONENTS 2 ;\n- u1 TAP + PLACED ( 0 0 ) N ;\n", None),  # truncated
        (f"COMPONENTS 1 ;\n{_TWO_RECORDS}END COMPONENTS\n", None),  # undercounted
        ("COMPONENTS 0 ;\n-\nEND COMPONENTS\n", None),  # unparseable opening
        ("COMPONENTS 1 ;\n- + UNPLACED ;\nEND COMPONENTS\n", None),
        ("COMPONENTS 1 ;\n- u1 ;\nEND COMPONENTS\n", None),  # missing master
        ("COMPONENTS 1 ;\n- u1 + UNPLACED ;\nEND COMPONENTS\n", None),
        ("COMPONENTS 1 ;\n- u1 TAP", None),  # cut off inside the last record
        ("COMPONENTS 1 ;\n- u1 TAP + PROPERTY rev x\\;\nEND COMPONENTS\n", None),
        ("COMPONENTS 1 ;\n- u1 TAP\n- u2 INV ;\nEND COMPONENTS\n", None),
        ('COMPONENTS 1 ;\n- u1 TAP + PROPERTY rev "a ; b";\nEND COMPONENTS\n', 1),
        ("COMPONENTS 1 ;\n- u1 TAP + FIXED (\n-10 0 ) N ;\nEND COMPONENTS\n", 1),
        ("DESIGN top ;\nEND DESIGN\n", None),  # no section at all
    ],
)
def test_components_section_needs_the_declared_number_of_records(text, records):
    section = place_and_route_def_syntax.components_section(text)

    if records is None:
        assert section is None
    else:
        found = place_and_route_def_syntax.COMPONENT_START_RE.findall(section)
        assert len(found) == records
        assert [master for _name, master in found] == ["TAP", "INV"][:records]


def test_only_the_component_opening_must_fit_on_one_line():
    """A property can wrap inside the record. Splitting the opening
    dash from the instance name makes the section unreadable."""
    wrapped = (
        "COMPONENTS 2 ;\n- u1 TAP + PLACED ( 0 0 ) N +\nWEIGHT\n3 ;\n"
        "- u2 INV ;\nEND COMPONENTS\n"
    )
    section = place_and_route_def_syntax.components_section(wrapped)
    assert section is not None
    assert "- u2 INV ;" in _statements(section)

    split = "COMPONENTS 2 ;\n- u1 TAP ;\n-\nu2 INV ;\nEND COMPONENTS\n"
    assert place_and_route_def_syntax.components_section(split) is None


def test_sections_are_read_from_a_crlf_def(tmp_path):
    """The section patterns take no `\\r` for blank space: the loader hands
    every line ending over as `\\n`, so a CRLF DEF reads like any other."""
    def_path = tmp_path / "crlf.def"
    def_path.write_bytes(
        f"COMPONENTS 2 ;\n{_TWO_RECORDS}END COMPONENTS\n".replace("\n", "\r\n").encode()
    )
    text = place_and_route_def_syntax.read_def_statement_lines(str(def_path))

    assert "\r" not in text
    assert _statements(place_and_route_def_syntax.components_section(text)) == (
        _statements(_TWO_RECORDS)
    )


@pytest.mark.parametrize("declared", [4, 1])
def test_cli_checks_all_components_after_an_escaped_semicolon(
    tmp_path, monkeypatch, capsys, declared
):
    """The wrapped GRADE property still belongs to the first instance.
    Even a matching GDS cannot make a one-component declaration correct."""
    definitions = (
        "PROPERTYDEFINITIONS\n  COMPONENT rev STRING ;\n"
        "  COMPONENT GRADE INTEGER ;\nEND PROPERTYDEFINITIONS\n"
    )
    text = pdn._def_text().replace("DIEAREA", definitions + "DIEAREA")
    text = text.replace("COMPONENTS 4 ;", f"COMPONENTS {declared} ;").replace(
        "( 500 500 ) N ;", "( 500 500 ) N + PROPERTY rev x\\;\nGRADE\n3 ;"
    )
    request, path, gds = pdn._build_env(tmp_path, monkeypatch, def_text=text)
    report = pdn._report(capsys, request, path, "--gds", gds)

    assert report["from_def"]["gds"]["matches_def"] is True
    placed = report["power"]["placed"]
    assert placed["evidence"] == ("def" if declared == 4 else "unavailable")
    assert placed["components"] == (4 if declared == 4 else None)
    assert report["power"]["pdn"] is (declared == 4)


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
