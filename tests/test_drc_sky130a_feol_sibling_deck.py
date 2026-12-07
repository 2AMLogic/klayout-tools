"""`klt drc --engine klayout --pdk sky130A --deck-var feol=true` resolves the
PDK's sibling deck ``sky130A_mr.drc`` (issue #9294).

sky130A's variant-named ``sky130A.lydrc`` sets ``FEOL = false`` as a Ruby
constant, so a ``feol`` ``-rd`` global never reaches a switch and the MiM
``capm.*`` rules cannot run through it. The sibling honours
``$feol``/``$beol``/``$offgrid`` but defaults all three to false, so klt
selects it only on an explicit truthy ``feol`` and there supplies the
``beol``/``offgrid`` sections the default deck keeps on, unless the caller
set them. The CLI run, its provenance and the listing are covered by
``tests/test_drc_sky130a_feol_sibling_cli.py``.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import pytest

from klayout_tools import pdk
from klayout_tools.cli._drc_native import resolve_native_deck
from klayout_tools.drc import DrcError
from klayout_tools.pdk_native_drc import native_drc_sibling_deck

_DEFAULT_DECK = "FEOL    = false # front-end-of-line checks\nBEOL    = true\n"
_SIBLING_DECK = (
    'if not defined? $feol\n  $feol = "false"\nend\n'
    'if not defined? $beol\n  $beol = "false"\nend\n'
    'if not defined? $offgrid\n  $offgrid = "false"\nend\n'
)


@pytest.fixture(autouse=True)
def _no_ambient_pdk(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)


def _install(root: Path, *variants: str, sibling: bool = True) -> str:
    """A PDK root whose variants ship the variant-named deck and, unless
    ``sibling`` is false, the ``<variant>_mr.drc`` beside it."""
    for variant in variants:
        drc = root / variant / "libs.tech" / "klayout" / "drc"
        drc.mkdir(parents=True)
        (drc / f"{variant}.lydrc").write_text(_DEFAULT_DECK, encoding="utf-8")
        if sibling:
            (drc / f"{variant}_mr.drc").write_text(_SIBLING_DECK, encoding="utf-8")
    return str(root)


def _sibling(root: str, variant: str = "sky130A") -> str:
    return str(
        Path(root) / variant / "libs.tech" / "klayout" / "drc" / f"{variant}_mr.drc"
    )


def _args(root, pdk_name, **kw):
    ns = dict(
        deck_file=None,
        deck_var=None,
        min_klayout_version=None,
        pdk=pdk_name,
        pdk_root=root,
    )
    ns.update(kw)
    return argparse.Namespace(**ns)


def test_feol_true_selects_the_sibling_and_enables_the_other_sections(tmp_path):
    root = _install(tmp_path, "sky130A")

    deck, deck_vars, floor, native = resolve_native_deck(
        _args(root, "sky130A", deck_var=["feol=true"])
    )

    assert deck == _sibling(root)
    assert deck_vars == {"beol": "true", "offgrid": "true", "feol": "true"}
    assert (floor, native) == (None, None)


def test_caller_values_win_over_the_defaulted_sections(tmp_path):
    root = _install(tmp_path, "sky130A")

    _, deck_vars, _, _ = resolve_native_deck(
        _args(root, "sky130A", deck_var=["feol=true", "beol=false", "thr=2"])
    )

    assert deck_vars == {"beol": "false", "offgrid": "true", "feol": "true", "thr": "2"}


@pytest.mark.parametrize(
    "deck_var", [None, [], ["feol=false"], ["feol=0"], ["feol=FALSE"]]
)
def test_feol_unset_or_false_keeps_the_default_deck(tmp_path, deck_var):
    root = _install(tmp_path, "sky130A")
    expected = dict(entry.split("=", 1) for entry in deck_var or [])

    deck, deck_vars, _, native = resolve_native_deck(
        _args(root, "sky130A", deck_var=deck_var)
    )

    assert deck.endswith("sky130A.lydrc")
    assert deck_vars == expected
    assert native is None


def test_explicit_deck_file_keeps_precedence_with_only_the_caller_vars(tmp_path):
    root = _install(tmp_path, "sky130A")

    resolved = resolve_native_deck(
        _args(root, "sky130A", deck_file="x.drc", deck_var=["feol=true"])
    )

    assert resolved == ("x.drc", {"feol": "true"}, None, None)


def test_another_variant_keeps_its_default_resolution(tmp_path):
    """sky130B ships a ``sky130B_mr.drc`` too; the opt-in is sky130A's alone."""
    root = _install(tmp_path, "sky130A", "sky130B")

    deck, deck_vars, _, native = resolve_native_deck(
        _args(root, "sky130B", deck_var=["feol=true"])
    )

    assert deck.endswith("sky130B.lydrc")
    assert (deck_vars, native) == ({"feol": "true"}, None)


def test_gf180_family_script_resolution_is_unchanged(tmp_path):
    drc = tmp_path / "gf180mcuD" / "libs.tech" / "klayout" / "tech" / "drc"
    drc.mkdir(parents=True)
    (drc / "gf180mcu.drc").write_text("# stub\n", encoding="utf-8")

    deck, deck_vars, floor, native = resolve_native_deck(
        _args(str(tmp_path), "gf180mcuD", deck_var=["feol=true"])
    )

    assert deck.endswith("gf180mcu.drc")
    assert deck_vars == {"variant": "gf180mcuD", "feol": "true"}
    assert floor == "0.30.9"
    assert native["kind"] == "pdk_main_script"


def test_opt_in_without_a_sibling_is_an_actionable_error(tmp_path):
    root = _install(tmp_path, "sky130A", sibling=False)

    with pytest.raises(DrcError) as excinfo:
        resolve_native_deck(_args(root, "sky130A", deck_var=["feol=true"]))

    text = str(excinfo.value)
    assert "sky130A_mr.drc" in text and "--deck-file" in text
    assert "feol=true" in text


def test_sibling_comes_from_the_resolved_install_only(tmp_path):
    """Root precedence is the default deck's: the sibling is looked for in
    the install ``--pdk-root`` selected, never in another one on disk."""
    complete = _install(tmp_path / "complete", "sky130A")
    bare = _install(tmp_path / "bare", "sky130A", sibling=False)

    deck, *_ = resolve_native_deck(_args(complete, "sky130A", deck_var=["feol=true"]))

    assert deck == _sibling(complete)
    with pytest.raises(DrcError, match="sky130A_mr.drc"):
        resolve_native_deck(_args(bare, "sky130A", deck_var=["feol=true"]))


def test_sibling_resolver_needs_a_readable_file_in_the_deck_directory(
    tmp_path, monkeypatch
):
    root = _install(tmp_path, "sky130A")
    real_access = os.access

    assert native_drc_sibling_deck(
        "sky130A_mr.drc", variant="sky130A", root=root
    ) == _sibling(root)
    assert native_drc_sibling_deck("absent.drc", variant="sky130A", root=root) is None
    monkeypatch.setattr(
        os,
        "access",
        lambda path, mode, **kw: (
            False
            if str(path).endswith("sky130A_mr.drc")
            else real_access(path, mode, **kw)
        ),
    )
    assert (
        native_drc_sibling_deck("sky130A_mr.drc", variant="sky130A", root=root) is None
    )
    with pytest.raises(pdk.PdkNotFoundError):
        native_drc_sibling_deck("sky130A_mr.drc", variant="sky130B", root=root)


def test_sibling_resolver_follows_the_flat_install_deck_directory(tmp_path):
    drc = tmp_path / "sky130A" / "libs.tech" / "klayout" / "tech" / "drc"
    drc.mkdir(parents=True)
    (drc / "sky130A_mr.drc").write_text(_SIBLING_DECK, encoding="utf-8")

    assert native_drc_sibling_deck(
        "sky130A_mr.drc", variant="sky130A", root=str(tmp_path)
    ) == str(drc / "sky130A_mr.drc")


def test_pdk_decks_default_marker_still_names_the_default_deck(tmp_path):
    root = _install(tmp_path, "sky130A")

    report = pdk.drc_decks(variant="sky130A", root=root)

    assert [d["name"] for d in report["decks"] if d["is_default"]] == ["sky130A.lydrc"]
