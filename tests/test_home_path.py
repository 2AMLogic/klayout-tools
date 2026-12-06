"""Unit tests for :mod:`klayout_tools._home_path` (issue #8975)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools._home_path import home_relative

#: The acceptance table from the issue: a path at or under ``$HOME`` is shown
#: as ``~``, on a path-component boundary; every other path comes back as is.
_HOME_RELATIVE_TABLE = [
    ("/home/u", "~"),
    ("/home/u/", "~/"),
    ("/home/u/.pdk-a", "~/.pdk-a"),
    ("/home/u/share/pdk", "~/share/pdk"),
    ("/home/u2", "/home/u2"),
    ("/home/u2/.pdk-a", "/home/u2/.pdk-a"),
    ("/home/ubuntu", "/home/ubuntu"),
    ("/opt/pdk", "/opt/pdk"),
    ("relative/pdk", "relative/pdk"),
]


@pytest.mark.parametrize(
    ("path", "expected"),
    _HOME_RELATIVE_TABLE,
    ids=[path for path, _ in _HOME_RELATIVE_TABLE],
)
def test_home_relative_table(monkeypatch, path, expected):
    monkeypatch.setenv("HOME", "/home/u")

    assert home_relative(path) == expected


@pytest.mark.parametrize(
    "home", ["/home/u/", "/home/u/.", "/home//u"], ids=["trailing", "dot", "double"]
)
def test_home_relative_tolerates_an_unnormalised_home(monkeypatch, home):
    """``$HOME`` is matched the way the path was built from it (``abspath``
    normalises); an oddly spelled home still abbreviates."""
    monkeypatch.setenv("HOME", home)

    assert home_relative("/home/u/.pdk-a") == "~/.pdk-a"
    assert home_relative("/home/u") == "~"


@pytest.mark.parametrize("home", ["", "/", "//"], ids=["empty", "root", "double-root"])
def test_home_relative_unusable_home_rewrites_nothing(monkeypatch, home):
    monkeypatch.setenv("HOME", home)

    assert home_relative("/home/u/.pdk-a") == "/home/u/.pdk-a"
    assert home_relative("/") == "/"


def test_home_relative_unset_home_rewrites_nothing(monkeypatch):
    """With ``$HOME`` unset nothing is abbreviated -- not even a path under
    the home directory ``os.path.expanduser("~")`` falls back to (it reads
    the password database; this helper deliberately does not)."""
    real_home = str(Path.home())
    monkeypatch.delenv("HOME", raising=False)

    assert home_relative(real_home) == real_home
    assert home_relative(os.path.join(real_home, ".pdk-a")) == os.path.join(
        real_home, ".pdk-a"
    )
