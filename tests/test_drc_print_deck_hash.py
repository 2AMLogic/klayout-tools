"""``klt drc --print-deck-hash``: the deck a request resolves, without a run
(issue #11421).

The batch job command asks the runner's own klt this before a pinned
``--engine klayout`` deck runs (``tests/test_drc_batch_deck_preflight.py``);
these tests cover the flag itself: the curated answer is ``klt deck hash``'s,
the native one is the resolved script's digest -- the sibling for the sky130A
``feol`` opt-in, the incident's deck -- and nothing ever launches klayout.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from klayout_tools.cli import main
from test_deck_hash_assertion import _assert_setup

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _no_klayout(monkeypatch, calls: list) -> None:
    """Fail if anything launches klayout: a deck hash is resolved, never run."""

    def fake_run(cmd, *args, **kwargs):
        calls.append(list(cmd))
        raise AssertionError(f"klayout launched: {cmd}")

    monkeypatch.setattr("klayout_tools.drc_klayout_launch.subprocess.run", fake_run)


def test_print_deck_hash_curated_matches_deck_hash(capsys) -> None:
    assert main(["deck", "hash", "--deck", "sky130", "--format", "json"]) == 0
    expected = json.loads(capsys.readouterr().out)

    assert (
        main(
            [
                "drc",
                "x.gds",
                "--deck",
                "sky130",
                "--print-deck-hash",
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == expected


def test_print_deck_hash_native_is_the_resolved_files_digest(
    tmp_path, monkeypatch, capsys
) -> None:
    from test_drc_sky130a_feol_sibling_deck import _install

    calls: list = []
    _no_klayout(monkeypatch, calls)
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    root = _install(tmp_path, "sky130A")
    drc = tmp_path / "sky130A" / "libs.tech" / "klayout" / "drc"
    argv = [
        "drc",
        "x.gds",
        "--engine",
        "klayout",
        "--pdk",
        "sky130A",
        "--pdk-root",
        root,
        "--print-deck-hash",
        "--format",
        "json",
    ]

    assert main(argv) == 0
    default = json.loads(capsys.readouterr().out)
    assert default["deck"] == "sky130A.lydrc"
    assert (
        default["content_hash"]
        == "sha256:" + hashlib.sha256((drc / "sky130A.lydrc").read_bytes()).hexdigest()
    )

    assert main([*argv, "--deck-var", "feol=true"]) == 0
    sibling = json.loads(capsys.readouterr().out)
    assert sibling["deck"] == "sky130A_mr.drc"
    assert (
        sibling["content_hash"]
        == "sha256:" + hashlib.sha256((drc / "sky130A_mr.drc").read_bytes()).hexdigest()
    )
    assert calls == []


def test_print_deck_hash_reads_a_request_document_and_ignores_its_other_fields(
    tmp_path, monkeypatch, capsys
) -> None:
    calls: list = []
    _no_klayout(monkeypatch, calls)
    deck = tmp_path / "deck.drc"
    deck.write_text("output 'x'\n", encoding="utf-8")
    doc = tmp_path / "drc.json"
    doc.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": "layout/top.gds",  # need not exist: never read
                "engine": "klayout",
                "deck_file": "deck.drc",
                "expect_deck_hash": "sha256:" + "0" * 64,
                "timeout_s": 7,
                "top": "TOP",
            }
        ),
        encoding="utf-8",
    )

    assert main(["drc", str(doc), "--print-deck-hash", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["deck"] == "deck.drc"
    assert payload["content_hash"].startswith("sha256:")
    assert calls == []


def test_print_deck_hash_text_format(tmp_path, monkeypatch, capsys) -> None:
    deck = tmp_path / "deck.drc"
    deck.write_text("output 'x'\n", encoding="utf-8")
    _no_klayout(monkeypatch, [])

    assert (
        main(
            [
                "drc",
                "x.gds",
                "--engine",
                "klayout",
                "--deck-file",
                str(deck),
                "--print-deck-hash",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert out.startswith("deck: deck.drc\ncontent_hash: sha256:")


@pytest.mark.parametrize(
    "flags",
    [
        ["--check", "x.json"],
        ["--rerun"],
        ["--engine", "both"],
    ],
)
def test_print_deck_hash_refuses_the_other_modes(capsys, flags) -> None:
    """The listing modes are refused by argparse itself, like any other
    positional-combining mode; these reach the command."""
    argv = ["drc", "x.gds", "--deck", "sky130", "--print-deck-hash", "--format", "json"]
    assert main([*argv, *flags]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert flags[0] in message and "not supported with" in message


def test_print_deck_hash_refuses_both_engines_in_request_document(
    tmp_path, capsys
) -> None:
    deck = tmp_path / "deck.drc"
    deck.write_text("output 'x'\n", encoding="utf-8")
    doc = tmp_path / "request.json"
    doc.write_text(
        json.dumps({"file": "x.gds", "engine": "both", "deck_file": deck.name}),
        encoding="utf-8",
    )
    assert main(["drc", str(doc), "--print-deck-hash", "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "--print-deck-hash is not supported with --engine both" in message


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        ([], "argument --deck is required"),
        (["--engine", "klayout", "--deck", "sky130"], "no PDK-native klayout DRC deck"),
    ],
)
def test_print_deck_hash_needs_a_deck(tmp_path, capsys, flags, message) -> None:
    argv = ["drc", "x.gds", "--pdk-root", str(tmp_path), "--print-deck-hash"]
    assert main([*argv, *flags, "--format", "json"]) == 1
    assert message in json.loads(capsys.readouterr().err)["error"]["message"]


def test_print_deck_hash_is_local_whatever_the_backend(
    tmp_path, monkeypatch, capsys
) -> None:
    """The batch job command runs it on the runner, where the backend env is
    not yet forced to local: it must resolve here, never submit a job."""
    from klayout_tools import drc_batch

    def no_submit(*args, **kwargs):
        raise AssertionError("a deck hash resolution submitted a batch job")

    monkeypatch.setattr(drc_batch, "run_drc_batch", no_submit)
    monkeypatch.setenv(drc_batch.BACKEND_ENV, "batch")
    gds, deck = _assert_setup(tmp_path)
    calls: list = []
    _no_klayout(monkeypatch, calls)

    assert (
        main(
            [
                "drc",
                gds,
                "--engine",
                "klayout",
                "--deck-file",
                deck,
                "--print-deck-hash",
                "--backend",
                "batch",
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert "content_hash" in json.loads(capsys.readouterr().out)


def test_print_deck_hash_is_not_a_request_field():
    """It says what to print, not what to check, so it combines with a request
    document instead of conflicting with it."""
    from klayout_tools.cli.parser import create_parser

    args = create_parser().parse_args(["drc", "x.gds", "--print-deck-hash"])
    assert args.print_deck_hash
    assert "print_deck_hash" not in args.request_argv_flags
