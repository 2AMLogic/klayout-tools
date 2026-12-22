"""Output-directory ownership across case aliases on the temp filesystem."""

import errno
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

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


def test_refuse_lock_when_stored_spelling_cannot_be_determined(
    modeled_directory, monkeypatch
):
    stored, alias = modeled_directory
    sibling = stored.with_name("link")
    sibling.symlink_to(stored, target_is_directory=True)
    listdir = os.listdir

    def unavailable_listing(path):
        if path != stored.parent:
            return listdir(path)
        return [sibling.name]  # Another name for the target through a symlink.

    monkeypatch.setattr(os, "listdir", unavailable_listing)
    with pytest.raises(output_lock.OutputLockUnavailableError):
        with output_lock.hold_output_dir(alias):
            pytest.fail("ownership requires an unambiguous directory identity")


def test_lock_under_searchable_unreadable_parent(modeled_directory, monkeypatch):
    stored, alias = modeled_directory
    listdir = os.listdir

    def unavailable_listing(path):
        if path == stored.parent:
            raise PermissionError("cannot list parent")
        return listdir(path)

    monkeypatch.setattr(os, "listdir", unavailable_listing)
    with output_lock.hold_output_dir(alias / "New") as owned:
        assert owned == str(alias / "New")
        assert not (stored / "New").exists()


@pytest.fixture
def model_case_insensitive(monkeypatch):
    def model(parent, *, sensitive_mount=None):
        def case_sensitive(path, name):
            assert name == 11
            path = Path(path)
            path.stat()
            if sensitive_mount is not None and path.is_relative_to(sensitive_mount):
                return 1
            return int(not path.is_relative_to(parent))

        monkeypatch.setattr(output_lock, "_PC_CASE_SENSITIVE", 11, raising=False)
        monkeypatch.setattr(os, "pathconf", case_sensitive)

    return model


@pytest.fixture(params=["native", "modeled"])
def case_insensitive_parent(tmp_path, request):
    parent = tmp_path.resolve()
    if request.param == "modeled":
        request.getfixturevalue("model_case_insensitive")(parent)
    else:
        probe = parent / "CaseProbe"
        probe.mkdir()
        if not probe.with_name("caseprobe").is_dir():
            pytest.skip("temp filesystem is case-sensitive")
    return parent


def _acquire_once(path):
    with output_lock.hold_output_dir(path) as owned:
        return owned


@pytest.mark.parametrize(
    ("held", "requested", "relation"),
    [
        ("New", "NEW", "same"),
        ("New/a", "NEW/a", "same"),
        ("New", "NEW/sub", "ancestor"),
        ("New/sub", "NEW", "descendant"),
        ("Café", "CAFE\u0301", "same"),
    ],
)
def test_fresh_case_aliases_contend(case_insensitive_parent, held, requested, relation):
    root = case_insensitive_parent / held
    alias = case_insensitive_parent / requested
    with ThreadPoolExecutor(max_workers=1) as contender:
        with output_lock.hold_output_dir(root):
            with pytest.raises(output_lock.OutputDirLockedError) as error:
                contender.submit(_acquire_once, alias).result()
            assert error.value.relation == relation
            assert not root.exists()
            assert not alias.exists()
        assert contender.submit(_acquire_once, alias).result() == str(alias)


def test_same_thread_reentry_through_fresh_case_alias(case_insensitive_parent):
    with output_lock.hold_output_dir(case_insensitive_parent / "New"):
        alias = case_insensitive_parent / "NEW" / "child"
        assert _acquire_once(alias) == str(alias)


def test_folded_lock_preserves_ordinary_registry_key(case_insensitive_parent):
    root = case_insensitive_parent / "New"
    legacy_file = output_lock._lock_file_for(output_lock._registry_dir(), str(root))
    with open(legacy_file, "wb") as legacy:
        output_lock.fcntl.flock(legacy, output_lock.fcntl.LOCK_EX)
        with pytest.raises(output_lock.OutputDirLockedError):
            _acquire_once(root)

    with output_lock.hold_output_dir(root), open(legacy_file, "r+b") as legacy:
        with pytest.raises(BlockingIOError):
            output_lock.fcntl.flock(
                legacy, output_lock.fcntl.LOCK_EX | output_lock.fcntl.LOCK_NB
            )


@pytest.mark.parametrize("probe_errno", [errno.ENOTSUP, errno.EIO])
def test_case_sensitivity_probe_errors(
    tmp_path, monkeypatch, model_case_insensitive, probe_errno
):
    parent = tmp_path.resolve()
    model_case_insensitive(parent)
    pathconf = os.pathconf

    def fail_at_parent(path, name):
        if path == parent:
            raise OSError(probe_errno, os.strerror(probe_errno))
        return pathconf(path, name)

    monkeypatch.setattr(os, "pathconf", fail_at_parent)
    if probe_errno == errno.ENOTSUP:
        with ThreadPoolExecutor(max_workers=1) as contender:
            with output_lock.hold_output_dir(parent / "New"):
                assert contender.submit(_acquire_once, parent / "NEW").result() == str(
                    parent / "NEW"
                )
    else:
        with pytest.raises(
            output_lock.OutputLockUnavailableError, match="determine case sensitivity"
        ):
            _acquire_once(parent / "New")


def test_case_sensitive_mount_preserves_distinct_names(
    tmp_path, model_case_insensitive
):
    parent = tmp_path.resolve()
    mount = parent / "Mount"
    mount.mkdir()
    model_case_insensitive(parent, sensitive_mount=mount)
    with ThreadPoolExecutor(max_workers=1) as contender:
        with output_lock.hold_output_dir(mount / "W"):
            assert contender.submit(_acquire_once, mount / "w").result() == str(
                mount / "w"
            )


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


def test_case_alias_before_and_after_creating_owned_directory(tmp_path, holder_factory):
    root = tmp_path / "Work"
    root.mkdir()
    alias = tmp_path / "work"
    if not alias.is_dir():
        pytest.skip("temp filesystem is case-sensitive")

    holder_factory(root / "New")
    for directory_exists in (False, True):
        if directory_exists:
            (root / "New").mkdir()
        with pytest.raises(output_lock.OutputDirLockedError):
            _acquire_once(alias / "new")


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
