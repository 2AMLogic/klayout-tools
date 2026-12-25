"""``klt signoff --attest N --inventory F``: the inventory ``description``'s
control characters as the generate-mode text report shows them (issue #10332),
and the bidi, zero-width and separator characters it shows the same way
(issue #10444).

The inventory is a committed file, so a contributor's PR can shape its
``description``, and the text report printed it raw on the ``description:``
line: an ESC drove the terminal, a CR or LF forged report lines, a U+202E
showed the text after it reversed. A separate file from
``test_signoff_attest_description.py``, whose helpers it reuses, to keep that
file under the per-file size ratchet."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.cli._stdout_encoding import escaped
from klayout_tools.cli.signoff_attest_cmd import _print_attestation_text
from klayout_tools.signoff_attest_input import input_line
from test_signoff_attest_description import (
    _attest,
    _inventory,
    _repo,
    _stream,
    _stream_inventory,
)
from test_signoff_attest_local_only_carry_controls import _no_control_characters

#: The disclosure issue #10332 reproduced with: ESC, CR, LF, BEL, BS, NUL
#: (C0), DEL and a C1 CSI, each between two printable characters.
_RAW = "dA\x1b[31mB\rC\nD\x07E\x08F\x00G\x7fH\x9bI"
#: The same value as the text report shows it, on one line.
_SHOWN = "dA\\x1b[31mB\\rC\\nD\\x07E\\x08F\\x00G\\x7fH\\x9bI"
#: Issue #10444: a bidi override, which showed the text after it reversed; a
#: zero-width space; and a line separator, which read as a forged ``[PASS]``
#: row to a reader splitting the report with ``str.splitlines``.
_BIDI = "scope \u202egnp.exe \u200b ok\u2028[PASS] ls end"
#: The same value as the text report shows it, on one line.
_BIDI_SHOWN = "scope \\u202egnp.exe \\u200b ok\\u2028[PASS] ls end"
#: Each disclosure with a character the text report shows as an escape, and
#: what the line shows instead.
_ESCAPED = [(_RAW, _SHOWN), (_BIDI, _BIDI_SHOWN)]
#: A disclosure with no such character: printable non-ASCII and an emoji
#: sequence joined by U+200D, which stays as it is.
_CLEAN = "planning-level geometry; café ✅ レビュー待ち 👩\u200d💻"
#: Item 2 is the stream producer; the others are the inventory producer, item
#: 1 with its own ``input set:`` line.
_ITEMS = [1, 9, 10, 2]


def _argv(repo: Path, item: int, description: str) -> list[str]:
    """``--attest`` argv for ``item``, after writing its inventory with
    ``description`` (at a fixed path per item)."""
    if item == 2:
        inventory = _stream_inventory(repo, description)
        return ["--attest", "2", "--input", _stream(repo), "--inventory", inventory]
    inventory = repo / "attest" / f"item{item}.json"
    inventory.write_text(json.dumps(_inventory(item, description)))
    return ["--attest", str(item), "--inventory", str(inventory)]


def _generate(repo: Path, item: int, description: str, capsys, *extra: str):
    """Run generate mode for ``item`` into a fresh ``-o`` envelope; returns the
    exit status, stdout and the envelope's path."""
    out = repo / "evidence" / f"attested{item}.json"
    out.unlink(missing_ok=True)
    capsys.readouterr()
    status = main(["signoff", *_argv(repo, item, description), "-o", str(out), *extra])
    return status, capsys.readouterr().out, out


def _input_lines(envelope: dict, out: Path, item: int, shown: str) -> list[str]:
    """The three lines the text report gives the bound input, composed from
    the written envelope: the input, the disclosure and the manifest entry."""
    binding = envelope["provenance"]["input"]
    digest = binding["content_hash"]
    if item == 1:
        first = f"input set: {len(binding['paths'])} files ({digest})"
    else:
        label = "stream" if item == 2 else "inventory"
        first = f"{label}: {binding['path']['path']} ({digest})"
    return [
        first,
        f"description: {shown}",
        f"manifest entry: {{file: {out}, content_hash: {digest}}}",
    ]


@pytest.mark.parametrize("item", _ITEMS)
def test_text_shows_description_control_characters_as_visible_escapes(
    tmp_path, capsys, item
):
    """Issue #10332: the ``description:`` line printed the inventory's ESC,
    CR, BEL, BS, NUL, DEL and C1 raw, and its LF as a line break of its own.
    Each now shows as the escape ``repr`` gives it, and the value stays on the
    one line between the input line and the ``manifest entry:`` line."""
    repo = _repo(tmp_path)
    clean_status, _, _ = _generate(repo, item, _CLEAN, capsys)

    status, text, out = _generate(repo, item, _RAW, capsys)

    assert status == clean_status == 0
    envelope = json.loads(out.read_text())
    assert envelope["attestation"]["description"] == _RAW
    lines = text.split("\n")
    assert lines[2:6] == [*_input_lines(envelope, out, item, _SHOWN), ""]
    assert sum(line.startswith("description:") for line in lines) == 1
    assert _no_control_characters(text)


@pytest.mark.parametrize("item", _ITEMS)
def test_text_shows_description_bidi_zero_width_and_separator_as_escapes(
    tmp_path, capsys, item
):
    """Issue #10444: the ``description:`` line printed the inventory's U+202E,
    U+200B and U+2028 raw. Each now shows as the escape ``repr`` gives it, the
    value stays on its one line, and ``str.splitlines`` reads the report as
    the report writes it -- no forged ``[PASS]`` row."""
    repo = _repo(tmp_path)

    status, text, out = _generate(repo, item, _BIDI, capsys)

    assert status == 0
    envelope = json.loads(out.read_text())
    assert envelope["attestation"]["description"] == _BIDI
    lines = text.split("\n")
    assert lines[2:6] == [*_input_lines(envelope, out, item, _BIDI_SHOWN), ""]
    assert text.splitlines()[2:5] == lines[2:5]
    assert not any(line.startswith("[PASS] ls") for line in text.splitlines())
    assert _no_control_characters(text)


@pytest.mark.parametrize("item", _ITEMS)
def test_text_prints_a_clean_description_and_its_neighbours_unchanged(
    tmp_path, capsys, item
):
    """The input line, the ``manifest entry:`` line and a disclosure holding
    no escaped character print as before: printable non-ASCII included, and
    the U+200D of an emoji sequence stays in place."""
    repo = _repo(tmp_path)

    status, text, out = _generate(repo, item, _CLEAN, capsys)

    assert status == 0
    envelope = json.loads(out.read_text())
    assert text.split("\n")[2:6] == [*_input_lines(envelope, out, item, _CLEAN), ""]


@pytest.mark.parametrize("item", _ITEMS)
@pytest.mark.parametrize("raw", [_RAW, _BIDI])
def test_json_and_envelope_keep_the_description_verbatim(tmp_path, capsys, item, raw):
    """The JSON is the contract: the same run reports the disclosure as the
    inventory holds it, and writes it to the ``-o`` envelope the same way."""
    repo = _repo(tmp_path)

    status, text, out = _generate(repo, item, raw, capsys, "--format", "json")

    assert status == 0
    assert json.loads(text)["attestation"]["description"] == raw
    written = out.read_text()
    assert json.loads(written)["attestation"]["description"] == raw
    assert f'"description": {json.dumps(raw)}' in written


@pytest.mark.parametrize("raw, shown", _ESCAPED)
def test_text_render_rewrites_nothing(tmp_path, capsys, raw, shown):
    """The renderer fits the value it prints and leaves the result it was
    given -- the JSON and the ``-o`` envelope -- alone."""
    repo = _repo(tmp_path)
    _, text, _ = _generate(repo, 10, raw, capsys, "--format", "json")
    result = json.loads(text)
    before = json.dumps(result, ensure_ascii=False)

    _print_attestation_text(result)

    assert json.dumps(result, ensure_ascii=False) == before
    printed = capsys.readouterr().out
    assert f"description: {shown}\n" in printed
    assert _no_control_characters(printed)


@pytest.mark.parametrize("raw, shown", _ESCAPED)
def test_input_line_fits_the_disclosure_alone(tmp_path, raw, shown):
    """``show`` is given the disclosure, never the composed line, so the line
    breaks ``input_line`` writes itself stay line breaks; without ``show`` the
    summary carries the disclosure as it is."""
    repo = _repo(tmp_path)
    result = _attest(repo, 10, raw)
    result["manifest_entry"] = {"file": "evidence/item10.json", "content_hash": "h"}
    shown_values: list[str] = []

    def show(value: str) -> str:
        shown_values.append(value)
        return "<fitted>"

    first, described, entry = input_line(result, 2, show).split("\n")

    assert shown_values == [raw]
    assert described == "description: <fitted>"
    plain = input_line(result, 2)
    assert plain == f"{first}\ndescription: {raw}\n{entry}"
    assert input_line(result, 2, escaped) == f"{first}\ndescription: {shown}\n{entry}"


def test_input_line_without_a_disclosure_never_calls_show(tmp_path):
    """A description-less result has no ``description:`` line to fit."""
    repo = _repo(tmp_path)
    result = _attest(repo, 10)

    def show(value: str) -> str:
        raise AssertionError(f"nothing to fit, got {value!r}")

    assert input_line(result, 2, show) == input_line(result, 2)
    assert "description:" not in input_line(result, 2, show)
