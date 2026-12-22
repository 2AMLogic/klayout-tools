"""PDK ambiguity across alias spellings of one install (issues #10153, #10161).

``find_pdk``'s ``ambiguous_roots`` (issue #2564) identifies an install by its
variant directory itself, never by a path string. A PDK manager lays a store
out as ``<root>/<variant>`` symlinked to
``<root>/<family>/versions/<rev>/<variant>``, so a ``$PDK_ROOT`` naming that
revision directory -- the spelling a client that resolves symlinks before
pinning passes -- used to be reported as a second, conflicting install of the
very tree the search root reaches anyway (issue #10153). Comparing resolved
path strings fixed the symlink but not a spelling that differs only in case
on a case-insensitive filesystem, where ``os.path.realpath`` leaves the two
strings different although they name one directory (issue #10161).

Split out of ``test_pdk.py`` (file-size ratchet); shares its install fixture.
"""

from __future__ import annotations

import errno
import os
from types import SimpleNamespace

import pytest

from helpers.pdk_install_fixtures import make_install as _make_install
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk, pdk_ambiguity

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

_STAMP = "open_pdks abc123"


def _symlinked_store(home, name=".volare", variant="sky130A", *, stamp=_STAMP):
    """Fabricate the PDK-manager store layout under ``HOME``:

        <store>/<variant> -> <store>/<family>/versions/<rev>/<variant>

    and return ``(store_root, revision_dir)`` -- the two spellings of the one
    install, the way ``os.path.realpath`` sees them.
    """
    store = home / name
    revision = store / "sky130" / "versions" / "abc123"
    _make_install(revision, variant, sources=stamp)
    os.symlink(revision / variant, store / variant)
    return store, revision


@pytest.mark.parametrize(
    ("spelling", "expected_via"),
    [
        ("unset", "search root: ~/.volare"),
        ("store", "PDK_ROOT environment variable"),
        ("revision", "PDK_ROOT environment variable"),
    ],
)
def test_every_spelling_of_one_store_install_is_unambiguous(
    tmp_path, monkeypatch, spelling, expected_via
):
    """The issue's own trace: with ``$PDK_ROOT`` unset, naming the store
    root, or naming the resolved revision dir, there is one install."""
    home = tmp_path / "home"
    store, revision = _symlinked_store(home)
    monkeypatch.setattr(pdk, "STORE_DIRS", ["~/.volare"])
    if spelling != "unset":
        monkeypatch.setenv("PDK_ROOT", str(store if spelling == "store" else revision))

    report = pdk.find_pdk(variant="sky130A")

    expected_root = str(store if spelling != "revision" else revision)
    assert report["root"] == expected_root
    assert report["resolved_via"] == expected_via
    assert report["version"] == _STAMP
    assert report["ambiguous_roots"] == []
    assert pdk.ambiguity_warning(report) is None


def test_selected_install_keeps_its_own_spelling_and_assets(tmp_path, monkeypatch):
    """Dropping the alias changes the report only: the winning root, source
    label and asset paths stay the ones ``$PDK_ROOT`` named."""
    home = tmp_path / "home"
    store, revision = _symlinked_store(home)
    monkeypatch.setattr(pdk, "STORE_DIRS", ["~/.volare"])
    monkeypatch.setenv("PDK_ROOT", str(revision))

    report = pdk.find_pdk(variant="sky130A")

    assert report["ambiguous_roots"] == []
    assert report["assets"]["ngspice"] == str(
        revision / "sky130A" / "libs.tech" / "ngspice"
    )


def test_separate_install_behind_the_alias_is_reported_once(tmp_path, monkeypatch):
    """A genuinely different tree is still ambiguity, under the first root
    that reaches it -- a later root aliasing that same competing directory
    adds nothing."""
    home = tmp_path / "home"
    store, revision = _symlinked_store(home)
    ciel = home / ".ciel"
    _make_install(ciel, "sky130A", sources="open_pdks bbbb222")
    mirror = home / ".volare-mirror"
    mirror.mkdir()
    os.symlink(ciel / "sky130A", mirror / "sky130A")
    monkeypatch.setattr(pdk, "STORE_DIRS", ["~/.volare", "~/.ciel", "~/.volare-mirror"])
    monkeypatch.setenv("PDK_ROOT", str(revision))

    report = pdk.find_pdk(variant="sky130A")

    assert report["resolved_via"] == "PDK_ROOT environment variable"
    assert report["version"] == _STAMP
    assert report["ambiguous_roots"] == [
        {"root": str(ciel), "resolved_via": "search root: ~/.ciel"}
    ]


def test_equal_version_stamps_do_not_merge_two_physical_installs(tmp_path, monkeypatch):
    """Identity is the directory, not the ``SOURCES`` stamp: two trees built
    from one commit are still two installs."""
    home = tmp_path / "home"
    store, revision = _symlinked_store(home)
    ciel = home / ".ciel"
    _make_install(ciel, "sky130A", sources=_STAMP)
    monkeypatch.setattr(pdk, "STORE_DIRS", ["~/.volare", "~/.ciel"])
    monkeypatch.setenv("PDK_ROOT", str(revision))

    report = pdk.find_pdk(variant="sky130A")

    assert report["ambiguous_roots"] == [
        {"root": str(ciel), "resolved_via": "search root: ~/.ciel"}
    ]


def test_default_variant_rule_is_unchanged_under_the_alias(tmp_path, monkeypatch):
    """The variant-name matching rule is untouched: with no variant pinned,
    only a later root holding the *resolved* name is ambiguity -- a sibling
    install of another name is not."""
    home = tmp_path / "home"
    store, revision = _symlinked_store(home)
    ciel = home / ".ciel"
    _make_install(ciel, "sky130B", sources="open_pdks bbbb222")
    monkeypatch.setattr(pdk, "STORE_DIRS", ["~/.volare", "~/.ciel"])
    monkeypatch.setenv("PDK_ROOT", str(revision))

    report = pdk.find_pdk()

    assert report["variant"] == "sky130A"
    assert report["ambiguous_roots"] == []


def test_flat_spelling_of_a_nested_install_is_not_ambiguity(tmp_path, monkeypatch):
    """A flat ``$PDK_ROOT`` (naming the PDK's own directory, issue #522) and
    a search root holding that same directory as a nested variant are one
    install: the flat probe's ``_dir`` is the root itself."""
    home = tmp_path / "home"
    store = home / ".volare"
    _make_install(store, "ihp-sg13g2", sources=_STAMP)
    monkeypatch.setattr(pdk, "STORE_DIRS", ["~/.volare"])
    monkeypatch.setenv("PDK_ROOT", str(store / "ihp-sg13g2"))

    report = pdk.find_pdk(variant="ihp-sg13g2")

    assert report["root"] == str(store / "ihp-sg13g2")
    assert report["resolved_via"] == "PDK_ROOT environment variable"
    assert report["ambiguous_roots"] == []


def _case_aliased_store(home, name=".ciel", alias=".CIEL"):
    """One install at ``<home>/<name>``, reached again as ``<home>/<alias>``.

    On a case-insensitive filesystem the alias already names the install. On a
    case-sensitive one it is a symlink to the root, so that both spellings
    still name one directory. Returns ``(root, alias)``.
    """
    root = home / name
    _make_install(root, "sky130A", sources=_STAMP)
    alias = home / alias
    if not alias.exists():
        os.symlink(root, alias)
    return root, alias


@pytest.mark.parametrize(
    ("stores", "pin_alias", "expected_via"),
    [
        (["~/.ciel"], True, "PDK_ROOT environment variable"),
        (["~/.CIEL", "~/.ciel"], False, "search root: ~/.CIEL"),
    ],
)
def test_one_directory_under_two_unresolved_spellings_is_one_install(
    tmp_path, monkeypatch, stores, pin_alias, expected_via
):
    """Issue #10161's condition, reproduced on any filesystem: one directory
    is reached under two root spellings that ``os.path.realpath`` leaves
    different. ``realpath`` is replaced by ``os.path.abspath``, which resolves
    nothing -- the way ``realpath`` leaves a case-only difference on a
    case-insensitive filesystem. Whichever spelling wins the search, the other
    is that install found again, not a second one."""
    home = tmp_path / "home"
    root, alias = _case_aliased_store(home)
    monkeypatch.setattr(pdk, "STORE_DIRS", stores)
    if pin_alias:
        monkeypatch.setenv("PDK_ROOT", str(alias))
    monkeypatch.setattr(os.path, "realpath", os.path.abspath)

    report = pdk.find_pdk(variant="sky130A")

    assert report["root"] == str(alias)
    assert report["resolved_via"] == expected_via
    assert report["version"] == _STAMP
    assert report["ambiguous_roots"] == []
    assert pdk.ambiguity_warning(report) is None


def test_case_only_pdk_root_spelling_is_one_install(tmp_path, monkeypatch):
    """The issue's own reproduction: a ``$PDK_ROOT`` that differs from a
    search root only in case. Skipped where the temporary directory's
    filesystem is case-sensitive, since ``~/.CIEL`` is then not ``~/.ciel``."""
    home = tmp_path / "home"
    _make_install(home / ".ciel", "sky130A", sources=_STAMP)
    monkeypatch.setattr(pdk, "STORE_DIRS", ["~/.ciel"])
    pdk_root = home / ".CIEL"
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    if not pdk_root.is_dir():
        pytest.skip("case-sensitive filesystem: ~/.CIEL is not ~/.ciel here")

    report = pdk.find_pdk(variant="sky130A")

    assert report["root"] == str(pdk_root)
    assert report["resolved_via"] == "PDK_ROOT environment variable"
    assert report["ambiguous_roots"] == []
    assert pdk.ambiguity_warning(report) is None


def test_install_identity_is_the_directory_not_its_spelling(tmp_path):
    root, alias = _case_aliased_store(tmp_path / "home")

    identity = pdk_ambiguity.install_identity

    assert identity(str(alias / "sky130A")) == identity(str(root / "sky130A"))
    assert identity(str(root / "sky130A")) == (
        os.stat(root / "sky130A").st_dev,
        os.stat(root / "sky130A").st_ino,
    )


def test_install_identity_falls_back_to_the_realpath_when_stat_fails(
    tmp_path, monkeypatch
):
    """A variant directory ``os.stat`` cannot identify gets its realpath as
    its key: a string no ``(st_dev, st_ino)`` equals, so it can only be
    reported, never merged into another install."""
    variant_dir = _make_install(tmp_path / "root", "sky130A", sources=_STAMP)
    real = os.path.realpath(variant_dir)

    def refuse(path, *args, **kwargs):
        raise OSError(errno.EACCES, "permission denied", path)

    monkeypatch.setattr(os, "stat", refuse)

    assert pdk_ambiguity.install_identity(str(variant_dir)) == real


def test_candidate_whose_stat_fails_is_reported_not_dropped(tmp_path, monkeypatch):
    """``os.stat`` failing for a later candidate's variant directory falls
    back to that path's realpath, which never equals the winner's
    ``(st_dev, st_ino)``: the candidate is reported -- the safe direction --
    and ``find_pdk`` does not raise. Only the identity helper's ``os`` is
    replaced, so the probe that found the candidate is untouched."""
    home = tmp_path / "home"
    root, alias = _case_aliased_store(home)
    monkeypatch.setattr(pdk, "STORE_DIRS", ["~/.ciel"])
    monkeypatch.setenv("PDK_ROOT", str(alias))
    real_os = pdk_ambiguity.os
    unreachable = str(root / "sky130A")

    def stat(path, *args, **kwargs):
        if os.fspath(path) == unreachable:
            raise OSError(errno.EACCES, "permission denied", path)
        return real_os.stat(path, *args, **kwargs)

    monkeypatch.setattr(
        pdk_ambiguity, "os", SimpleNamespace(stat=stat, path=real_os.path)
    )

    report = pdk.find_pdk(variant="sky130A")

    assert report["root"] == str(alias)
    assert report["ambiguous_roots"] == [
        {"root": str(root), "resolved_via": "search root: ~/.ciel"}
    ]
