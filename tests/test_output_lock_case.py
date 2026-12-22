"""Output-directory ownership across case aliases on the temp filesystem."""

import os

import pytest

from klayout_tools import output_lock
from test_output_lock import _lock_registry as _lock_registry
from test_output_lock import holder_factory as holder_factory

pytestmark = pytest.mark.skipif(
    output_lock.fcntl is None, reason="output-directory locking needs fcntl.flock"
)


@pytest.fixture
def modeled_directory(tmp_path, monkeypatch):
    stored = tmp_path.resolve() / "Work"
    stored.mkdir()
    alias = stored.with_name("wORK")
    # Model a case-insensitive lookup even on case-sensitive CI. Directory
    # enumeration still supplies the real, stored name.
    lstat = os.lstat

    def alias_lstat(path, **kwargs):
        return lstat(stored if os.fspath(path) == str(alias) else path, **kwargs)

    monkeypatch.setattr(os, "lstat", alias_lstat)
    return stored, alias


def test_canonical_dir_uses_stored_case_and_preserves_missing_tail(modeled_directory):
    stored, alias = modeled_directory
    target = alias / "New" / "OUT"
    assert output_lock.canonical_dir(target) == str(stored.resolve() / "New" / "OUT")
    assert output_lock.canonical_dir(stored) == str(stored.resolve())


@pytest.mark.parametrize(
    "can_list", [True, False], ids=["entry-vanished", "unreadable"]
)
def test_refuse_lock_when_stored_spelling_cannot_be_determined(
    modeled_directory, monkeypatch, can_list
):
    stored, alias = modeled_directory
    sibling = stored.with_name("link")
    sibling.symlink_to(stored, target_is_directory=True)
    listdir = os.listdir

    def unavailable_listing(path):
        if path != stored.parent:
            return listdir(path)
        if can_list:
            return [sibling.name]  # Another name for the target through a symlink.
        raise PermissionError("cannot list parent")

    monkeypatch.setattr(os, "listdir", unavailable_listing)
    with pytest.raises(output_lock.OutputLockUnavailableError):
        with output_lock.hold_output_dir(alias):
            pytest.fail("ownership requires an unambiguous directory identity")


@pytest.fixture(params=["native", "modeled"])
def case_aliases(tmp_path, request):
    if request.param == "modeled":
        return request.getfixturevalue("modeled_directory")
    root = tmp_path / "Work" / "Results"
    root.mkdir(parents=True)
    alias = tmp_path / "work" / "RESULTS"
    if not alias.is_dir():
        pytest.skip("temp filesystem is case-sensitive")
    return root, alias


@pytest.mark.parametrize(
    ("held_tail", "requested_tail", "relation"),
    [("", "", "same"), ("", "new/child", "ancestor"), ("new/child", "", "descendant")],
)
def test_existing_case_aliases_contend(
    case_aliases, holder_factory, held_tail, requested_tail, relation
):
    root, alias = case_aliases
    holder_factory(root / held_tail)
    with pytest.raises(output_lock.OutputDirLockedError) as error:
        with output_lock.hold_output_dir(alias / requested_tail):
            pytest.fail("case alias acquired a conflicting lock")
    assert error.value.code == "outdir_locked"
    assert error.value.relation == relation
    assert not (root / "new").exists()


def test_case_alias_after_creating_owned_directory(tmp_path, holder_factory):
    root = tmp_path / "Work"
    root.mkdir()
    alias = tmp_path / "work"
    if not alias.is_dir():
        pytest.skip("temp filesystem is case-sensitive")

    holder_factory(root / "New")
    (root / "New").mkdir()
    with pytest.raises(output_lock.OutputDirLockedError):
        with output_lock.hold_output_dir(alias / "new"):
            pytest.fail("creating the directory changed its lock identity")


@pytest.mark.parametrize(("first", "second"), [("W", "w"), ("STRASSE", "Straße")])
def test_distinct_siblings_can_be_owned_concurrently(
    tmp_path, holder_factory, first, second
):
    first_dir = tmp_path / first
    second_dir = tmp_path / second
    first_dir.mkdir()
    if second_dir.exists():
        pytest.skip("temp filesystem treats these spellings as aliases")
    second_dir.mkdir()

    holder_factory(first_dir)
    with output_lock.hold_output_dir(second_dir) as owned:
        assert owned == str(second_dir.resolve())
