"""``klt signoff --attest N --inventory F -o OUT --skip-local-only``: a carried
check's control characters as the text report shows them (issue #10302).

The envelope being refreshed is a committed file, so a contributor's PR can put
a control character in the ``error`` or ``output_tail`` its ``cold_start`` check
carries, and the generate-mode text report printed it raw. Split out of
``test_signoff_attest_local_only_carry.py``, whose fixtures it reuses, to keep
that file under the per-file size ratchet."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from klayout_tools.cli import main
from klayout_tools.cli.signoff_attest_cmd import _print_attestation_text
from klayout_tools.signoff_attest import build_attestation, render_envelope
from test_signoff_attest_local_only_carry import (
    _OK,
    _attest,
    _cold_start,
    _inv,
    _repo,
)

#: What a contributor's PR can put in the committed envelope: an ANSI colour
#: (C0 ESC) in ``error``, and a two-row ``output_tail`` holding a CR and a BEL
#: (C0), a C1 CSI and a DEL. The inventory's ``argv`` and ``documented_argv``
#: carry control characters into the ``[SKIP]`` line the same way.
_ERROR = "gone \x1b[31m"
_TAIL = "line one\r\x07\x9b\nline two\x7f"
_ARGV = [sys.executable, "-c", "import sys; sys.exit(0)", "a\x1b[31mb"]
_DOCUMENTED = ["klt", "sim", "\x9b.spice"]
#: The same values as the text report shows them: one ``|`` row per ``\n``.
_FAILED = (
    f"[FAIL] cold_start tb/a.spice: {sys.executable} -c import sys; sys.exit(0) "
    "a\\x1b[31mb (gone \\x1b[31m) (validates only; documented: klt sim \\x9b.spice)"
)
_ROWS = ["    | line one\\r\\x07\\x9b", "    | line two\\x7f"]
_SKIPPED = (
    "[SKIP] cold_start cold_start: "
    f"{sys.executable} -c import sys; sys.exit(0) "
    "a\\x1b[31mb (local_only, not run; committed outcome: {}) "
    "(validates only; documented: klt sim \\x9b.spice)"
)


def _no_control_characters(text: str) -> bool:
    """True when ``text`` holds no C0, DEL or C1 character but its newlines."""
    return all(c == "\n" or ord(c) >= 0x20 and not 0x7F <= ord(c) < 0xA0 for c in text)


def _control_repo(repo: Path) -> tuple[str, Path]:
    """An inventory whose ``argv`` and ``documented_argv`` hold a control
    character, and the envelope attesting it."""
    inventory = Path(_inv(repo, _ARGV))
    loaded = json.loads(inventory.read_text())
    loaded["testbenches"][0]["cold_start"]["documented_argv"] = _DOCUMENTED
    inventory.write_text(json.dumps(loaded))
    out = repo / "evidence" / "item9.json"
    out.write_text(render_envelope(build_attestation(9, str(inventory))))
    return str(inventory), out


def _fail_carried(out: Path) -> None:
    """Hand-edit the envelope's ``cold_start`` into a failure whose ``error``
    and ``output_tail`` hold control characters."""
    envelope = json.loads(out.read_text())
    _cold_start(envelope).update(
        passed=False, exit_status=127, error=_ERROR, output_tail=_TAIL
    )
    out.write_text(render_envelope(envelope))


def _refresh_text(inventory: str, out: Path) -> int:
    """The refresh ``_attest`` runs, in the text format."""
    return main(
        ["signoff", "--attest", "9", "--inventory", inventory, "-o", str(out)]
        + ["--skip-local-only"]
    )


def test_skip_text_shows_carried_control_characters_as_visible_escapes(
    tmp_path, capsys
):
    """Issue #10302: the carried ``[FAIL]`` line printed its ESC raw, and a
    CR / BEL / C1 / DEL in the carried tail raw, the CR even as a row break of
    its own. Each now shows as the escape ``repr`` gives it, on the rows the
    renderer lays out: one ``|`` row per ``\n`` of the tail."""
    repo = _repo(tmp_path)
    inventory, out = _control_repo(repo)
    _fail_carried(out)
    before = out.read_text()
    capsys.readouterr()

    assert _refresh_text(inventory, out) == 3

    assert out.read_text() == before  # a failing refresh writes nothing
    text = capsys.readouterr().out
    lines = text.splitlines()
    failed = lines.index(_FAILED)
    assert lines[failed + 1 : failed + 3] == _ROWS
    assert _SKIPPED.format("fail") in lines
    assert _no_control_characters(text)


def test_skip_json_keeps_the_carried_control_characters_verbatim(tmp_path, capsys):
    """The JSON is the contract: the same refresh reports the carried values
    as the envelope holds them."""
    repo = _repo(tmp_path)
    inventory, out = _control_repo(repo)
    _fail_carried(out)
    before = out.read_text()

    assert _attest(inventory, out, "--skip-local-only") == 3

    assert out.read_text() == before
    result = json.loads(capsys.readouterr().out)
    carried = _cold_start(result)
    assert carried["error"] == _ERROR
    assert carried["output_tail"] == _TAIL
    assert carried["argv"] == _ARGV
    assert result["skipped_checks"][0]["argv"] == _ARGV
    assert result["skipped_checks"][0]["documented_argv"] == _DOCUMENTED


def test_skip_refresh_writes_the_control_characters_it_shows_escaped(tmp_path, capsys):
    """A passing refresh writes the envelope exactly as before the fix: the
    original strings, byte for byte, with the text report escaped alone."""
    repo = _repo(tmp_path)
    inventory, out = _control_repo(repo)
    (repo / "tb" / "a.spice").write_text("* a changed\n")
    capsys.readouterr()

    assert _refresh_text(inventory, out) == 0

    assert _SKIPPED.format("pass") in capsys.readouterr().out.splitlines()
    written = json.loads(out.read_text())
    assert _cold_start(written)["argv"] == _ARGV
    assert _cold_start(written)["documented_argv"] == _DOCUMENTED
    raw = out.read_text()
    assert "\\u001b[31m" in raw and "\\u009b.spice" in raw
    assert "skipped" not in raw


def test_text_render_fits_each_row_and_rewrites_nothing(tmp_path, capsys):
    """The renderer fits the rows it composes, carried or run, and leaves the
    result it was given -- the JSON and the ``-o`` envelope -- alone."""
    repo = _repo(tmp_path)
    inventory, out = _control_repo(repo)
    _fail_carried(out)
    assert _attest(inventory, out, "--skip-local-only") == 3
    result = json.loads(capsys.readouterr().out)
    result["attestation"]["checks"].append(
        {
            "check": "command",
            "role": "audit",
            "name": "live",
            "argv": _OK,
            "cwd": ".",
            "exit_status": 1,
            "passed": False,
            "output_tail": _TAIL,
        }
    )
    before = json.dumps(result, ensure_ascii=False)

    _print_attestation_text(result)

    assert json.dumps(result, ensure_ascii=False) == before
    text = capsys.readouterr().out
    assert text.splitlines().count(_ROWS[0]) == 2
    assert _no_control_characters(text)
