"""Isolation contract of ``helpers/pdk_install_fixtures.py`` (issue #9013).

``scrub_pdk_search_space`` is the one body behind both
``isolate_pdk_search_space`` and the opt-in ``pdk_isolation`` fixture that
replaced 35 byte-identical per-module ``_isolate`` autouse fixtures. These
pin exactly what each entry point does and does not touch, because on a host
with no PDK installed a broken isolation is invisible to the modules relying
on it.
"""

import os

import pytest

from helpers.pdk_install_fixtures import (
    isolate_pdk_search_space,
    scrub_pdk_search_space,
)
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import pdk

_HOME = os.environ.get("HOME")

#: A fleet host with a real PDK installed every way ``pdk`` can find one.
_HOST_STATE = (
    "/host/pdk",
    "/host/pdk/sky130A",
    ["~/.volare"],
    ["~/pdks"],
    ["/usr/share/pdk"],
)

_SCRUBBED = (None, None, [], [], [])


def _search_space():
    return (
        os.environ.get("PDK_ROOT"),
        os.environ.get("PDK"),
        list(pdk.STORE_DIRS),
        list(pdk.SHARED_ROOTS),
        list(pdk.CONVENTIONAL_PREFIXES),
    )


@pytest.fixture
def host_pdk_state(monkeypatch):
    """Stand in for a fleet host that has a real PDK installed."""
    monkeypatch.setenv("PDK_ROOT", _HOST_STATE[0])
    monkeypatch.setenv("PDK", _HOST_STATE[1])
    monkeypatch.setattr(pdk, "STORE_DIRS", list(_HOST_STATE[2]))
    monkeypatch.setattr(pdk, "SHARED_ROOTS", list(_HOST_STATE[3]))
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", list(_HOST_STATE[4]))


def test_scrub_empties_the_whole_search_space_and_leaves_home(
    monkeypatch, host_pdk_state
):
    scrub_pdk_search_space(monkeypatch)

    assert _search_space() == _SCRUBBED
    assert os.environ.get("HOME") == _HOME


def test_isolate_pdk_search_space_scrubs_and_redirects_home(
    monkeypatch, tmp_path, host_pdk_state
):
    isolate_pdk_search_space(monkeypatch, tmp_path)

    assert _search_space() == _SCRUBBED
    assert os.environ["HOME"] == str(tmp_path / "home")
    assert (tmp_path / "home").is_dir()


def test_fixture_empties_the_search_space_when_requested(host_pdk_state, pdk_isolation):
    assert _search_space() == _SCRUBBED
    assert os.environ.get("HOME") == _HOME


def test_fixture_is_opt_in(host_pdk_state):
    """Not autouse: this module imports the fixture yet a test that never
    requests it still sees the host's search space exactly as installed."""
    assert _search_space() == _HOST_STATE


@pytest.mark.usefixtures("pdk_isolation")
def test_usefixtures_mark_applies_the_fixture():
    assert _search_space() == _SCRUBBED
