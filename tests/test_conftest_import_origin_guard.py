"""Tests for the import-origin tripwire in ``tests/conftest.py`` (issue #8502)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import klayout_tools

CONFTEST = Path(__file__).with_name("conftest.py")
CLEAN = "def test_ok():\n    assert True\n"
HINT = 'PYTHONPATH="$PWD/src"'

# This session's conftest already verified that ``klayout_tools`` came from
# the checkout under test, so the subprocesses below (same interpreter, same
# environment) resolve it to this same file.
IMPORTED = Path(klayout_tools.__file__).resolve()


def _repo(tmp_path):
    """A throwaway checkout holding a copy of the real ``tests/conftest.py``."""
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    shutil.copy(CONFTEST, root / "tests" / "conftest.py")
    return root


def _run(root, extra_args=(), extra_env=None):
    (root / "tests" / "test_body.py").write_text(CLEAN)
    env = dict(os.environ)
    env.update(extra_env or {})
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:randomly",
            *extra_args,
            "tests/test_body.py",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
    )


def test_import_from_another_checkout_fails_naming_both_paths(tmp_path):
    # The checkout carries its own ``src/klayout_tools``, but nothing puts it
    # on ``sys.path``: the interpreter's editable install wins, as it does when
    # a worktree is tested with the primary checkout's ``.venv``.
    root = _repo(tmp_path)
    (root / "src" / "klayout_tools").mkdir(parents=True)
    proc = _run(root)
    output = proc.stdout + proc.stderr
    assert proc.returncode == pytest.ExitCode.USAGE_ERROR, output
    assert str(IMPORTED) in output
    assert str((root / "src").resolve()) in output
    assert HINT in output


def test_import_from_this_checkout_passes(tmp_path):
    root = _repo(tmp_path)
    try:
        (root / "src").symlink_to(IMPORTED.parent.parent, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a symlink")
    proc = _run(root)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_repo_without_src_package_is_not_checked(tmp_path):
    root = _repo(tmp_path)
    proc = _run(root)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_xdist_worker_is_not_checked(tmp_path):
    root = _repo(tmp_path)
    (root / "src" / "klayout_tools").mkdir(parents=True)
    (root / "fake_worker.py").write_text(
        "def pytest_configure(config):\n    config.workerinput = {}\n"
    )
    env = {
        "PYTHONPATH": os.pathsep.join(
            p for p in (str(root), os.environ.get("PYTHONPATH")) if p
        )
    }
    proc = _run(root, ("-p", "fake_worker"), env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
