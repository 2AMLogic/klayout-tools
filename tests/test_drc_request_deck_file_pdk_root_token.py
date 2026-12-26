"""A ``$PDK_ROOT/`` token in a ``klt drc`` request document's ``deck_file``
(issue #11018).

The flag form's rules (``tests/test_drc_deck_file_pdk_root_token.py``) hold
for the field too: the request's own ``pdk_root`` places the token, and only
that root; without one the host order does (``$PDK_ROOT``, then the store
install of the variant the token names). What the field must *not* do is what
every other request path field does -- expand ``$VAR`` and anchor what is left
against the document's directory -- because that let an exported ``$PDK_ROOT``
outvote the request's pinned root, and joined the token onto the document's
directory when the variable was unset. Other ``$VAR``s in ``deck_file`` keep
that ordinary treatment.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import pdk
from klayout_tools.cli._drc_native import request_deck_file
from test_drc_deck_file_pdk_root_token import (
    BRACED_TOKEN,
    RELATIVE,
    TOKEN,
    TOKENS,
    _deck_launched,
    _install,
    _run,
)
from test_drc_deck_file_pdk_root_token import (
    launches as launches,
)
from test_drc_klayout_engine import _write_gds

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _request(tmp_path: Path, **fields) -> str:
    """A request document written under ``requests/`` -- nowhere near the
    install, so a token wrongly joined onto the document's directory would be
    looked for there and find nothing."""
    document = tmp_path / "requests" / "drc.json"
    document.parent.mkdir(exist_ok=True)
    body = {"schema": "klt.drc.request/1", "engine": "klayout", **fields}
    document.write_text(json.dumps(body), encoding="utf-8")
    return str(document)


def test_request_deck_file_keeps_the_token_and_resolves_everything_else():
    def resolve(key: str) -> str:
        return f"resolved:{key}"

    for value in (TOKEN, BRACED_TOKEN):
        assert request_deck_file({"deck_file": value}, resolve) == TOKEN
    for value in ("decks/x.drc", "$SKY130/x.drc", "~/x.drc"):
        assert request_deck_file({"deck_file": value}, resolve) == "resolved:deck_file"
    assert request_deck_file({}, resolve) == "resolved:deck_file"


@TOKENS
@pytest.mark.parametrize("via", ["pdk_root", "env", "store"])
def test_request_token_is_placed_the_way_the_flag_is(
    tmp_path, monkeypatch, launches, capsys, token, via
):
    root = _install(tmp_path / "pdk")
    if via == "env":
        monkeypatch.setenv("PDK_ROOT", str(root))
    elif via == "store":
        monkeypatch.setattr(pdk, "STORE_DIRS", [str(root)])
    pinned = {"pdk_root": "../pdk"} if via == "pdk_root" else {}
    document = _request(
        tmp_path, file=_write_gds(tmp_path / "chip.gds"), deck_file=token, **pinned
    )

    code, report = _run(capsys, document)

    assert code == 4, report
    assert _deck_launched(launches) == str(root / RELATIVE)
    assert report["deck"] == TOKEN
    if via == "pdk_root":
        assert report["provenance"]["pdk"]["source"] == "--pdk-root flag"
    else:
        assert report["provenance"]["pdk"] is None


def test_request_pinned_root_wins_over_the_exported_pdk_root(
    tmp_path, monkeypatch, launches, capsys
):
    env = _install(tmp_path / "env", "# exported sibling\n")
    pinned = _install(tmp_path / "pinned", "# pinned sibling\n")
    monkeypatch.setenv("PDK_ROOT", str(env))
    document = _request(
        tmp_path,
        file=_write_gds(tmp_path / "chip.gds"),
        deck_file=TOKEN,
        pdk_root=str(pinned),
    )

    code, report = _run(capsys, document)

    assert code == 4, report
    assert _deck_launched(launches) == str(pinned / RELATIVE)
    assert report["provenance"]["pdk"]["source"] == "--pdk-root flag"


def test_request_token_no_root_can_place_is_not_joined_onto_the_document(
    tmp_path, launches, capsys
):
    document = _request(
        tmp_path, file=_write_gds(tmp_path / "chip.gds"), deck_file=TOKEN
    )

    code, error = _run(capsys, document)

    assert code == 1
    assert error["error"]["message"] == f"deck file not found: {TOKEN}"
    assert launches == []


def test_request_pinned_root_without_the_deck_names_the_pinned_path(
    tmp_path, launches, capsys
):
    pinned = _install(tmp_path / "pinned")
    (pinned / RELATIVE).unlink()
    document = _request(
        tmp_path,
        file=_write_gds(tmp_path / "chip.gds"),
        deck_file=TOKEN,
        pdk_root=str(pinned),
    )

    code, error = _run(capsys, document)

    assert code == 1
    assert error["error"]["message"] == f"deck file not found: {pinned / RELATIVE}"


def test_request_deck_file_keeps_its_other_path_rules(
    tmp_path, monkeypatch, launches, capsys
):
    decks = tmp_path / "decks"
    decks.mkdir()
    (decks / "x.drc").write_text("# $VAR-expanded\n", encoding="utf-8")
    (tmp_path / "requests").mkdir()
    (tmp_path / "requests" / "y.drc").write_text("# document-relative\n")
    monkeypatch.setenv("DECKS", str(decks))
    layout = _write_gds(tmp_path / "chip.gds")

    code, report = _run(
        capsys, _request(tmp_path, file=layout, deck_file="$DECKS/x.drc")
    )
    assert (code, report["deck"]) == (4, str(decks / "x.drc"))

    code, report = _run(capsys, _request(tmp_path, file=layout, deck_file="y.drc"))
    assert (code, report["deck"]) == (4, str(tmp_path / "requests" / "y.drc"))
