"""PDK and deck lookup errors from extract and pex (issue #10852)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from helpers.extract_input_text_error import _HOSTILE, _deck_error, _extract_only, _Row
from klayout_tools.extract import ExtractError
from klayout_tools.extract_pdk_resolve import resolve_pdk_and_model_bindings
from klayout_tools.pdk import PdkNotFoundError, find_pdk

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="a POSIX file name may hold ESC and newline"
)


def _pdk_error(variant: str | None, root: str | None) -> str:
    """The PDK resolver's own message for an install it cannot find."""
    with pytest.raises(PdkNotFoundError) as raised:
        find_pdk(variant=variant, root=root)
    return str(raised.value)


def _pdk_install(tmp_path: Path) -> str:
    """A fabricated ``sky130A`` install: all ``find_pdk`` needs to resolve, so
    a row that passes ``--pdk`` resolves the same way on every machine."""
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return str(root)


def _unknown_deck_with_pdk(tmp_path: Path, gds: str, name: str) -> _Row:
    """Under ``--pdk`` the PDK resolution looks the deck up, ahead of the
    preflight ``extract-deck`` goes through."""
    return _Row(
        [
            "extract",
            gds,
            "--deck",
            name,
            "--pdk",
            "sky130A",
            "--pdk-root",
            _pdk_install(tmp_path),
            "-o",
            str(tmp_path / "out.spice"),
        ],
        _deck_error(name),
    )


def _pex_unknown_deck_with_pdk(tmp_path: Path, gds: str, name: str) -> _Row:
    return _Row(
        _extract_only(
            [
                "pex",
                gds,
                "--deck",
                name,
                "--pdk",
                "sky130A",
                "--pdk-root",
                _pdk_install(tmp_path),
            ],
            tmp_path,
        ),
        f"extraction failed: {_deck_error(name)}",
    )


def _pex_unknown_deck_with_pdk_dry_run(tmp_path: Path, gds: str, name: str) -> _Row:
    return _Row(
        [
            "pex",
            gds,
            "--deck",
            name,
            "--pdk",
            "sky130A",
            "--pdk-root",
            _pdk_install(tmp_path),
            "--extract-only",
            "--dry-run",
        ],
        f"extraction failed: {_deck_error(name)}",
    )


def _unknown_pdk(tmp_path: Path, gds: str, name: str) -> _Row:
    return _Row(
        [
            "extract",
            gds,
            "--deck",
            "sky130",
            "--pdk",
            name,
            "-o",
            str(tmp_path / "out.spice"),
        ],
        _pdk_error(name, None),
    )


def _unknown_pdk_root(tmp_path: Path, gds: str, name: str) -> _Row:
    """A root as typed, with a segment the normalised path drops: the message
    shows the normalised one, so that is the string the error has to name."""
    root = f"{tmp_path}/unused/../{name}"
    return _Row(
        [
            "extract",
            gds,
            "--deck",
            "sky130",
            "--pdk-root",
            root,
            "-o",
            str(tmp_path / "out.spice"),
        ],
        _pdk_error(None, root),
    )


# Run these cases through the common text and JSON assertions.
PDK_ROWS: dict[str, Callable[[Path, str, str], _Row]] = {
    "extract-deck-pdk": _unknown_deck_with_pdk,
    "extract-pdk": _unknown_pdk,
    "extract-pdk-root": _unknown_pdk_root,
    "pex-deck-pdk": _pex_unknown_deck_with_pdk,
    "pex-deck-pdk-dry-run": _pex_unknown_deck_with_pdk_dry_run,
}


def test_the_pdk_resolution_errors_name_the_strings_they_cite(tmp_path):
    """Under ``--pdk`` / ``--pdk-root`` the PDK resolution raises the PDK
    lookup and the deck lookup itself. Each names what its message
    interpolates: the variant as given, the deck as given, and the root as
    ``find_pdk`` shows it -- normalised -- never an unset one."""

    def resolve(**overrides):
        request = {
            "deck_name": "sky130",
            "deck_options": None,
            "pdk_variant": None,
            "pdk_root": None,
            "device_models": None,
            **overrides,
        }
        return resolve_pdk_and_model_bindings(**request)

    root = _pdk_install(tmp_path)

    with pytest.raises(ExtractError) as raised:
        resolve(deck_name=_HOSTILE, pdk_variant="sky130A", pdk_root=root)
    assert raised.value.carried == (_HOSTILE,)
    assert str(raised.value) == _deck_error(_HOSTILE)

    with pytest.raises(ExtractError) as raised:
        resolve(pdk_variant=_HOSTILE)
    assert raised.value.carried == (_HOSTILE,)
    assert str(raised.value) == _pdk_error(_HOSTILE, None)

    with pytest.raises(ExtractError) as raised:
        resolve(pdk_variant=_HOSTILE, pdk_root=root)
    assert raised.value.carried == (_HOSTILE, root)
    assert str(raised.value) == _pdk_error(_HOSTILE, root)

    unnormalised = f"{root}/unused/../{_HOSTILE}"
    with pytest.raises(ExtractError) as raised:
        resolve(pdk_root=unnormalised)
    assert raised.value.carried == (f"{root}/{_HOSTILE}",)
    assert str(raised.value) == _pdk_error(None, unnormalised)
