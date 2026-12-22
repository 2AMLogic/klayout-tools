"""Regressions for JSON decoder limits in verbs that decode their own input
(issue #10463).

CPython's JSON decoder fails in two ways that are not a
``json.JSONDecodeError``: a document nested past the interpreter's recursion
budget raises ``RecursionError``, and an integer literal longer than
``sys.get_int_max_str_digits()`` (4300 by default) raises a plain
``ValueError``. #6233 and #10451 closed both for the shared ``_paths``
loaders. The verbs here decode with their own ``json.load``/``json.loads``
and caught only ``JSONDecodeError``, so either document escaped as a
traceback instead of the error envelope ``docs/json-contract.md`` promises.

Like ``test_request_loading_errors.py``, these pin the envelope and the
caller's own error class, not the message wording. The one exception is the
inline-request message: its *length* is pinned, because it used to quote the
whole inline value back.
"""

from __future__ import annotations

import io
import json
import sys

import klayout.db as kdb
import pytest

from klayout_tools import (
    drc,
    formal,
    layout_plan,
    synthesize,
)
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_mutation_proposals as fv_proposals
from klayout_tools._paths import load_request_arg, load_request_json
from klayout_tools._text import INLINE_EXCERPT_LIMIT, inline_excerpt
from klayout_tools.cli import main
from test_synthesize import (
    _base_request,
    _setup_success_env,
    _stub_yosys_success,
    _write_request,
)

_DEPTH = 1_000_000


@pytest.fixture(scope="module")
def too_deep():
    """``{"x": [[[...]]]}`` nested 1,000,000 levels. The depth a decoder
    tolerates varies with the Python version and the stack it has left, so
    the fixture checks this one really is past it."""
    document = '{"x": ' + "[" * _DEPTH + "]" * _DEPTH + "}"
    with pytest.raises(RecursionError):
        json.loads(document)
    return document


@pytest.fixture(scope="module")
def long_int():
    """``{"x": <5001 digits>}``: valid JSON syntax that ``json`` still
    refuses, with a ``ValueError`` that is not a ``JSONDecodeError``."""
    if not hasattr(sys, "get_int_max_str_digits"):
        pytest.skip("this Python has no integer string conversion limit")
    document = '{"x": ' + "9" * 5001 + "}"
    with pytest.raises(ValueError) as excinfo:
        json.loads(document)
    assert not isinstance(excinfo.value, json.JSONDecodeError)
    return document


@pytest.fixture(params=["too_deep", "long_int"])
def undecodable(request):
    """Each document the decoder rejects without a ``JSONDecodeError``."""
    return request.getfixturevalue(request.param)


def _empty_gds(tmp_path) -> str:
    """A layout for ``klt drc`` to be pointed at. ``--waivers`` is read
    before the layout, so its content never matters here."""
    layout = kdb.Layout()
    layout.create_cell("TOP")
    path = tmp_path / "top.gds"
    layout.write(str(path))
    return str(path)


# --------------------------------------------------------------------------- #
# CLI surface: exit 1, one envelope on stderr, nothing on stdout
# --------------------------------------------------------------------------- #

#: ``(argv up to the document, how the document is passed)``.
_CLI_CASES = [
    pytest.param(["formal"], "file", id="formal-file"),
    pytest.param(["eval"], "stdin", id="eval-stdin"),
    pytest.param(["eval"], "inline", id="eval-inline"),
    pytest.param(["signoff"], "file", id="signoff-file"),
    pytest.param(["signoff"], "stdin", id="signoff-stdin"),
    pytest.param(["signoff", "--manifest"], "file", id="signoff-manifest-file"),
    pytest.param(["signoff", "--manifest"], "stdin", id="signoff-manifest-stdin"),
    pytest.param(
        ["drc", "<gds>", "--deck", "sky130", "--waivers"], "file", id="drc-waivers"
    ),
    # Both documents are validated before the baseline runs, so an empty
    # request is enough to reach the proposals file.
    pytest.param(
        ["functional-verification", "{}", "--mutations"],
        "file",
        id="functional-verification-mutations",
    ),
]


@pytest.mark.parametrize(("argv", "source"), _CLI_CASES)
def test_cli_undecodable_json_emits_one_error_envelope(
    argv, source, undecodable, tmp_path, monkeypatch, capsys
):
    argv = [_empty_gds(tmp_path) if arg == "<gds>" else arg for arg in argv]
    document_arg = undecodable
    if source == "file":
        path = tmp_path / "document.json"
        path.write_text(undecodable, encoding="utf-8")
        document_arg = str(path)
    elif source == "stdin":
        monkeypatch.setattr(sys, "stdin", io.StringIO(undecodable))
        document_arg = "-"

    exit_code = main([*argv, document_arg, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    # The whole of stderr is one JSON document: an envelope and no traceback.
    error = json.loads(captured.err)["error"]
    assert error["command"] == argv[0]
    assert len(error["message"]) < 1_000


# --------------------------------------------------------------------------- #
# library surface: the caller's own error class
# --------------------------------------------------------------------------- #


def _write(tmp_path, document: str) -> str:
    path = tmp_path / "document.json"
    path.write_text(document, encoding="utf-8")
    return str(path)


def test_formal_load_request_raises_formalerror(undecodable, tmp_path):
    with pytest.raises(formal.FormalError, match="not valid JSON"):
        formal.load_request(_write(tmp_path, undecodable))


def test_drc_load_waivers_raises_drcerror(undecodable, tmp_path):
    with pytest.raises(drc.DrcError, match="not valid JSON"):
        drc.load_waivers(_write(tmp_path, undecodable))


def test_synthesize_read_stats_raises_synthesizeerror(undecodable, tmp_path):
    """Report a damaged Yosys stats file as a synthesis error."""
    with pytest.raises(synthesize.SynthesizeError, match="not valid JSON"):
        synthesize._read_stats(_write(tmp_path, undecodable), "top")


@pytest.mark.usefixtures("real_build_identity_git")
def test_run_synthesize_baseline_response_path_undecodable_json(
    undecodable, tmp_path, monkeypatch
):
    _setup_success_env(tmp_path, monkeypatch)
    _stub_yosys_success(monkeypatch)
    (tmp_path / "bad.json").write_text(undecodable, encoding="utf-8")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(baseline={"response_path": "bad.json"}),
    )

    with pytest.raises(synthesize.SynthesizeError, match="is not valid JSON"):
        synthesize.run_synthesize(request_path)


def test_layout_plan_json_raises_usage_error(undecodable):
    """``validate_layout_plan_json`` is a documented Python entry point that
    no ``klt`` verb reaches (``docs/cli/layout-plan.md``)."""
    with pytest.raises(layout_plan.LayoutPlanUsageError, match="not valid JSON"):
        layout_plan.validate_layout_plan_json(undecodable)


def test_mutation_proposals_file_raises_functionalverificationerror(
    undecodable, tmp_path
):
    with pytest.raises(fv.FunctionalVerificationError, match="not valid JSON"):
        fv_proposals.load_mutation_proposals(_write(tmp_path, undecodable))


# --------------------------------------------------------------------------- #
# the inline-request message quotes a bounded prefix of the value
# --------------------------------------------------------------------------- #


class _LoaderError(Exception):
    """Stand-in for a caller's own error class (``DrcError`` et al.)."""


def _unterminated(length: int) -> str:
    """Invalid inline JSON of exactly ``length`` characters. The decoder
    reports where the string *starts*, so its own text does not depend on
    ``length``."""
    head = '{"x": "'
    return head + "a" * (length - len(head))


def test_inline_excerpt_leaves_a_short_value_alone():
    assert inline_excerpt("missing.json") == "missing.json"
    at_limit = "a" * INLINE_EXCERPT_LIMIT
    assert inline_excerpt(at_limit) == at_limit


def test_inline_excerpt_truncates_a_long_value_to_a_marked_prefix():
    value = "a" * INLINE_EXCERPT_LIMIT + "b" * 50
    excerpt = inline_excerpt(value)
    assert excerpt.startswith("a" * INLINE_EXCERPT_LIMIT)
    assert "b" not in excerpt
    assert excerpt != value[:INLINE_EXCERPT_LIMIT]  # the cut is marked
    assert len(excerpt) == len(inline_excerpt(value * 100))


def _shared_inline_message(value: str) -> str:
    with pytest.raises(_LoaderError) as excinfo:
        load_request_arg(
            value,
            error_cls=_LoaderError,
            required_fields=(),
            load_request_fn=load_request_json,
        )
    return str(excinfo.value)


def test_shared_inline_request_message_stops_growing_with_the_value():
    shorter = _shared_inline_message(_unterminated(10_000))
    longer = _shared_inline_message(_unterminated(100_000))
    assert len(shorter) == len(longer) < 1_000
    assert "nor valid inline JSON" in longer
    assert '{"x": "aaa' in longer  # still shows how the value starts


def test_shared_inline_request_message_quotes_a_short_value_whole():
    message = _shared_inline_message("no-such-request.json")
    assert "request 'no-such-request.json' is neither an existing file" in message


@pytest.mark.parametrize("verb", ["formal", "eval"])
def test_cli_inline_request_message_stops_growing_with_the_value(verb, capsys):
    """``formal`` uses the shared loader's message and ``eval`` its own copy
    of it; both echoed all 100,000 characters."""
    lengths = []
    for length in (10_000, 100_000):
        assert main([verb, _unterminated(length), "--format", "json"]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        error = json.loads(captured.err)["error"]
        assert error["command"] == verb
        assert "nor valid inline JSON" in error["message"]
        lengths.append(len(error["message"]))
    assert lengths[0] == lengths[1] < 1_000
