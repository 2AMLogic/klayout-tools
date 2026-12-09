"""``host_pdk_roots``: the install roots a verifying host offers a
``$PDK_ROOT/<relative>`` token when ``$PDK_ROOT`` is unset (issue #9543).

A token is written relative to the root ``klt pdk find`` resolved, which on a
version-manager store is the store itself, so the token runs
``$PDK_ROOT/ciel/sky130/versions/<rev>/sky130A/...`` and the variant is not
its first path segment. Offering only the install that first segment names
found nothing, and ``klt lvs --check`` of a gate-level-verilog report the
host had just written came back ``unverifiable`` (exit 4).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import test_lvs as base
from helpers.pdk_install_fixtures import make_install, scrub_pdk_search_space
from klayout_tools import pdk
from klayout_tools._report_verify import resolve_committed_path
from klayout_tools.cli import main
from klayout_tools.lvs import run_lvs
from klayout_tools.pdk_root_token import (
    host_pdk_roots,
    resolve_pdk_root_token,
    tokenise_pdk_path,
)

_REV = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"

MANAGER_PARENT = {
    "manager_family": f"ciel/sky130/versions/{_REV}",
    "legacy_manager": f"sky130/versions/{_REV}",
}

LIBRARY = "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """A git work tree, so a report written here records its inputs as
    repo-relative paths ``--check`` can resolve from the report's location."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _store(tmp_path: Path, monkeypatch, parent: str) -> tuple[Path, Path]:
    """An isolated store whose ``sky130A`` is a real tree at ``parent`` below
    the store root -- the root ``find_pdk`` reports -- reached through the
    ``sky130A`` link a version manager enables at the top of its store.
    ``parent`` is where the store keeps a variant: ciel's
    ``ciel/sky130/versions/<rev>`` or volare's ``sky130/versions/<rev>``,
    the ``manager_family`` and ``legacy_manager`` layouts of
    ``klayout_tools.pdk_store``.

    The tree is ``test_lvs``'s fake macro PDK (``sky130_fd_sc_hd`` and
    ``sky130_sram_macros``) relocated into that layout. Returns the store
    root and the ``sky130_fd_sc_hd`` pin-order library."""
    scrub_pdk_search_space(monkeypatch)
    store = tmp_path / "store"
    fake_root = Path(base._make_fake_macro_pdk(tmp_path))
    variant_dir = store / parent / "sky130A"
    variant_dir.parent.mkdir(parents=True)
    (fake_root / "sky130A").rename(variant_dir)
    (store / "sky130A").symlink_to(
        os.path.relpath(variant_dir, store), target_is_directory=True
    )
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(store)])
    return store, variant_dir / LIBRARY


@pytest.mark.parametrize("parent", MANAGER_PARENT.values(), ids=MANAGER_PARENT)
def test_manager_store_token_resolves_without_pdk_root(tmp_path, monkeypatch, parent):
    """The issue's token: written against the store root, so the variant is
    the segment just before ``libs.ref`` rather than the first of all."""
    store, library = _store(tmp_path, monkeypatch, parent)
    token = tokenise_pdk_path(str(library), str(store))
    assert token == f"$PDK_ROOT/{parent}/sky130A/{LIBRARY}"

    assert host_pdk_roots(token) == [str(store)]
    assert resolve_pdk_root_token(token, host_pdk_roots(token)) == str(library)
    assert resolve_committed_path(token) == str(library)


def test_flat_store_token_and_env_precedence_are_unchanged(tmp_path, monkeypatch):
    """A flat store's token still resolves from its first segment, and
    ``$PDK_ROOT`` still outranks the store: it is offered first, a copy of the
    file there wins, and a root without the file falls through to the store."""
    scrub_pdk_search_space(monkeypatch)
    store = tmp_path / "volare"
    deck = make_install(store, "sky130A", assets=("klayout",)) / "libs.tech/x.drc"
    deck.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(store)])
    token = "$PDK_ROOT/sky130A/libs.tech/x.drc"

    assert host_pdk_roots(token) == [str(store)]
    assert resolve_committed_path(token) == str(deck)

    env_root = tmp_path / "unrelated"
    env_root.mkdir()
    monkeypatch.setenv("PDK_ROOT", str(env_root))
    assert host_pdk_roots(token) == [str(env_root), str(store)]
    assert resolve_committed_path(token) == str(deck)

    copy = env_root / "sky130A/libs.tech/x.drc"
    copy.parent.mkdir(parents=True)
    copy.write_text("# copy\n", encoding="utf-8")
    assert resolve_committed_path(token) == str(copy)


@pytest.mark.parametrize(
    "token",
    [
        "$PDK_ROOT/libs.tech/klayout/tech/drc/x.drc",
        f"$PDK_ROOT/ciel/sky130/versions/{_REV}/gf180mcuD/libs.tech/x.drc",
        "$PDK_ROOT/shared-runsets/common.lvs",
    ],
    ids=["flat-install", "variant-not-installed", "no-variant-segment"],
)
def test_token_naming_no_installed_variant_offers_no_root(tmp_path, monkeypatch, token):
    """A token no segment of which names an installed variant still comes
    back as written, and ``$PDK_ROOT`` remains the only root offered."""
    _store(tmp_path, monkeypatch, MANAGER_PARENT["manager_family"])

    assert host_pdk_roots(token) == []
    assert resolve_pdk_root_token(token, host_pdk_roots(token)) == token
    assert resolve_committed_path(token) == token

    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "elsewhere"))
    relative = token.removeprefix("$PDK_ROOT/")
    assert host_pdk_roots(token) == [str(tmp_path / "elsewhere")]
    assert resolve_committed_path(token) == str(tmp_path / "elsewhere" / relative)


def test_segments_are_tried_in_order_up_to_the_variant_directory(tmp_path, monkeypatch):
    """Each segment is asked of ``find_pdk`` in turn and the first that
    resolves wins; nothing at or below the variant's own ``libs.tech`` is
    asked, since the variant is the directory that holds it."""
    scrub_pdk_search_space(monkeypatch)
    asked: list[str] = []

    def find_pdk(variant=None, **_):
        asked.append(variant)
        if variant != "sky130A":
            raise pdk.PdkNotFoundError(variant)
        return {"root": str(tmp_path / "store")}

    monkeypatch.setattr(pdk, "find_pdk", find_pdk)
    token = f"$PDK_ROOT/ciel/sky130/versions/{_REV}/sky130A/libs.tech/klayout/sky130A"

    assert host_pdk_roots(token) == [str(tmp_path / "store")]
    assert asked == ["ciel", "sky130", "versions", _REV, "sky130A"]


def test_fresh_gate_level_report_verifies_on_its_own_store(
    tmp_path, monkeypatch, capsys
):
    """The issue's own observation, end to end: a gate-level-verilog run whose
    pin-order libraries resolved through the store search records tokens that
    ``klt lvs --check`` and ``--rerun`` place again with no ``$PDK_ROOT``."""
    parent = MANAGER_PARENT["manager_family"]
    store, _ = _store(tmp_path, monkeypatch, parent)
    report = run_lvs(
        base._macro_request(
            tmp_path,
            {"library": ["sky130_fd_sc_hd", "sky130_sram_macros"], "pdk": "sky130A"},
        )
    )
    assert report["status"] == "match"
    assert report["provenance"]["pdk"]["source"] == f"search root: {store}"
    prefix = f"$PDK_ROOT/{parent}/sky130A/"
    sources = report["provenance"]["pin_order_sources"]
    assert sources[0]["path"] == f"{prefix}{LIBRARY}"
    assert all(source["path"].startswith(f"{prefix}libs.ref/") for source in sources)
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report), encoding="utf-8")

    check = ["lvs", "--check", str(saved), "--format", "json"]
    assert main(check) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["status"] == "match"
    assert all(check_entry["match"] for check_entry in verified["checks"])

    assert main([*check, "--rerun"]) == 0
    replay = json.loads(capsys.readouterr().out)
    assert (replay["status"], replay["drift"]) == ("match", [])
