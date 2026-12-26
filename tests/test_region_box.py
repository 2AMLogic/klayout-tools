"""``_region_box.region_box``: the ``kdb.Box`` for a CLI window, raising the
caller's own error class for a window the layout cannot hold (issue #11240).

``load_region``, the parser beside it, is pinned in
``test_cli_json_decode_limits.py`` together with every flag that goes
through both.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools._layout import clip_box
from klayout_tools._region_box import region_box

DBU = 0.001


class _VerbError(Exception):
    """Stand-in for a verb's own error class (``ClipError`` et al.)."""


@pytest.mark.parametrize(
    ("extent", "raised"),
    [
        pytest.param(1e7, TypeError, id="moderate"),
        pytest.param(1e12, TypeError, id="large"),
        pytest.param(1e300, RuntimeError, id="huge"),
    ],
)
def test_out_of_range_window_raises_the_callers_error(extent, raised):
    """``kdb.Box`` reports a moderate overflow as a ``TypeError`` and ``1e300``
    um as a bare ``RuntimeError`` wrapping an ``OverflowError``; each used to
    escape as a traceback, and each is kept as the cause."""
    with pytest.raises(_VerbError, match="exceeds the layout grid range") as excinfo:
        region_box(kdb, (0.0, 0.0, extent, 1.0), DBU, _VerbError)
    message = str(excinfo.value)
    assert message.startswith("--region [")
    assert f"(dbu {DBU:g} um)" in message
    assert len(message) < 1_000
    assert isinstance(excinfo.value.__cause__, raised)


def test_out_of_range_window_below_the_grid_minimum_raises_the_callers_error():
    with pytest.raises(_VerbError, match="exceeds the layout grid range") as excinfo:
        region_box(kdb, (-1e7, 0.0, 1.0, 1.0), DBU, _VerbError)
    assert isinstance(excinfo.value.__cause__, TypeError)


def test_coordinate_over_dbu_is_infinite():
    """``1e308 / 0.001`` overflows to infinity, so ``round`` raises the
    ``OverflowError`` the guard catches as well."""
    with pytest.raises(_VerbError, match="exceeds the layout grid range") as excinfo:
        region_box(kdb, (0.0, 0.0, 1e308, 1.0), DBU, _VerbError)
    assert isinstance(excinfo.value.__cause__, OverflowError)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_window_raises_the_callers_error(value):
    """A library caller can skip ``load_region``; ``round`` would otherwise
    raise ``ValueError`` (NaN) or ``OverflowError``."""
    with pytest.raises(_VerbError, match="four finite numbers") as excinfo:
        region_box(kdb, (0.0, 0.0, value, 1.0), DBU, _VerbError)
    assert excinfo.value.__cause__ is None


def test_the_flag_names_the_window():
    with pytest.raises(_VerbError, match="^--remove-box ") as excinfo:
        region_box(kdb, (0.0, 0.0, 1e7, 1.0), DBU, _VerbError, "--remove-box")
    assert "[0.0, 0.0, 10000000.0, 1.0] um" in str(excinfo.value)


def test_no_window_is_no_box():
    """The optional flags (``klt ring-check --region`` et al.) hand over
    ``None`` and get it back."""
    assert region_box(kdb, None, DBU, _VerbError) is None


@pytest.mark.parametrize(
    "window",
    [
        pytest.param((0.0, 0.0, 4.0, 1.0), id="ordinary"),
        pytest.param((0.0, 0.0, 1e6, 1e6), id="1e9-dbu"),
        pytest.param((0.0, 0.0, 2147483.647, 1.0), id="last-dbu"),
        pytest.param((-2147483.648, 0.0, 1.0, 1.0), id="first-dbu"),
    ],
)
def test_window_the_grid_holds_is_what_clip_box_makes(window):
    """The guard refuses only what the grid cannot hold: the last database
    unit on either side of KLayout's 32-bit range still converts, to the box
    :func:`klayout_tools._layout.clip_box` has always made."""
    assert region_box(kdb, window, DBU, _VerbError) == clip_box(kdb, window, DBU)
