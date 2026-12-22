"""Tests for :mod:`klayout_tools.pdk_ambiguity` (issues #2564, #5449, #8975).

Split out of ``test_pdk.py`` (file-size ratchet), alongside the module split.
"""

from __future__ import annotations

import pytest

from klayout_tools import pdk, pdk_ambiguity

_REPORT = {
    "root": "/home/u/.ciel",
    "variant": "sky130A",
    "resolved_via": "search root: ~/.ciel",
    "ambiguous_roots": [
        {"root": "/home/u/.volare", "resolved_via": "search root: ~/.volare"}
    ],
}

#: ``_REPORT`` rendered: the roots under ``$HOME`` are shown as ``~``, the
#: same form the ``resolved_via`` labels beside them already use (#8975).
_HEAD = (
    "klt: warning: 2 installs provide PDK variant 'sky130A'; read "
    "~/.ciel (search root: ~/.ciel), skipped ~/.volare "
    "(search root: ~/.volare). "
)


@pytest.fixture(autouse=True)
def _report_home(monkeypatch):
    """Make ``/home/u`` -- the home ``_REPORT``'s roots sit under -- the
    process's ``$HOME``, whatever the host's is, so the ``~`` rendering under
    test does not depend on where the suite runs."""
    monkeypatch.setenv("HOME", "/home/u")


def test_ambiguity_warning_is_re_exported_from_pdk():
    """`pdk.ambiguity_warning` / `pdk.AMBIGUITY_REMEDY` are the spellings
    `klt sim`, `klt netlist` and the docs use; the split must not move them
    (issue #5449)."""
    assert pdk.ambiguity_warning is pdk_ambiguity.ambiguity_warning
    assert pdk.AMBIGUITY_REMEDY is pdk_ambiguity.AMBIGUITY_REMEDY


def test_ambiguity_warning_default_remedy_is_unchanged():
    """The #2564 text, byte-for-byte: every caller but `klt sim --backend
    batch` still gets exactly this line."""
    assert pdk.ambiguity_warning(_REPORT) == _HEAD + pdk.AMBIGUITY_REMEDY
    assert "--pdk-root" in pdk.AMBIGUITY_REMEDY
    assert "models.pdk_root" in pdk.AMBIGUITY_REMEDY


def test_ambiguity_warning_uses_the_callers_remedy_when_given():
    """Issue #5449: a caller whose backend refuses the default pins swaps the
    remedy sentence; the hazard half of the line is untouched."""
    alternate = pdk.ambiguity_warning(_REPORT, remedy="Set $PDK_ROOT instead.")

    assert alternate == _HEAD + "Set $PDK_ROOT instead."
    assert "--pdk-root" not in alternate
    assert "models.pdk_root" not in alternate


def test_ambiguity_warning_remedy_none_is_the_default_text():
    """``remedy=None`` is the documented default, not an empty remedy."""
    assert pdk.ambiguity_warning(_REPORT, remedy=None) == pdk.ambiguity_warning(_REPORT)


def test_ambiguity_warning_is_none_when_unambiguous():
    assert pdk.ambiguity_warning({**_REPORT, "ambiguous_roots": []}) is None
    assert pdk.ambiguity_warning({"root": "/a", "variant": "sky130A"}) is None


def test_ambiguity_warning_never_prints_the_expanded_home():
    """Issue #8975: stderr is saved beside a run's report, so the warning
    must not name the user whose home directory holds the installs."""
    warning = pdk.ambiguity_warning(_REPORT)

    assert "/home/u" not in warning
    assert "read ~/.ciel " in warning
    assert "skipped ~/.volare " in warning


def test_ambiguity_warning_shows_a_pdk_root_resolved_install_as_tilde():
    """The issue's own example: the root ``$PDK_ROOT`` names is under home
    too, and is rendered like the search-root entry beside it."""
    warning = pdk.ambiguity_warning(
        {
            "root": "/home/u/.pdk-a",
            "variant": "sky130A",
            "resolved_via": "PDK_ROOT environment variable",
            "ambiguous_roots": [
                {"root": "/home/u/.pdk-b", "resolved_via": "search root: ~/.pdk-b"}
            ],
        }
    )

    assert warning is not None
    assert (
        "read ~/.pdk-a (PDK_ROOT environment variable), "
        "skipped ~/.pdk-b (search root: ~/.pdk-b)." in warning
    )
    assert "/home/u" not in warning


def test_ambiguity_warning_keeps_roots_outside_home_absolute():
    """Only the user's own home is abbreviated: an install under ``/opt`` is
    not private, and stays in the only form a reader can open."""
    report = {
        "root": "/opt/pdk/ciel",
        "variant": "sky130A",
        "resolved_via": "search root: /opt/pdk/ciel",
        "ambiguous_roots": [
            {"root": "/opt/pdk/volare", "resolved_via": "search root: /opt/pdk/volare"}
        ],
    }

    warning = pdk.ambiguity_warning(report)

    assert warning is not None
    assert "read /opt/pdk/ciel (search root: /opt/pdk/ciel)" in warning
    assert "skipped /opt/pdk/volare (search root: /opt/pdk/volare)" in warning
    assert "~" not in warning


def test_ambiguity_warning_does_not_treat_a_sibling_prefix_as_home():
    """``/home/u2`` shares ``/home/u`` as a string prefix but is another
    user's directory: it is not under ``$HOME`` and must stay absolute."""
    warning = pdk.ambiguity_warning(
        {
            "root": "/home/u2/.ciel",
            "variant": "sky130A",
            "resolved_via": "search root: /home/u2/.ciel",
            "ambiguous_roots": [
                {"root": "/home/u/.volare", "resolved_via": "search root: ~/.volare"}
            ],
        }
    )

    assert warning is not None
    assert "read /home/u2/.ciel (search root: /home/u2/.ciel)" in warning
    assert "skipped ~/.volare (search root: ~/.volare)" in warning
