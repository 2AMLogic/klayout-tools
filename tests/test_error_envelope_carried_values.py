"""The text error line shows a carried path's control characters as escapes
(issue #10481).

``klt extract -o PATH`` cannot write its netlist: the error message names
``PATH`` -- a caller's string, one an agent pipeline often takes from an
untrusted request file -- and the ``--format text`` line printed it raw, so
an ESC in the path drove the terminal and a newline in it split the line.
The composition now names the strings it interpolated (``carried``); the text
renderer fits each of them, and the JSON envelope keeps the message as it is.
A line break the CLI itself wrote is not a carried value, and stays a line
break.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli._stdout_encoding import escaped_within
from klayout_tools.cli.output import ERROR_EXIT_CODE, EXIT_USAGE_ERROR, emit_error
from klayout_tools.extract_netlist_target import OutputPathError

#: A path a request file can hold: an ANSI colour (C0 ESC) and a newline, each
#: of which the text line printed raw.
_PATH = "/tmp/f\x1b[31mRED\nINJ/sub"
#: The same path as the text line shows it: the escape ``repr`` gives each
#: control character.
_SHOWN = "/tmp/f\\x1b[31mRED\\nINJ/sub"
#: What the writer raises, the path in its own words and in KLayout's.
_WRITER = (
    f"could not write netlist '{_PATH}': Path exists and is a directory: "
    f"'{_PATH}' in Netlist.write"
)
_WRITER_SHOWN = (
    f"could not write netlist '{_SHOWN}': Path exists and is a directory: "
    f"'{_SHOWN}' in Netlist.write"
)


def test_text_shows_a_carried_path_on_one_diagnostic_line(capsys):
    """Both copies of the path -- the one the message wrote and the one the
    writer echoed -- show their ESC and newline as escapes, on the one line
    ``klt <command>: <message>``, ended by the single newline ``print`` adds."""
    assert emit_error("extract", _WRITER, "text", carried=(_PATH,)) == ERROR_EXIT_CODE

    assert capsys.readouterr().err == f"klt extract: {_WRITER_SHOWN}\n"


def test_json_keeps_the_carried_path_verbatim(capsys):
    """The JSON is the contract: the decoded ``error.message`` is the message
    as composed, the original path in it, and nothing else is added."""
    assert emit_error("extract", _WRITER, "json", carried=(_PATH,)) == ERROR_EXIT_CODE

    assert json.loads(capsys.readouterr().err) == {
        "schema_version": 1,
        "error": {"command": "extract", "message": _WRITER},
    }


def test_text_keeps_a_printable_carried_path_as_spelled(capsys):
    message = (
        "cannot create output directory /tmp/out/sub: [Errno 13] Permission denied"
    )

    emit_error("extract", message, "text", carried=("/tmp/out/sub",))

    assert capsys.readouterr().err == f"klt extract: {message}\n"


def test_text_keeps_the_line_breaks_the_cli_wrote(capsys):
    """A message the CLI lays out on several lines -- an engine's own output
    after its prose -- keeps its layout; a carried value on such a row is
    fitted on that row, its own newline included."""
    emit_error(
        "drc",
        f"klayout failed. Output:\n{_PATH}\nDone",
        "text",
        carried=(_PATH,),
    )

    assert (
        capsys.readouterr().err == f"klt drc: klayout failed. Output:\n{_SHOWN}\nDone\n"
    )


def test_text_without_carried_values_is_unchanged(capsys):
    """A message that carries nothing is printed exactly as before."""
    message = "klayout failed. Output:\nline one\nline two"

    emit_error("drc", message, "text")

    assert capsys.readouterr().err == f"klt drc: {message}\n"


@pytest.mark.parametrize("format", ["text", "json"])
def test_carried_values_leave_the_exit_code_alone(capsys, format):
    assert (
        emit_error(
            "extract", _WRITER, format, exit_code=EXIT_USAGE_ERROR, carried=(_PATH,)
        )
        == EXIT_USAGE_ERROR
    )


def test_escaped_within_fits_every_occurrence_of_a_carried_value():
    assert escaped_within(f"'{_PATH}' and '{_PATH}'", (_PATH,)) == (
        f"'{_SHOWN}' and '{_SHOWN}'"
    )


def test_escaped_within_fits_each_carried_value():
    other = "/tmp/g\x07bell"
    shown = "/tmp/g\\x07bell"

    assert escaped_within(f"{_PATH}; {other}", (other, _PATH)) == f"{_SHOWN}; {shown}"


#: A bare ``-o`` name, and a writer's message that holds it as spelled beside
#: a directory name the ``-o`` string never held.
_NAME = "g\x07.spice"
_RESPELLED = f"Unable to open file: /tmp/d\x1b[31m\nINJ//{_NAME} (errno=13)"


@pytest.mark.parametrize("carried", [(_NAME, _RESPELLED), (_RESPELLED, _NAME)])
def test_escaped_within_fits_a_value_that_holds_another_in_either_order(carried):
    """Fitting the shorter value first, in the order given, rewrote its copy
    inside the longer one: the longer value no longer matched, and the rest
    of its control characters stayed raw."""
    assert escaped_within(f"could not write '{_NAME}': {_RESPELLED}", carried) == (
        "could not write 'g\\x07.spice': "
        "Unable to open file: /tmp/d\\x1b[31m\\nINJ//g\\x07.spice (errno=13)"
    )


def test_text_shows_a_writers_respelling_of_the_path_on_one_line(capsys):
    """An error that names the writer's own message as well as the path: the
    respelled copy, which the path alone would not match, is fitted too."""
    exc = OutputPathError(
        f"could not write netlist '{_NAME}': {_RESPELLED}", _NAME, _RESPELLED
    )

    emit_error("extract", str(exc), "text", carried=exc.carried)

    assert capsys.readouterr().err == (
        "klt extract: could not write netlist 'g\\x07.spice': "
        "Unable to open file: /tmp/d\\x1b[31m\\nINJ//g\\x07.spice (errno=13)\n"
    )


def test_output_path_error_carries_every_string_it_is_given():
    assert OutputPathError("m", "a").carried == ("a",)
    assert OutputPathError("m", "a", "b").carried == ("a", "b")
    assert str(OutputPathError("m", "a", "b")) == "m"


@pytest.mark.parametrize("values", [("ab\x1b", "\x1b\ncd"), ("\x1b\ncd", "ab\x1b")])
def test_escaped_within_fits_values_that_overlap(values):
    """Neither holds the other: rewriting the first would break the match of
    the second and leave its line break raw."""
    assert escaped_within("'ab\x1b\ncd'", values) == "'ab\\x1b\\ncd'"


def test_escaped_within_fits_a_value_that_overlaps_itself():
    assert escaped_within("a\na\na", ("a\na",)) == "a\\na\\na"


def test_escaped_within_keeps_readable_unicode():
    assert escaped_within("cannot write café.gds", ("café.gds",)) == (
        "cannot write café.gds"
    )


def test_escaped_within_leaves_a_line_break_the_cli_wrote():
    assert escaped_within(f"Output:\n{_PATH}", (_PATH,)) == f"Output:\n{_SHOWN}"


def test_escaped_within_ignores_a_value_the_message_does_not_name():
    assert escaped_within("layout missing", ("/tmp/elsewhere",)) == "layout missing"


def test_escaped_within_ignores_an_empty_value():
    assert escaped_within("a b", ("",)) == "a b"
