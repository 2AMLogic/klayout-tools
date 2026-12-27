"""gf180mcu's own ``DF.9`` on the tap pads a ring-less ``mos_array``/``diff_pair``
draws (issue #10166).

The generators size those pads to clear the PDK runset's minimum COMP area
(``DF.9``, ``comp.not(otp_mk).with_area(nil, 0.2025.um)`` in
``rule_decks/comp.rb``, DRM 7.5). The curated deck does not transcribe ``DF.9``,
so ``klt drc --deck gf180mcu`` reports ``clean`` on a pad under that minimum
and nothing else in the default lane can see one: only the PDK's own deck can.
These tests generate cells with the real ``gf180mcuD`` install and run that
deck through the standalone ``klayout`` binary, gated like
``tests/test_drc_gf180mcu_moscap.py``'s native cross-check when the binary, the
install or the script's KLayout version floor is missing. They are executed by
CI's ``native-extraction-cross-check`` job, which fails on a skip.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import klayout.db as kdb
import pytest

_VARIANT = "gf180mcuD"

#: What the PDK's deck reports on a bare ring-less cell once no rule fires on
#: its geometry (gf180mcuD, the 5-metal stack): the die-level density rules
#: any bare cell draws.
_BARE_CELL_RULE_IDS = frozenset(
    {"DCF.1b", "M1.4", "M2.4", "M3.4", "M4.4", "M5.4", "MT.3", "PL.8"}
)

_RING_LESS_CELLS = [
    ("mos_array", {"flavor": "nfet"}),
    ("mos_array", {"flavor": "pfet"}),
    ("diff_pair", {"flavor": "nfet", "add_guard_ring": False}),
    ("diff_pair", {"flavor": "pfet", "add_guard_ring": False}),
]


def _version_tuple(text: str) -> tuple[int, ...] | None:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if match is None:
        return None
    return tuple(int(part or 0) for part in match.groups())


def _klayout_version(exe: str) -> tuple[int, ...] | None:
    try:
        out = subprocess.run(
            [exe, "-v"], capture_output=True, text=True, timeout=30
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return _version_tuple(out)


def _native_main_script():
    from klayout_tools.pdk import PdkNotFoundError
    from klayout_tools.pdk_native_drc import native_drc_main_script

    try:
        return native_drc_main_script(variant=_VARIANT)
    except PdkNotFoundError:
        return None


_KLAYOUT_EXE = shutil.which("klayout")
_KLAYOUT_VERSION = _klayout_version(_KLAYOUT_EXE) if _KLAYOUT_EXE else None
_NATIVE = _native_main_script()
_HAVE_NATIVE_TIER = (
    _KLAYOUT_EXE is not None
    and _NATIVE is not None
    and _KLAYOUT_VERSION is not None
    and _KLAYOUT_VERSION >= (_version_tuple(_NATIVE["min_klayout_version"]) or ())
)
_SKIP_NO_NATIVE_TIER = pytest.mark.skipif(
    not _HAVE_NATIVE_TIER,
    reason=(
        "needs a standalone klayout at or above the deck's version floor and a "
        f"{_VARIANT} install shipping the tech/drc/gf180mcu.drc family main script"
    ),
)


def _run_native_deck(gds) -> dict:
    from klayout_tools.drc_klayout_engine import run_drc_klayout_engine

    return run_drc_klayout_engine(
        str(gds),
        _NATIVE["deck_file"],
        deck_vars={**_NATIVE["deck_vars"], "decks": "all,-mslot", "threads": "2"},
        min_klayout_version=_NATIVE["min_klayout_version"],
        deck_name="gf180mcu-native",
    )


@_SKIP_NO_NATIVE_TIER
def test_df9_flags_a_comp_square_below_the_minimum_area(tmp_path):
    """The deck enforces ``DF.9`` inclusively: the ring band's 0.42um square
    (0.1764um2, the tap pads' size before #10166) is flagged, and a 0.45um
    one (0.2025um2) is not."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    comp = layout.layer(22, 0)
    top.shapes(comp).insert(kdb.Box(0, 0, 420, 420))
    top.shapes(comp).insert(kdb.Box(5000, 0, 5450, 450))
    gds = tmp_path / "squares.gds"
    layout.write(str(gds))

    report = _run_native_deck(gds)

    flagged = [v["bbox"] for v in report["violations"] if v["rule"] == "DF.9"]
    assert report["rule_counts"].get("DF.9") == 1, report["rule_counts"]
    assert (flagged[0]["left"], flagged[0]["right"]) == (0, 420)


@_SKIP_NO_NATIVE_TIER
@pytest.mark.parametrize(("generator", "params"), _RING_LESS_CELLS)
def test_ring_less_cells_report_no_df9_under_the_native_deck(
    tmp_path, generator, params
):
    """Every tap pad clears ``DF.9``, and the pads add no other rule id: the
    deck reports only the density rules a bare cell draws."""
    from klayout_tools.gen import generate

    gds = tmp_path / f"{generator}_{params['flavor']}.gds"
    generate(
        {
            "generator": generator,
            "pdk": {"variant": _VARIANT},
            "params": params,
            "options": {"output": str(gds)},
        }
    )

    report = _run_native_deck(gds)

    assert "DF.9" not in report["rule_counts"], report["rule_counts"]
    assert set(report["rule_counts"]) == _BARE_CELL_RULE_IDS, report["rule_counts"]
