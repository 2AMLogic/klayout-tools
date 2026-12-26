"""A ``$PDK_ROOT/`` token in ``klt drc``'s ``--deck-file`` (issue #11018).

A ``klayout``-engine report records the deck it ran as ``$PDK_ROOT/<relative>``
(issue #8493, ``tests/test_drc_deck_pdk_token.py``) and ``--check`` places that
token again on the verifying host. This is the input side: a PDK-native deck
that is not the one ``--pdk`` resolves -- sky130A's sibling ``sky130A_mr.drc``
here -- can be *named* the same way, so no invocation carries one machine's
install path. The token is placed against ``--pdk-root`` alone when given, else
by the host order ``--check`` already uses (``$PDK_ROOT``, then the store
install of the variant the token names). Every mode that shares the native
deck resolver accepts it -- ``--engine klayout``, ``--engine both``,
``--list-rule-categories`` -- and so does the ``--check --deck-file`` override.
Other ``$VAR``s keep their rules. The request-document form is
``tests/test_drc_request_deck_file_pdk_root_token.py``.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import (
    isolate_pdk_search_space,
    scrub_pdk_search_space,
)
from klayout_tools import drc_klayout_selection, pdk
from klayout_tools.cli import main
from klayout_tools.cli._drc_native import resolve_native_deck
from klayout_tools.drc import REQUEST_SCHEMA
from klayout_tools.pdk_root_token import (
    canonical_pdk_root_token,
    place_pdk_root_token,
)
from test_drc_batch import fake as fake
from test_drc_batch import repo as repo
from test_drc_klayout_engine import _stub_klayout_drc_subprocess, _write_gds
from test_drc_list_rule_categories_stubbed import _categories_rdb

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

VARIANT = "sky130A"
RELATIVE = f"{VARIANT}/libs.tech/klayout/tech/drc/sky130A_mr.drc"
TOKEN = f"$PDK_ROOT/{RELATIVE}"
BRACED_TOKEN = "${PDK_ROOT}/" + RELATIVE
TOKENS = pytest.mark.parametrize(
    "token", [TOKEN, BRACED_TOKEN], ids=["plain", "braced"]
)


def _install(path: Path, sibling: str = "# sibling deck\n") -> Path:
    """A ``sky130A`` install holding its variant-named deck and the sibling
    deck beside it; the install root."""
    decks = path / VARIANT / "libs.tech/klayout/tech/drc"
    decks.mkdir(parents=True)
    (decks / "sky130A.lydrc").write_text("# variant-named deck\n", encoding="utf-8")
    (decks / "sky130A_mr.drc").write_text(sibling, encoding="utf-8")
    return path


@pytest.fixture
def launches(tmp_path, monkeypatch) -> list[list[str]]:
    """An empty PDK search space, no ``$PDK_ROOT``, and the ``klayout``
    subprocess stubbed so every deck launch is recorded and declares no rule
    (a run therefore exits 4: ``coverage_unknown``)."""
    isolate_pdk_search_space(monkeypatch, tmp_path)
    monkeypatch.setattr(drc_klayout_selection, "_registry", lambda *args: None)
    commands: list[list[str]] = []
    _stub_klayout_drc_subprocess(monkeypatch, captured_cmds=commands)
    return commands


def _deck_launched(commands: list[list[str]]) -> str:
    """The ``-r`` argument of the one deck launch."""
    (command,) = commands
    return command[command.index("-r") + 1]


def _run(capsys, *argv: str) -> tuple[int, dict]:
    """``klt drc *argv --format json``: the exit code and the JSON envelope,
    the report on stdout or the error on stderr. A drifted ``--check`` prints
    a note after its JSON, so stdout is read up to the end of the envelope."""
    code = main(["drc", *argv, "--format", "json"])
    captured = capsys.readouterr()
    if code == 1:
        return code, json.loads(captured.err)
    return code, json.JSONDecoder().raw_decode(captured.out)[0]


def _args(deck_file: str, pdk_root: str | None = None) -> argparse.Namespace:
    return argparse.Namespace(
        deck_file=deck_file,
        deck_var=None,
        deck=None,
        min_klayout_version=None,
        pdk=None,
        pdk_root=pdk_root,
    )


# --------------------------------------------------------------------------- #
# The resolver and the two helpers it is built from
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("$PDK_ROOT", "$PDK_ROOT"),
        ("${PDK_ROOT}", "$PDK_ROOT"),
        (TOKEN, TOKEN),
        (BRACED_TOKEN, TOKEN),
        ("${PDK_ROOT}mr.drc", None),
        ("$PDK_ROOT_FD/x.drc", None),
        ("decks/$PDK_ROOT/x.drc", None),
        ("~/pdk/x.drc", None),
        ("", None),
        (None, None),
        (7, None),
    ],
)
def test_canonical_pdk_root_token(value, expected):
    assert canonical_pdk_root_token(value) == expected


def test_place_pdk_root_token_leaves_every_other_value_alone(tmp_path):
    for value in ("/abs/x.drc", "rel/x.drc", "$PDK_ROOT_FD/x.drc", "~/x.drc"):
        assert place_pdk_root_token(value, str(tmp_path)) == value
        assert place_pdk_root_token(value) == value


def test_place_pdk_root_token_without_any_root_returns_the_token(tmp_path, monkeypatch):
    scrub_pdk_search_space(monkeypatch)
    assert place_pdk_root_token(BRACED_TOKEN) == TOKEN
    assert place_pdk_root_token(TOKEN, "") == TOKEN


def test_pinned_root_places_the_token_and_ignores_the_host(tmp_path, monkeypatch):
    scrub_pdk_search_space(monkeypatch)
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "elsewhere"))
    pinned = tmp_path / "pinned"
    assert place_pdk_root_token(BRACED_TOKEN, str(pinned)) == str(pinned / RELATIVE)
    expanded = os.path.expanduser("~/pinned")
    assert place_pdk_root_token(TOKEN, "~/pinned") == os.path.join(expanded, RELATIVE)


def test_host_roots_place_the_token_in_their_order(tmp_path, monkeypatch):
    """``$PDK_ROOT`` is offered first and the store install of the variant the
    token names second: a copy under ``$PDK_ROOT`` wins, and a root without
    the deck falls through to the store."""
    scrub_pdk_search_space(monkeypatch)
    store = _install(tmp_path / "store")
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(store)])
    assert place_pdk_root_token(BRACED_TOKEN) == str(store / RELATIVE)

    env = tmp_path / "env"
    monkeypatch.setenv("PDK_ROOT", str(env))
    assert place_pdk_root_token(TOKEN) == str(store / RELATIVE)
    _install(env)
    assert place_pdk_root_token(TOKEN) == str(env / RELATIVE)


def test_resolver_places_a_token_deck_file(tmp_path, monkeypatch):
    scrub_pdk_search_space(monkeypatch)
    root = _install(tmp_path / "pdk")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "elsewhere"))

    deck_file, deck_vars, min_version, native = resolve_native_deck(
        _args(BRACED_TOKEN, str(root))
    )
    assert deck_file == str(root / RELATIVE)
    assert (deck_vars, min_version, native) == ({}, None, None)

    monkeypatch.setenv("PDK_ROOT", str(root))
    assert resolve_native_deck(_args(TOKEN))[0] == str(root / RELATIVE)

    (root / RELATIVE).unlink()
    assert resolve_native_deck(_args(TOKEN, str(root)))[0] == str(root / RELATIVE)


def test_resolver_leaves_a_non_token_deck_file_untouched(tmp_path):
    for value in ("/abs/x.drc", "rel/x.drc", "$PDK_ROOT_FD/x.drc"):
        assert resolve_native_deck(_args(value, str(tmp_path)))[0] == value


# --------------------------------------------------------------------------- #
# --deck-file
# --------------------------------------------------------------------------- #


@TOKENS
def test_flag_token_runs_the_deck_under_pdk_root(
    tmp_path, monkeypatch, launches, capsys, token
):
    root = _install(tmp_path / "pdk")
    monkeypatch.setenv("PDK_ROOT", str(root))
    layout = _write_gds(tmp_path / "chip.gds")

    code, report = _run(capsys, layout, "--engine", "klayout", "--deck-file", token)

    assert code == 4, report
    assert _deck_launched(launches) == str(root / RELATIVE)
    assert report["deck"] == TOKEN
    assert report["provenance"]["deck"]["name"] == "sky130A_mr.drc"
    assert report["provenance"]["pdk"] is None
    assert "native_deck" not in report


@TOKENS
def test_flag_token_falls_back_to_the_store_install_without_pdk_root(
    tmp_path, monkeypatch, launches, capsys, token
):
    store = _install(tmp_path / "store")
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(store)])

    code, report = _run(
        capsys,
        _write_gds(tmp_path / "chip.gds"),
        "--engine",
        "klayout",
        "--deck-file",
        token,
    )

    assert code == 4, report
    assert _deck_launched(launches) == str(store / RELATIVE)
    assert report["deck"] == TOKEN


def test_flag_token_uses_the_pinned_root_over_pdk_root(
    tmp_path, monkeypatch, launches, capsys
):
    pinned = _install(tmp_path / "pinned", "# pinned sibling\n")
    env = _install(tmp_path / "env", "# exported sibling\n")
    monkeypatch.setenv("PDK_ROOT", str(env))

    code, report = _run(
        capsys,
        _write_gds(tmp_path / "chip.gds"),
        "--engine",
        "klayout",
        "--deck-file",
        TOKEN,
        "--pdk-root",
        str(pinned),
    )

    assert code == 4, report
    assert _deck_launched(launches) == str(pinned / RELATIVE)
    assert report["deck"] == TOKEN
    assert report["provenance"]["pdk"]["source"] == "--pdk-root flag"


def test_pinned_root_without_the_deck_does_not_fall_back(
    tmp_path, monkeypatch, launches, capsys
):
    pinned = _install(tmp_path / "pinned")
    (pinned / RELATIVE).unlink()
    env = _install(tmp_path / "env")
    monkeypatch.setenv("PDK_ROOT", str(env))

    code, error = _run(
        capsys,
        _write_gds(tmp_path / "chip.gds"),
        "--engine",
        "klayout",
        "--deck-file",
        TOKEN,
        "--pdk-root",
        str(pinned),
    )

    assert code == 1
    assert error["error"]["message"] == f"deck file not found: {pinned / RELATIVE}"
    assert launches == []


def test_token_no_root_can_place_names_the_token_itself(tmp_path, launches, capsys):
    code, error = _run(
        capsys,
        _write_gds(tmp_path / "chip.gds"),
        "--engine",
        "klayout",
        "--deck-file",
        BRACED_TOKEN,
    )

    assert code == 1
    assert error["error"]["message"] == f"deck file not found: {TOKEN}"
    assert launches == []


@pytest.mark.parametrize(
    "value",
    ["$SKY130/x.drc", "$PDK_ROOT_FD/x.drc", "decks/$PDK_ROOT/x.drc"],
)
def test_flag_spellings_that_are_not_the_token_stay_literal(
    tmp_path, monkeypatch, launches, capsys, value
):
    root = _install(tmp_path / "pdk")
    for name in ("PDK_ROOT", "SKY130", "PDK_ROOT_FD"):
        monkeypatch.setenv(name, str(root))

    code, error = _run(
        capsys,
        _write_gds(tmp_path / "chip.gds"),
        "--engine",
        "klayout",
        "--deck-file",
        value,
    )

    assert code == 1
    assert error["error"]["message"] == f"deck file not found: {value}"


def test_engine_both_places_the_token(tmp_path, monkeypatch, launches, capsys):
    root = _install(tmp_path / "pdk")
    monkeypatch.setenv("PDK_ROOT", str(root))

    code, report = _run(
        capsys,
        _write_gds(tmp_path / "chip.gds"),
        "--engine",
        "both",
        "--deck",
        "sky130",
        "--deck-file",
        TOKEN,
    )

    assert code != 1, report
    assert _deck_launched(launches) == str(root / RELATIVE)
    assert report["reports"]["native"]["deck"] == TOKEN


def test_list_rule_categories_places_the_token(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path / "pdk")
    monkeypatch.setenv("PDK_ROOT", str(root))
    launches: list[list[str]] = []
    _stub_klayout_drc_subprocess(
        monkeypatch, rdb_xml=_categories_rdb("m1.a"), captured_cmds=launches
    )

    code = main(
        [
            "drc",
            "--engine",
            "klayout",
            "--deck-file",
            BRACED_TOKEN,
            "--list-rule-categories",
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()

    assert code == 0, captured.err
    listing = json.loads(captured.out)
    assert listing["rule_categories"] == ["m1.a"]
    assert _deck_launched(launches) == str(root / RELATIVE)
    assert listing["deck_file"] == str(root / RELATIVE)


def test_curated_engine_still_ignores_a_token_deck_file(tmp_path, launches, capsys):
    code, report = _run(
        capsys,
        _write_gds(tmp_path / "chip.gds"),
        "--deck",
        "sky130",
        "--deck-file",
        TOKEN,
    )

    assert code != 1, report
    assert report["deck"] == "sky130"
    assert launches == []


# --------------------------------------------------------------------------- #
# --backend batch: out of scope, and still refused
# --------------------------------------------------------------------------- #


def test_pdk_root_token_deck_stays_refused_under_batch(repo, fake, capsys, monkeypatch):
    """A PDK install is not a tracked file of the submitted tree, so batch
    refuses the token before any S3 write in both input forms."""
    monkeypatch.setenv("PDK_ROOT", str(_install(repo / "pdks")))
    document = repo / "drc.json"
    document.write_text(
        json.dumps(
            {
                "schema": REQUEST_SCHEMA,
                "file": "layout/reference.gds",
                "engine": "klayout",
                "deck_file": TOKEN,
                "pdk": VARIANT,
            }
        ),
        encoding="utf-8",
    )

    for argv in (
        [
            "drc",
            str(repo / "layout" / "reference.gds"),
            "--deck",
            "sky130",
            "--pdk",
            VARIANT,
            "--engine",
            "klayout",
            "--deck-file",
            TOKEN,
            "--backend",
            "batch",
            "--format",
            "json",
        ],
        ["drc", str(document), "--backend", "batch", "--format", "json"],
    ):
        code = main(argv)
        error = json.loads(capsys.readouterr().err)
        assert (code, error["error"]["command"]) == (1, "drc")
        assert "deck_file" in error["error"]["message"]
    assert fake.calls == []


# --------------------------------------------------------------------------- #
# --check --deck-file
# --------------------------------------------------------------------------- #


def test_check_deck_file_override_places_the_token(
    tmp_path, monkeypatch, launches, capsys
):
    root = _install(tmp_path / "pdk")
    monkeypatch.setenv("PDK_ROOT", str(root))
    layout = _write_gds(tmp_path / "chip.gds")
    saved = str(tmp_path / "report.json")
    code = main(
        [
            "drc",
            layout,
            "--engine",
            "klayout",
            "--deck-file",
            str(root / RELATIVE),
            "--format",
            "json",
            "-o",
            saved,
        ]
    )
    assert code == 4
    capsys.readouterr()
    check = ["--check", saved, layout]

    monkeypatch.delenv("PDK_ROOT")
    code, failed = _run(capsys, *check, "--deck-file", BRACED_TOKEN)
    assert (code, failed["status"]) == (3, "drifted")
    deck_check = next(
        entry
        for entry in failed["checks"]
        if entry["field"] == "provenance.deck.content_hash"
    )
    assert deck_check["match"] is False
    assert deck_check["deck_not_found"]["resolved"] == TOKEN

    code, result = _run(capsys, *check, "--deck-file", TOKEN, "--pdk-root", str(root))
    assert (code, result["status"]) == (0, "match"), result

    monkeypatch.setenv("PDK_ROOT", str(root))
    code, result = _run(capsys, *check, "--deck-file", BRACED_TOKEN)
    assert (code, result["status"]) == (0, "match"), result

    code, result = _run(capsys, *check, "--deck-file", TOKEN, "--rerun")
    assert (code, result["status"]) == (0, "match"), result
