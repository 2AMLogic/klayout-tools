"""Windows byte-range lock handling for writers that can run for minutes."""

import errno
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from klayout_tools import _file_lock


def test_windows_writer_waits_through_lock_timeouts(monkeypatch):
    locking = Mock(side_effect=[OSError(errno.EDEADLK, "lock timeout"), None])
    monkeypatch.setattr(_file_lock, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(locking=locking, LK_LOCK=1)
    )

    _file_lock.lock_writer(17)
    assert locking.call_args_list == [call(17, 1, 1), call(17, 1, 1)]


def test_windows_writer_reports_other_lock_errors(monkeypatch):
    locking = Mock(side_effect=OSError(errno.EBADF, "bad descriptor"))
    monkeypatch.setattr(_file_lock, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(locking=locking, LK_LOCK=1)
    )

    with pytest.raises(OSError, match="bad descriptor"):
        _file_lock.lock_writer(17)
    locking.assert_called_once_with(17, 1, 1)
