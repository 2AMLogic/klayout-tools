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
that ordinary treatment -- including the ones after the token (issue #11043):
only the token is held back, the ``$VAR``s of its suffix are expanded, and
what they produce is a path under the selected root, where ``~`` is a literal
directory name.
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
    VARIANT,
    _deck_launched,
    _install,
    _run,
)
from test_drc_deck_file_pdk_root_token import (
    launches as launches,
)
from test_drc_klayout_engine import _write_gds

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

ROOT_SPELLINGS = pytest.mark.parametrize(
    "spelling", ["$PDK_ROOT/", "${PDK_ROOT}/"], ids=["plain", "braced"]
)
SUFFIX = f"$PDK/libs.tech/klayout/tech/drc/{VARIANT}_mr.drc"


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


def test_request_deck_file_expands_the_variables_after_the_token(monkeypatch):
    """Only the token is held back from the ordinary ``$VAR`` rule (issue
    #11043): the suffix is expanded, under the selected root -- a value that
    begins with a slash loses it, ``~`` is a literal directory, an exported
    ``$PDK_ROOT`` does not place the token here, and an unset variable stays
    as written."""
    monkeypatch.setenv("PDK", VARIANT)
    monkeypatch.setenv("DECKS", "/abs/decks")
    monkeypatch.setenv("PDK_ROOT", "/exported/root")
    monkeypatch.delenv("UNSET_DECK_DIR", raising=False)

    def resolve(key: str) -> str:
        return f"resolved:{key}"

    for spelling in ("$PDK_ROOT/", "${PDK_ROOT}/"):
        assert request_deck_file({"deck_file": spelling + SUFFIX}, resolve) == TOKEN
        assert (
            request_deck_file({"deck_file": spelling + "$DECKS/x.drc"}, resolve)
            == "$PDK_ROOT/abs/decks/x.drc"
        )
        assert (
            request_deck_file({"deck_file": spelling + "~/x.drc"}, resolve)
            == "$PDK_ROOT/~/x.drc"
        )
        assert request_deck_file({"deck_file": spelling + "/x.drc"}, resolve) == (
            "$PDK_ROOT/x.drc"
        )
    assert request_deck_file({"deck_file": TOKEN}, resolve) == TOKEN
    assert request_deck_file({"deck_file": "$PDK_ROOT"}, resolve) == "$PDK_ROOT"
    unset = request_deck_file({"deck_file": "$PDK_ROOT/$UNSET_DECK_DIR/x.drc"}, resolve)
    assert unset == "$PDK_ROOT/$UNSET_DECK_DIR/x.drc"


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


# --------------------------------------------------------------------------- #
# A variable after the token (issue #11043)
# --------------------------------------------------------------------------- #


@ROOT_SPELLINGS
def test_request_variable_after_the_token_runs_the_pinned_root_deck(
    tmp_path, monkeypatch, launches, capsys, spelling
):
    """``$PDK`` names the variant the way it does in the shell: the deck
    launched is the pinned install's, with a different ``$PDK_ROOT``
    exported."""
    env = _install(tmp_path / "env", "# exported sibling\n")
    pinned = _install(tmp_path / "pinned", "# pinned sibling\n")
    monkeypatch.setenv("PDK_ROOT", str(env))
    monkeypatch.setenv("PDK", VARIANT)
    document = _request(
        tmp_path,
        file=_write_gds(tmp_path / "chip.gds"),
        deck_file=spelling + SUFFIX,
        pdk_root=str(pinned),
    )

    code, report = _run(capsys, document)

    assert code == 4, report
    assert _deck_launched(launches) == str(pinned / RELATIVE)
    assert report["deck"] == TOKEN
    assert report["provenance"]["pdk"]["source"] == "--pdk-root flag"


@ROOT_SPELLINGS
def test_request_variable_after_the_token_uses_the_host_roots(
    tmp_path, monkeypatch, launches, capsys, spelling
):
    """With no pin the host order places the token: ``$PDK_ROOT`` when set,
    else the store install of the variant the expanded suffix names."""
    store = _install(tmp_path / "store")
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(store)])
    monkeypatch.setenv("PDK", VARIANT)
    document = _request(
        tmp_path,
        file=_write_gds(tmp_path / "chip.gds"),
        deck_file=spelling + SUFFIX,
    )

    code, report = _run(capsys, document)
    assert code == 4, report
    assert _deck_launched(launches) == str(store / RELATIVE)
    assert report["provenance"]["pdk"] is None

    env = _install(tmp_path / "env", "# exported sibling\n")
    monkeypatch.setenv("PDK_ROOT", str(env))
    launches.clear()
    code, report = _run(capsys, document)
    assert code == 4, report
    assert _deck_launched(launches) == str(env / RELATIVE)


def test_request_variable_after_the_token_unset_is_left_to_the_not_found_error(
    tmp_path, launches, capsys
):
    document = _request(
        tmp_path,
        file=_write_gds(tmp_path / "chip.gds"),
        deck_file="$PDK_ROOT/" + SUFFIX,
    )

    code, error = _run(capsys, document)

    assert code == 1
    assert error["error"]["message"] == f"deck file not found: $PDK_ROOT/{SUFFIX}"
    assert launches == []


@ROOT_SPELLINGS
def test_request_tilde_after_the_token_is_a_literal_directory(
    tmp_path, monkeypatch, launches, capsys, spelling
):
    """A ``~`` after the token is not ``$HOME`` but a directory of that name
    under the selected root."""
    root = _install(tmp_path / "pdk")
    (root / "~").mkdir()
    (root / "~" / "x.drc").write_text("# tilde deck\n", encoding="utf-8")
    document = _request(
        tmp_path,
        file=_write_gds(tmp_path / "chip.gds"),
        deck_file=spelling + "~/x.drc",
        pdk_root=str(root),
    )

    code, report = _run(capsys, document)

    assert code == 4, report
    assert _deck_launched(launches) == str(root / "~" / "x.drc")
    assert report["deck"] == "$PDK_ROOT/~/x.drc"


@ROOT_SPELLINGS
def test_request_variable_value_beginning_with_a_slash_stays_under_the_root(
    tmp_path, monkeypatch, launches, capsys, spelling
):
    """A value that begins with a slash is joined under the selected root;
    it does not replace the root."""
    root = _install(tmp_path / "pdk")
    (root / "elsewhere").mkdir()
    (root / "elsewhere" / "y.drc").write_text("# slash-led value\n", encoding="utf-8")
    monkeypatch.setenv("DECKS", "/elsewhere")
    document = _request(
        tmp_path,
        file=_write_gds(tmp_path / "chip.gds"),
        deck_file=spelling + "$DECKS/y.drc",
        pdk_root=str(root),
    )

    code, report = _run(capsys, document)

    assert code == 4, report
    assert _deck_launched(launches) == str(root / "elsewhere" / "y.drc")
    assert report["deck"] == "$PDK_ROOT/elsewhere/y.drc"
