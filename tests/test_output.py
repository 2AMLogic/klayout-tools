"""Unit tests for the shared `klayout_tools.cli.output` envelope helper."""

import codecs
import collections.abc
import io
import json
import sys
import typing

import pytest

from klayout_tools.cli._stdout_encoding import encodable_on_stdout, escaped
from klayout_tools.cli.output import (
    ERROR_EXIT_CODE,
    EXIT_USAGE_ERROR,
    emit_error,
    emit_success,
    render_check_text,
    render_rerun_drift,
    render_table,
)


def test_emit_success_json_writes_exact_payload(capsys):
    payload = {"schema_version": 1, "file": "x.gds", "layer_count": 0, "layers": []}

    emit_success(payload, "json", text_renderer=lambda p: None)

    out = capsys.readouterr().out
    assert json.loads(out) == payload
    # Trailing newline, indented JSON (human/diff-friendly, not minified).
    assert out.endswith("\n")
    assert "\n" in out.rstrip("\n")


def test_emit_success_text_delegates_to_renderer(capsys):
    payload = {"schema_version": 1, "file": "x.gds"}
    calls = []

    def renderer(p):
        calls.append(p)
        print("rendered!")

    emit_success(payload, "text", text_renderer=renderer)

    assert calls == [payload]
    out = capsys.readouterr().out
    assert out == "rendered!\n"
    # Text format never emits raw JSON.
    assert "{" not in out


#: Text no Windows-1252 stdout can encode (issue #5573: a claimant's free text).
_UNENCODABLE = "レビュー待ち"
_ESCAPED = "\\u30ec\\u30d3\\u30e5\\u30fc\\u5f85\\u3061"


def _legacy_stdout(monkeypatch, errors="strict"):
    """Swap in a cp1252 stdout with the given handler; return ``(bytes, stream)``."""
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors=errors, write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)
    return raw, stream


def test_emit_success_text_escapes_what_a_strict_stdout_cannot_encode(monkeypatch):
    """The render survives, in full, with the unencodable characters as
    ``\\uXXXX`` escapes and the encodable ones (``ü``) untouched; the
    stream's own handler is restored afterwards."""
    raw, stream = _legacy_stdout(monkeypatch)

    def renderer(p):
        print("before")
        print(f"{p['note']} ü")
        print("after")

    emit_success({"note": _UNENCODABLE}, "text", text_renderer=renderer)

    assert raw.getvalue().decode("cp1252") == f"before\n{_ESCAPED} ü\nafter\n"
    assert stream.errors == "strict"


def test_emit_success_text_restores_the_handler_when_the_renderer_raises(monkeypatch):
    _, stream = _legacy_stdout(monkeypatch)

    def renderer(p):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        emit_success({}, "text", text_renderer=renderer)

    assert stream.errors == "strict"


def test_emit_success_text_keeps_a_handler_the_caller_chose(monkeypatch):
    """``PYTHONIOENCODING=cp1252:replace`` is the caller's explicit choice:
    it is honoured (``?``), not overridden by the escape fallback."""
    raw, stream = _legacy_stdout(monkeypatch, errors="replace")

    emit_success(
        {"note": _UNENCODABLE},
        "text",
        text_renderer=lambda p: print(p["note"]),
    )

    assert raw.getvalue() == b"??????\n"
    assert stream.errors == "replace"


def test_emit_success_json_keeps_the_original_string_on_a_legacy_stdout(monkeypatch):
    """The JSON is the contract: ASCII-escaped on the wire, so a strict legacy
    stdout carries it without loss and without any fallback."""
    raw, _ = _legacy_stdout(monkeypatch)
    payload = {"schema_version": 1, "note": _UNENCODABLE}

    emit_success(payload, "json", text_renderer=lambda p: None)

    assert json.loads(raw.getvalue().decode("cp1252")) == payload


def _stdout_of(monkeypatch, encoding, errors):
    """Swap in a stdout of ``encoding`` with the given handler; return the bytes."""
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding=encoding, errors=errors, write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)
    return raw


def _drift(committed, fresh):
    return {
        "report": "env.json",
        "status": "drifted",
        "drift": [{"field": "attestation.x", "committed": committed, "fresh": fresh}],
    }


def _drift_text(committed_repr, fresh_repr):
    return (
        "report: env.json\nstatus: drifted\n\ndrift:\n  attestation.x:\n"
        f"      committed: {committed_repr}\n      fresh:     {fresh_repr}\n"
    )


def test_rerun_drift_escapes_only_what_an_ascii_surrogateescape_stdout_cannot_encode(
    monkeypatch,
):
    """Issue #9706: a C locale with UTF-8 mode off gives ASCII + ``surrogateescape``,
    which ``_printable_stdout`` leaves alone and which cannot encode ``é``. The
    drift values still print, in full, with only those characters escaped (also
    nested in a list or mapping) and the stream's handler untouched."""
    raw = _stdout_of(monkeypatch, "ascii", "surrogateescape")
    stream = sys.stdout
    result = _drift("café ok", {"k": ["ï", _UNENCODABLE, "plain"]})
    before = json.dumps(result)

    emit_success(result, "text", text_renderer=render_rerun_drift)

    assert raw.getvalue().decode("ascii") == _drift_text(
        "'caf\\xe9 ok'", f"{{'k': ['\\xef', '{_ESCAPED}', 'plain']}}"
    )
    assert stream.errors == "surrogateescape"
    assert json.dumps(result) == before  # the payload is rendered, never rewritten


def test_rerun_drift_keeps_readable_unicode_on_a_utf8_stdout(monkeypatch):
    raw = _stdout_of(monkeypatch, "utf-8", "surrogateescape")

    emit_success(_drift("café", _UNENCODABLE), "text", text_renderer=render_rerun_drift)

    assert raw.getvalue().decode("utf-8") == _drift_text("'café'", f"'{_UNENCODABLE}'")


def test_rerun_drift_keeps_a_handler_the_caller_chose(monkeypatch):
    """``ascii:replace`` is the caller's explicit choice: its ``?`` stays."""
    raw = _stdout_of(monkeypatch, "ascii", "replace")

    emit_success(_drift("é", "ok"), "text", text_renderer=render_rerun_drift)

    assert raw.getvalue() == _drift_text("'?'", "'ok'").encode("ascii")


def test_rerun_drift_on_a_strict_legacy_stdout_still_escapes(monkeypatch):
    """The strict-stream fallback (issue #5573) is unchanged by the value helper."""
    raw, stream = _legacy_stdout(monkeypatch)

    emit_success(_drift("é", _UNENCODABLE), "text", text_renderer=render_rerun_drift)

    assert raw.getvalue().decode("cp1252") == _drift_text("'é'", f"'{_ESCAPED}'")
    assert stream.errors == "strict"


def _labeled_drift(name):
    """A drift entry annotated with the identity of the ``--attest`` check it
    names (issue #5460), whose ``name`` is the drifted value."""
    return {
        "report": "env.json",
        "status": "drifted",
        "drift": [
            {
                "field": "attestation.checks.2.name",
                "committed": "ci",
                "fresh": name,
                "check": {"role": "audit", "check": "command", "name": name},
            }
        ],
    }


def _labeled_drift_text(label, fresh_repr):
    return (
        "report: env.json\nstatus: drifted\n\ndrift:\n"
        f"  attestation.checks.2.name  [audit command {label}]:\n"
        f"      committed: 'ci'\n      fresh:     {fresh_repr}\n"
    )


def test_rerun_drift_escapes_the_check_label_on_an_ascii_surrogateescape_stdout(
    monkeypatch,
):
    """Issue #9718: the ``[role kind identity...]`` label names the drifted
    check, and a check's ``name`` is claimant text too. Printed raw it killed
    the report with ``UnicodeEncodeError`` ahead of the already fitted value
    lines; it is fitted like them, and the field name before it is left
    alone."""
    raw = _stdout_of(monkeypatch, "ascii", "surrogateescape")
    stream = sys.stdout
    result = _labeled_drift("café")
    before = json.dumps(result)

    emit_success(result, "text", text_renderer=render_rerun_drift)

    assert raw.getvalue().decode("ascii") == _labeled_drift_text(
        "caf\\xe9", "'caf\\xe9'"
    )
    assert stream.errors == "surrogateescape"
    assert json.dumps(result) == before


@pytest.mark.parametrize(
    ("encoding", "errors", "shown"),
    [("utf-8", "surrogateescape", "café"), ("ascii", "replace", "caf?")],
)
def test_rerun_drift_check_label_follows_the_stdout_handler(
    monkeypatch, encoding, errors, shown
):
    """As for the values: the label stays readable on a UTF-8 stdout and is
    left to a handler the caller chose (``ascii:replace`` prints ``?``)."""
    raw = _stdout_of(monkeypatch, encoding, errors)

    emit_success(_labeled_drift("café"), "text", text_renderer=render_rerun_drift)

    assert raw.getvalue().decode(encoding) == _labeled_drift_text(shown, f"'{shown}'")


def test_encodable_on_stdout_leaves_what_the_handler_can_encode(monkeypatch):
    """``surrogateescape`` encodes a lone surrogate byte, so it is not escaped
    (the caller's handler decides); ``é`` it cannot encode, so it is."""
    _stdout_of(monkeypatch, "ascii", "surrogateescape")

    assert encodable_on_stdout("a\udc80é\U0001f600") == "a\udc80\\xe9\\U0001f600"
    assert encodable_on_stdout("plain ascii") == "plain ascii"


@pytest.mark.parametrize(
    "encoding", ["shift_jis_2004", "euc_jis_2004", "iso2022_jp_2004"]
)
def test_rerun_drift_keeps_a_sequence_the_codec_encodes_as_a_unit(
    monkeypatch, encoding
):
    """Issue #9706: ``か`` + combining ``゚`` is one code (``82 f5`` on
    ``shift_jis_2004``) only when written together. Next to an emoji the stream
    cannot hold, the pair stays whole and only the emoji is escaped."""
    raw = _stdout_of(monkeypatch, encoding, "surrogateescape")

    emit_success(
        _drift("\u304b\u309a\U0001f600", "ok"), "text", text_renderer=render_rerun_drift
    )

    assert raw.getvalue().decode(encoding) == _drift_text(
        "'\u304b\u309a\\U0001f600'", "'ok'"
    )


def test_rerun_drift_runs_a_caller_registered_handler_once_per_value(monkeypatch):
    """Issue #9706: only ``surrogateescape`` is fitted. A handler the caller
    registered answers the stream's own encode, once per value -- the fallback
    must not call it a second time on a probe it then discards."""
    calls = []

    def count(exc):
        calls.append(exc.object[exc.start : exc.end])
        return str(len(calls)), exc.end

    codecs.register_error("klt-test-9706-count", count)
    raw = _stdout_of(monkeypatch, "ascii", "klt-test-9706-count")

    emit_success(_drift("é", "é"), "text", text_renderer=render_rerun_drift)

    assert calls == ["é", "é"]
    assert raw.getvalue() == _drift_text("'1'", "'2'").encode("ascii")


@pytest.mark.parametrize("errors", ["replace", "backslashreplace", "ignore"])
def test_encodable_on_stdout_leaves_any_other_handler_to_print(monkeypatch, errors):
    _stdout_of(monkeypatch, "ascii", errors)

    assert encodable_on_stdout("é\U0001f600") == "é\U0001f600"


def test_encodable_on_stdout_keeps_a_surrogate_inside_an_unencodable_run(monkeypatch):
    """The encoder reports ``é`` and the byte-surrogate after it as one failing
    span; the surrogate is still something ``surrogateescape`` writes."""
    _stdout_of(monkeypatch, "ascii", "surrogateescape")

    assert encodable_on_stdout("é\udc80") == "\\xe9\udc80"
    assert encodable_on_stdout("\udc80é\udc81😀") == "\udc80\\xe9\udc81\\U0001f600"


def test_encodable_on_stdout_ignores_a_stream_without_an_encoding(monkeypatch):
    """``StringIO`` has no encoding: nothing to fit the text to."""
    monkeypatch.setattr(sys, "stdout", io.StringIO())

    assert encodable_on_stdout("é") == "é"


#: Every Unicode ``Cc`` character: C0, DEL, then C1.
_CONTROLS = "".join(map(chr, (*range(0x20), 0x7F, *range(0x80, 0xA0))))


def test_escaped_shows_each_control_character_as_a_visible_escape():
    """A control character a carried value holds prints as the escape ``repr``
    gives it, whatever the stdout; everything else is left as it is."""
    assert (
        escaped("a\tb\nc\r\x1b[0md\x7f\x85\x9b")
        == "a\\tb\\nc\\r\\x1b[0md\\x7f\\x85\\x9b"
    )
    assert escaped(_CONTROLS) == "".join(repr(char)[1:-1] for char in _CONTROLS)
    assert escaped(_CONTROLS).isascii()
    assert escaped("café.gds 👩\u200d💻") == "café.gds 👩\u200d💻"
    assert escaped("") == ""
    assert escaped(None) == "None"


def test_emit_error_json_shape_and_exit_code(capsys):
    exit_code = emit_error("layers", "file not found: missing.gds", "json")

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error == {
        "schema_version": 1,
        "error": {"command": "layers", "message": "file not found: missing.gds"},
    }


def test_emit_error_code_is_emitted_only_when_set(capsys):
    """Issue #2721: `error.code` is additive -- present when a caller passes
    one, absent (not null) otherwise, and never in the text rendering."""
    assert emit_error("sim", "no capacity", "json", code="batch_no_capacity") == 1
    error = json.loads(capsys.readouterr().err)
    assert error == {
        "schema_version": 1,
        "error": {
            "command": "sim",
            "message": "no capacity",
            "code": "batch_no_capacity",
        },
    }

    emit_error("sim", "no capacity", "json", code=None)
    assert "code" not in json.loads(capsys.readouterr().err)["error"]

    emit_error("sim", "no capacity", "text", code="batch_no_capacity")
    assert capsys.readouterr().err == "klt sim: no capacity\n"


def test_emit_error_text_plain_line(capsys):
    exit_code = emit_error("layers", "file not found: missing.gds", "text")

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "klt layers: file not found: missing.gds\n"


def test_emit_error_exit_code_is_overridable_without_changing_envelope(capsys):
    """A caller-supplied `exit_code` changes only the return value.

    Issue #2029: a usage error a command detects itself (past argparse) still
    owes the documented envelope, but must keep exit 2 rather than collapsing
    into ERROR_EXIT_CODE (1).
    """
    exit_code = emit_error(
        "gen", "a generator name is required", "json", exit_code=EXIT_USAGE_ERROR
    )

    assert exit_code == EXIT_USAGE_ERROR == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {"command": "gen", "message": "a generator name is required"},
    }


def test_emit_error_exit_code_defaults_to_error_exit_code(capsys):
    assert emit_error("layers", "boom", "text") == ERROR_EXIT_CODE == 1
    capsys.readouterr()


def test_render_table_rows_is_a_read_only_sequence():
    """``rows`` is annotated ``Sequence``, not ``list``: the renderer never
    mutates it, and ``list`` is invariant, so every caller passing a
    fixed-arity tuple list tripped mypy (issue #8543)."""
    hints = typing.get_type_hints(render_table)
    assert hints["rows"].__origin__ is collections.abc.Sequence


def test_render_table_accepts_a_tuple_of_rows_like_a_list(capsys):
    rows = (("a", "1"), ("bb", "22"))

    render_table(("name", "n"), rows, left_aligned={0})

    tuple_out = capsys.readouterr().out
    render_table(("name", "n"), list(rows), left_aligned={0})
    assert capsys.readouterr().out == tuple_out


def test_render_check_text_plain_check_list(capsys):
    render_check_text(
        {
            "report": "r.json",
            "status": "drift",
            "checks": [
                {"field": "a", "match": True},
                {"field": "b", "match": False, "expected": "x", "actual": "y"},
            ],
        }
    )

    assert capsys.readouterr().out == (
        "report: r.json\nstatus: drift\n"
        "  [OK] a\n  [DRIFTED] b\n"
        "      expected: x\n      actual:   y\n"
    )


def test_render_check_text_input_not_found_and_advisories(capsys):
    render_check_text(
        {
            "report": "r.json",
            "status": "drift",
            "checks": [
                {
                    "field": "layout_sha",
                    "match": False,
                    "expected": "x",
                    "actual": None,
                    "input_not_found": {
                        "resolved": "/cwd/a.gds",
                        "found_relative_to_report": "/rep/a.gds",
                    },
                }
            ],
            "advisories": [{"field": "engine", "report": "1", "current": "2"}],
        }
    )

    out = capsys.readouterr().out
    assert "actual:   None (input not found: /cwd/a.gds)" in out
    assert "exists relative to the report's own directory (/rep/a.gds)" in out
    assert "  [DRIFT] engine: 1 (report) vs 2 (current)" in out


def test_render_check_text_input_not_found_hint_without_a_report_copy(capsys):
    """Issue #10218: an entry with no report-relative copy to point at (a
    repo-scoped echo outside every checkout, a plain path missing at its cwd
    anchor) prints the entry's own ``hint`` as the note; without a ``hint``
    the line set is exactly what it was."""

    def render(entry):
        capsys.readouterr()
        render_check_text(
            {
                "report": "r.json",
                "status": "drifted",
                "checks": [
                    {
                        "field": "layout_sha",
                        "match": False,
                        "expected": "x",
                        "actual": None,
                        "input_not_found": entry,
                    }
                ],
            }
        )
        return capsys.readouterr().out

    out = render(
        {
            "resolved": "top.gds",
            "found_relative_to_report": None,
            "hint": "the recorded path is repo-scoped",
        }
    )
    assert "actual:   None (input not found: top.gds)" in out
    assert "note:     the recorded path is repo-scoped\n" in out

    bare = render({"resolved": "/gone/a.gds", "found_relative_to_report": None})
    assert "actual:   None (input not found: /gone/a.gds)" in bare
    assert "note:" not in bare
