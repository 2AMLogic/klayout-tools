"""An unstated ``timeout_s`` under ``klt drc --backend batch`` (issue #11420).

``--timeout-s``'s parser default is ``None``, never the local 300 s, so the
batch path can tell an unstated deck budget from a stated ``300``. A stated
one reaches the runner unchanged; an unstated one under ``--engine klayout``
or ``both`` is derived from ``--batch-timeout-s``
(``drc_batch.derived_deck_timeout_s``) before the request is packed. Before,
the local default travelled instead and a large layout died five minutes in,
after the capacity wait, with advice naming a flag the request-document form
refuses. Locally nothing changes: the budget still resolves to 300 s.

The runner never executes here: the launch is made to fail, so the uploaded
``request.json`` -- exactly what the runner would run -- is what is asserted.
Shares ``tests/test_drc_batch.py``'s fixtures.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import drc, drc_klayout_launch
from klayout_tools import drc_batch as db
from klayout_tools.cli import _drc_list_categories, drc_cmd, main
from klayout_tools.cli.parser import create_parser
from klayout_tools.drc import DrcError
from test_drc_batch import _argv, _git, _run
from test_drc_batch import fake as fake
from test_drc_batch import repo as repo

_DOCS = Path(__file__).resolve().parent.parent / "docs" / "cli" / "drc.md"
_SHARE = f"{db.DECK_TIMEOUT_SHARE:.0%}"
_LOCAL_DEFAULT = 300.0
_DECK_FIELDS = {"engine": "klayout", "deck_file": "deck.drc", "pdk": "sky130A"}


class _Captured(Exception):
    """Raised by a spy that stands for the klayout launch."""


@pytest.fixture
def deck(repo) -> Path:
    """A git-tracked native deck under the batch root."""
    path = repo / "deck.drc"
    path.write_text("# deck\n", encoding="utf-8")
    _git(repo, "add", "deck.drc")
    return path


@pytest.fixture
def no_launch(fake) -> None:
    """The fleet refuses the launch, after the upload: nothing runs."""
    fake.failures["launch"] = fake_completed(returncode=75, stderr="no capacity")


def _sent(fake) -> dict:
    """The ``request.json`` member of the uploaded tree: the runner's input."""
    with tarfile.open(fake.uploads[db.BATCH_TREE_FILENAME]) as archive:
        member = archive.extractfile(db.BATCH_REQUEST_FILENAME)
        assert member is not None
        return json.loads(member.read())


def _klayout_argv(repo, deck, *extra: str) -> list[str]:
    """The flag form, ``--backend batch`` unless ``extra`` says otherwise."""
    return _argv(
        repo / "layout" / "reference.gds",
        "--backend",
        "batch",
        "--engine",
        "klayout",
        "--deck-file",
        str(deck),
        "--format",
        "json",
        *extra,
    )


def _doc(repo, **fields) -> Path:
    """The request-document form of the same run, with ``fields`` over it."""
    path = repo / "drc.json"
    path.write_text(
        json.dumps(
            {
                "schema": drc.REQUEST_SCHEMA,
                "file": "layout/reference.gds",
                **_DECK_FIELDS,
                **fields,
            }
        ),
        encoding="utf-8",
    )
    return path


def _doc_argv(doc: Path, *extra: str) -> list[str]:
    return ["drc", str(doc), "--backend", "batch", "--format", "json", *extra]


def _assert_derived(sent: dict, batch_timeout_s: float) -> None:
    """Not the local default; strictly below, and following, the job bound."""
    assert sent["timeout_s"] == db.derived_deck_timeout_s(batch_timeout_s)
    assert sent["timeout_s"] == pytest.approx(db.DECK_TIMEOUT_SHARE * batch_timeout_s)
    assert 0 < sent["timeout_s"] < batch_timeout_s
    assert sent["timeout_s"] != _LOCAL_DEFAULT


# --------------------------------------------------------------------------- #
# Unstated: derived from --batch-timeout-s, never the local 300 s
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("batch_timeout_s", "bound"),
    [(None, db.DEFAULT_TIMEOUT_S), ("400", 400.0), ("3480", 3480.0)],
)
def test_unstated_timeout_s_is_derived_from_the_batch_timeout(
    repo, deck, fake, capsys, no_launch, batch_timeout_s, bound
) -> None:
    """The default bound, a lower one (not padded back up to a share of the
    default) and the largest the default ceiling admits."""
    extra = [] if batch_timeout_s is None else ["--batch-timeout-s", batch_timeout_s]
    rc, error = _run(capsys, _klayout_argv(repo, deck, *extra))
    assert rc == 1 and error["error"]["code"] == "batch_no_capacity"
    _assert_derived(_sent(fake), bound)


@pytest.mark.parametrize("engine", ["klayout", "both"])
def test_unstated_timeout_s_in_a_request_document_is_derived_too(
    repo, deck, fake, capsys, no_launch, engine
) -> None:
    rc, error = _run(capsys, _doc_argv(_doc(repo, engine=engine)))
    assert rc == 1 and error["error"]["code"] == "batch_no_capacity"
    sent = _sent(fake)
    assert sent["engine"] == engine
    _assert_derived(sent, db.DEFAULT_TIMEOUT_S)


def test_unstated_timeout_s_follows_a_document_batch_timeout_via_the_flag(
    repo, deck, fake, capsys, no_launch
) -> None:
    """``--batch-timeout-s`` stays a batch-side flag beside a document."""
    rc, _ = _run(capsys, _doc_argv(_doc(repo), "--batch-timeout-s", "500"))
    assert rc == 1
    _assert_derived(_sent(fake), 500.0)


def test_env_selected_backend_derives_too(
    repo, deck, fake, capsys, monkeypatch, no_launch
) -> None:
    monkeypatch.setenv(db.BACKEND_ENV, "batch")
    argv = _klayout_argv(repo, deck)
    at = argv.index("--backend")
    del argv[at : at + 2]
    rc, _ = _run(capsys, argv)
    assert rc == 1
    _assert_derived(_sent(fake), db.DEFAULT_TIMEOUT_S)


# --------------------------------------------------------------------------- #
# Stated: forwarded unchanged, 300 included
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["300", "900", "0.5"])
def test_a_stated_timeout_s_reaches_the_runner_unchanged(
    repo, deck, fake, capsys, no_launch, value
) -> None:
    rc, _ = _run(capsys, _klayout_argv(repo, deck, "--timeout-s", value))
    assert rc == 1
    assert _sent(fake)["timeout_s"] == float(value)


@pytest.mark.parametrize("value", [300, 300.0, 900])
def test_a_stated_timeout_s_in_a_request_document_reaches_the_runner_unchanged(
    repo, deck, fake, capsys, no_launch, value
) -> None:
    rc, _ = _run(capsys, _doc_argv(_doc(repo, timeout_s=value)))
    assert rc == 1
    assert _sent(fake)["timeout_s"] == float(value)


def test_a_stated_timeout_s_above_the_batch_timeout_is_still_submitted(
    repo, deck, fake, capsys, no_launch
) -> None:
    """Refusing it is optional (issue #11420); today it is forwarded."""
    rc, _ = _run(
        capsys,
        _klayout_argv(repo, deck, "--timeout-s", "9000", "--batch-timeout-s", "600"),
    )
    assert rc == 1 and fake.uploads
    assert _sent(fake)["timeout_s"] == 9000.0


# --------------------------------------------------------------------------- #
# The curated engine gains nothing
# --------------------------------------------------------------------------- #


def test_curated_engine_sends_no_timeout_s_when_unstated(
    repo, fake, capsys, no_launch
) -> None:
    rc, _ = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds", "--backend", "batch", "--format", "json"
        ),
    )
    assert rc == 1
    assert "timeout_s" not in _sent(fake)


def test_curated_engine_forwards_a_stated_timeout_s_without_refusal(
    repo, fake, capsys, no_launch
) -> None:
    rc, _ = _run(
        capsys,
        _argv(
            repo / "layout" / "reference.gds",
            "--backend",
            "batch",
            "--timeout-s",
            "900",
            "--format",
            "json",
        ),
    )
    assert rc == 1
    assert _sent(fake)["timeout_s"] == 900.0


# --------------------------------------------------------------------------- #
# Local: still 300 s
# --------------------------------------------------------------------------- #


def _capture_launch(monkeypatch, module, name: str) -> dict:
    seen: dict = {}

    def spy(*args, **kwargs):
        seen.update(kwargs)
        raise _Captured

    monkeypatch.setattr(module, name, spy)
    return seen


def _local_argv(repo, deck, *extra: str) -> list[str]:
    return [
        "drc",
        str(repo / "layout" / "reference.gds"),
        "--deck-file",
        str(deck),
        "--format",
        "json",
        *extra,
    ]


def _inline_doc(repo, deck, **fields) -> str:
    return json.dumps(
        {
            "schema": drc.REQUEST_SCHEMA,
            "file": str(repo / "layout" / "reference.gds"),
            "engine": "klayout",
            "deck_file": str(deck),
            **fields,
        }
    )


def test_parser_default_is_unstated_not_the_local_default(tmp_path) -> None:
    parser = create_parser()
    argv = ["drc", "x.gds", "--engine", "klayout", "--deck-file", "deck.drc"]
    assert parser.parse_args(argv).timeout_s is None
    assert parser.parse_args([*argv, "--timeout-s", "300"]).timeout_s == _LOCAL_DEFAULT
    doc = parser.parse_args(
        ["drc", _inline_doc(tmp_path, tmp_path / "deck.drc"), "--format", "json"]
    )
    assert drc_cmd._apply_request(doc).timeout_s is None
    stated = parser.parse_args(
        [
            "drc",
            _inline_doc(tmp_path, tmp_path / "deck.drc", timeout_s=300),
            "--format",
            "json",
        ]
    )
    assert drc_cmd._apply_request(stated).timeout_s == _LOCAL_DEFAULT


def test_local_klayout_run_still_launches_with_the_300_s_default(
    repo, deck, monkeypatch
) -> None:
    seen = _capture_launch(monkeypatch, drc_cmd, "run_drc_klayout_engine_repeated")
    with pytest.raises(_Captured):
        main(_local_argv(repo, deck, "--engine", "klayout"))
    assert seen["timeout_s"] == _LOCAL_DEFAULT


def test_local_klayout_run_forwards_a_stated_timeout_s(repo, deck, monkeypatch) -> None:
    seen = _capture_launch(monkeypatch, drc_cmd, "run_drc_klayout_engine_repeated")
    with pytest.raises(_Captured):
        main(_local_argv(repo, deck, "--engine", "klayout", "--timeout-s", "42"))
    assert seen["timeout_s"] == 42.0


def test_local_crosscheck_hands_the_native_engine_the_300_s_default(
    repo, deck, monkeypatch
) -> None:
    seen = _capture_launch(monkeypatch, drc_cmd, "run_drc_crosscheck")
    with pytest.raises(_Captured):
        main(_local_argv(repo, deck, "--engine", "both", "--deck", "sky130"))
    assert seen["native_kwargs"]["timeout_s"] == _LOCAL_DEFAULT


def test_local_rule_category_listing_still_runs_the_deck_at_300_s(
    repo, deck, monkeypatch
) -> None:
    seen = _capture_launch(
        monkeypatch, _drc_list_categories, "list_klayout_deck_rule_categories"
    )
    with pytest.raises(_Captured):
        main(
            [
                "drc",
                "--engine",
                "klayout",
                "--deck-file",
                str(deck),
                "--list-rule-categories",
                "--format",
                "json",
            ]
        )
    assert seen["timeout_s"] == _LOCAL_DEFAULT


def test_a_stated_timeout_s_beside_a_document_is_the_usual_conflict(
    repo, deck, capsys
) -> None:
    """``--timeout-s 300`` beside a request document used to slip through
    the mutual-exclusion check only because it equalled the parser default.
    It is a stated input now, and refused like any other."""
    rc, error = _run(
        capsys,
        ["drc", _inline_doc(repo, deck), "--timeout-s", "300", "--format", "json"],
    )
    assert rc == 1
    assert "mutually exclusive" in error["error"]["message"]
    assert "--timeout-s" in error["error"]["message"]


def test_list_rules_rejects_an_explicit_300_second_timeout(capsys) -> None:
    rc = main(["drc", "--list-rules", "--deck", "sky130", "--timeout-s", "300"])
    assert rc == 1
    message = capsys.readouterr().err
    assert "--list-rules takes only --deck; also given: --timeout-s" in message


# --------------------------------------------------------------------------- #
# The error, the help and the docs
# --------------------------------------------------------------------------- #


def test_deck_timeout_error_names_the_flag_and_the_request_field(monkeypatch) -> None:
    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["klayout"], timeout=7.5)

    monkeypatch.setattr(drc_klayout_launch.subprocess, "run", timed_out)
    with pytest.raises(DrcError) as info:
        drc_klayout_launch.launch_klayout_deck(
            "klayout",
            "deck.drc",
            input_path="in.gds",
            report_path="report.lyrdb",
            timeout_s=7.5,
        )
    message = str(info.value)
    assert "klayout did not complete within 7.5s" in message
    assert "--timeout-s" in message and "timeout_s" in message


def _prose(text: str) -> str:
    """Text with each run of whitespace folded to one space."""
    return " ".join(text.split())


def test_help_and_docs_describe_the_derived_deck_budget() -> None:
    """What a caller sizes a deck budget from, checked against the constant
    the budget is computed from."""
    subparsers = next(
        action
        for action in create_parser()._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    flags = {
        action.dest: action
        for action in subparsers.choices["drc"]._actions
        if action.dest in ("timeout_s", "batch_timeout_s")
    }
    assert flags["timeout_s"].default is None
    docs = _prose(_DOCS.read_text(encoding="utf-8"))
    # The raw strings: argparse expands ``%%`` to ``%`` when rendering.
    helps = {dest: _prose(a.help).replace("%%", "%") for dest, a in flags.items()}
    for help_text in helps.values():
        assert _SHARE in help_text
    assert "--batch-timeout-s" in helps["timeout_s"]
    assert "Default: 300 locally" in helps["timeout_s"]
    bullet = docs.partition("**The deck budget under batch**")[2].partition(" - **")[0]
    for text in (helps["timeout_s"], bullet):
        assert _SHARE in text
        assert "300" in text
    assert "`300` included" in bullet
    assert "--repeat" in bullet and "--negative-control" in bullet
    assert "keeps its local meaning" not in docs
