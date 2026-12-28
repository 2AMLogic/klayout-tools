"""Per-flavour corner-skew classification (`klayout_tools.pdk_corner_skew`,
issue #5663): the ``devices[].skew`` values `klt pdk corners` reports for
gf180mcu's `mos` family.

Every deck here is fabricated (same convention as ``tests/test_pdk.py``'s
corner fixtures). With the host PDK search space cleared, results come
only from the deck written under ``tmp_path``.
The regression contract from the issue: any fixture with **zero** ``.param``
lines must classify exactly as issue #3794's token-only classifier did --
those decks' assertions are written as exact equality, not "is not typical".
"""

import json

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk, sim
from klayout_tools.cli import main
from klayout_tools.pdk_corner_skew import (
    _differing_param_names,
    _param_lines,
    _prefix_flavour,
)
from test_sim_corner_coverage import _points

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

_FILENAME = "sm141064.ngspice"


def _install(tmp_path, deck):
    root = tmp_path / "install"
    variant_dir = make_install(root, "gf180mcuD", assets=("ngspice",))
    (variant_dir / "libs.tech" / "ngspice" / _FILENAME).write_text(
        deck, encoding="utf-8"
    )
    return root


def _devices(report, corner):
    """`{flavour: skew}` for one corner's mos section."""
    by_corner = {c["corner"]: c for c in report["corners"]}
    mos = next(s for s in by_corner[corner]["sections"] if s["family"] == "mos")
    return {d["flavour"]: d["skew"] for d in mos["devices"]}


# The gf180mcuD shape the issue fixes: 06v0's include tokens are identical
# in every section, but the sections override `.param nfet_06v0_vth0` and
# the `nfet_06v0_t` sub-library consumes it -- "param", not "typical".
_DECK_CONSUMED_PARAM = """\
.LIB typical
 .lib 'sm141064.ngspice' nfet_03v3_t
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param nfet_06v0_vth0=0
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' nfet_03v3_s
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param nfet_06v0_vth0=-0.1298
.ENDL
*
.LIB fs
 .lib 'sm141064.ngspice' nfet_03v3_fs
.ENDL
*
.LIB nfet_03v3_t
.model nfet_03v3_t nmos (vth0='nfet_03v3_vth0')
.ENDL
*
.LIB nfet_03v3_s
.model nfet_03v3_s nmos (vth0='nfet_03v3_vth0')
.ENDL
*
.LIB nfet_03v3_fs
.model nfet_03v3_fs nmos (vth0='nfet_03v3_vth0')
.ENDL
*
.LIB nfet_06v0_t
.model nfet_06v0_t nmos (vth0='nfet_06v0_vth0')
.ENDL
"""


def test_consumed_differing_param_reports_param(tmp_path):
    root = _install(tmp_path, _DECK_CONSUMED_PARAM)
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")

    assert _devices(report, "typical") == {"03v3": "typical", "06v0": "typical"}
    assert _devices(report, "ss") == {"03v3": "skewed", "06v0": "param"}
    # A flavour absent at a corner stays None (issue #3794 semantics).
    assert _devices(report, "fs") == {"03v3": "skewed", "06v0": None}
    # Family-level classification is unchanged: 03v3's include token moved,
    # so token evidence still resolves the mos family to "skewed" -- the
    # per-flavour "param" below it is the new information.
    by_corner = {c["corner"]: c for c in report["corners"]}
    skews = {s["family"]: s["skew"] for s in by_corner["ss"]["sections"]}
    assert skews["mos"] == "skewed"


# A differing `.param` no sub-library references cannot reach any device
# card: the token-unchanged flavour stays provably "typical" (the measured
# gf180mcuD shape for its mismatch/noise libs, via a real flavour).
_DECK_UNCONSUMED_PARAM = """\
.LIB typical
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param nfet_06v0_vth0=0
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param nfet_06v0_vth0=0
 .param cap_mim_scale=1.07
.ENDL
*
.LIB nfet_06v0_t
.model nfet_06v0_t nmos (vth0='nfet_06v0_vth0')
.ENDL
"""


def test_unconsumed_differing_param_stays_typical(tmp_path):
    root = _install(tmp_path, _DECK_UNCONSUMED_PARAM)
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")
    assert _devices(report, "ss") == {"06v0": "typical"}


@pytest.mark.parametrize(
    ("deck", "ss", "fs"),
    [
        (_DECK_CONSUMED_PARAM, "mos=03v3:skewed,06v0:param", "mos=03v3:skewed,06v0:-"),
        # The sole flavour stays typical at ss, but the family reports param.
        (_DECK_UNCONSUMED_PARAM, "mos=param", "mos=-"),
    ],
)
def test_cli_corners_text_shows_mixed_flavour_skews(tmp_path, capsys, deck, ss, fs):
    root = _install(tmp_path, deck)
    assert main(["pdk", "corners", "--pdk-root", str(root)]) == 0
    rows = [
        line.split() for line in capsys.readouterr().out.splitlines() if " mos=" in line
    ]
    assert {row[0]: row[2] for row in rows} == {
        "typical": "mos=typical",
        "ff": "mos=-",
        "ss": ss,
        "fs": fs,
        "sf": "mos=-",
    }


# Attribution is by consumption, not by name prefix: `rsh_nplus_u_m` shares
# no flavour prefix with `nfet_06v0_t` (its prefix spelling maps to the
# phantom flavour `nplus_u`), yet the sub-library that consumes it is
# reported "param" -- and no phantom flavour is minted.
_DECK_FOREIGN_PREFIX = """\
.LIB typical
 .lib 'sm141064.ngspice' nfet_06v0_t
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param rsh_nplus_u_m=77
.ENDL
*
.LIB nfet_06v0_t
.model nfet_06v0_t nmos (rsh='rsh_nplus_u_m')
.ENDL
"""


def test_consumption_attributes_param_whose_prefix_matches_no_flavour(tmp_path):
    root = _install(tmp_path, _DECK_FOREIGN_PREFIX)
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")
    assert _devices(report, "ss") == {"06v0": "param"}


# Name-prefix fallback, used only when a flavour's sub-library body is not
# resolvable in the deck: `nfet_06v0_vth0` maps to the `06v0` flavour by
# spelling, so the flavour is still reported "param".
_DECK_PREFIX_FALLBACK = """\
.LIB typical
 .lib 'sm141064.ngspice' nfet_06v0_t
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param nfet_06v0_vth0=-0.1298
.ENDL
"""


def test_prefix_fallback_when_sublib_unresolvable(tmp_path):
    root = _install(tmp_path, _DECK_PREFIX_FALLBACK)
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")
    assert _devices(report, "ss") == {"06v0": "param"}


@pytest.mark.parametrize(
    ("changed", "visible_use", "has_sibling", "expected"),
    [
        ("hidden_vto", "0.5", False, "unknown"),
        ("hidden_vto", "{hidden_vto}", False, "param"),
        ("nfet_06v0_vth0", "0.5", False, "param"),
        ("nfet_06v0_vth0", "0.5", True, "typical"),
    ],
)
def test_two_sub_libraries_contribute_evidence(
    tmp_path, changed, visible_use, has_sibling, expected
):
    tokens = (
        ".lib 'sm141064.ngspice' nfet_06v0_t\n.lib 'sm141064.ngspice' pfet_06v0_t\n"
    )
    deck = (
        f".lib typical\n{tokens}.param {changed}=0.5\n.endl\n"
        f".lib ss\n{tokens}.param {changed}=0.9\n.endl\n"
        f".lib nfet_06v0_t\n.model visible nmos(vto={visible_use})\n.endl\n"
    )
    if has_sibling:
        deck += ".lib pfet_06v0_t\n.model sibling pmos(vto=-0.5)\n.endl\n"
    report = pdk.list_corners(root=str(_install(tmp_path, deck)), variant="gf180mcuD")
    assert _devices(report, "ss") == {"06v0": expected}
    assert _devices(report, "typical") == {"06v0": "typical"}


@pytest.mark.parametrize("external_file", ["sibling.lib", "parts/sm141064.ngspice"])
@pytest.mark.parametrize("unused_body", ["", "vto=-0.5", "vto={hidden_vto}"])
def test_external_section_does_not_use_a_local_namesake(
    tmp_path, unused_body, external_file
):
    tokens = (
        f".lib './sm141064.ngspice' nfet_06v0_t\n.lib '{external_file}' pfet_06v0_t\n"
    )
    deck = (
        f".lib typical\n{tokens}.param hidden_vto=-0.5\n.endl\n"
        f".lib ss\n{tokens}.param hidden_vto=-0.9\n.endl\n"
        ".lib nfet_06v0_t\n.model visible nmos(vto=0.5)\n.endl\n"
    )
    if unused_body:
        deck += f".lib pfet_06v0_t\n.model unused pmos({unused_body})\n.endl\n"
    root = _install(tmp_path, deck)
    sibling = next(root.rglob(_FILENAME)).parent / external_file
    sibling.parent.mkdir(exist_ok=True)
    sibling.write_text(
        ".lib pfet_06v0_t\n.model actual pmos(vto={hidden_vto})\n.endl\n"
    )
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")
    assert _devices(report, "ss") == {"06v0": "unknown"}


# The undecidable case (AC3): identical tokens, `.param` values differ, but
# the flavour's sub-library is unresolvable and no differing param's prefix
# maps to it -- a distinct "unknown", never folded into "typical" nor
# confused with None ("this corner does not ship this flavour").
_DECK_UNDECIDABLE = """\
.LIB typical
 .lib 'sm141064.ngspice' nfet_06v0_t
 .lib 'sm141064.ngspice' nfet_03v3_t
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param rsh_nplus_u_m=77
.ENDL
*
.LIB nfet_03v3_t
.model nfet_03v3_t nmos (vth0='nfet_03v3_vth0')
.ENDL
"""


def test_undecidable_param_reports_unknown_distinct_from_none(tmp_path):
    root = _install(tmp_path, _DECK_UNDECIDABLE)
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")
    devices = _devices(report, "ss")
    assert devices == {"03v3": None, "06v0": "unknown"}
    assert devices["06v0"] != devices["03v3"]


# Token evidence wins: a flavour that switched sub-libraries is "skewed"
# even when its new sub-library also consumes a differing `.param` value.
_DECK_TOKEN_PRECEDENCE = """\
.LIB typical
 .lib 'sm141064.ngspice' nfet_03v3_t
 .param nfet_03v3_vth0=0
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' nfet_03v3_s
 .param nfet_03v3_vth0=-0.1298
.ENDL
*
.LIB nfet_03v3_s
.model nfet_03v3_s nmos (vth0='nfet_03v3_vth0')
.ENDL
"""


def test_token_skew_wins_over_param(tmp_path):
    root = _install(tmp_path, _DECK_TOKEN_PRECEDENCE)
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")
    assert _devices(report, "ss") == {"03v3": "skewed"}


# AC6: tokens without a separable flavour (gf180mcuD's `fets_mm` mismatch
# lib, its `noise_corner` noise lib -- both hit the whole-name fallback) are
# not device flavours and are not listed; the real flavour still classifies,
# and with zero `.param` lines it classifies exactly as issue #3794 did.
_DECK_FALLBACK_TOKENS = """\
.LIB typical
 .lib 'sm141064.ngspice' fets_mm
 .lib 'sm141064.ngspice' noise_corner
 .lib 'sm141064.ngspice' nfet_06v0_t
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' fets_mm
 .lib 'sm141064.ngspice' noise_corner
 .lib 'sm141064.ngspice' nfet_06v0_t
.ENDL
*
.LIB nfet_06v0_t
.model nfet_06v0_t nmos
.ENDL
"""


def test_fallback_keyed_tokens_are_not_device_flavours(tmp_path):
    root = _install(tmp_path, _DECK_FALLBACK_TOKENS)
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")

    devices = _devices(report, "ss")
    assert devices == {"06v0": "typical"}
    assert "fets_mm" not in devices
    assert "noise_corner" not in devices
    # Family-level evidence is untouched: the fallback-keyed tokens still
    # count toward the family's token comparison.
    by_corner = {c["corner"]: c for c in report["corners"]}
    ss = {s["family"]: s for s in by_corner["ss"]["sections"]}
    assert ss["mos"]["skew"] == "typical"
    assert ss["mos"]["section"] == "ss"


# The `_param_lines` boilerplate contract (also covered behaviourally at the
# family level by tests/test_pdk.py): a `.param` restated with an unchanged
# value resolves to "typical", and is not mistaken for skew evidence.
_DECK_BOILERPLATE = """\
.LIB typical
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param rsh_nplus_u_m=60
.ENDL
*
.LIB ss
 .lib 'sm141064.ngspice' nfet_06v0_t
 .param rsh_nplus_u_m=60
.ENDL
*
.LIB nfet_06v0_t
.model nfet_06v0_t nmos (rsh='rsh_nplus_u_m')
.ENDL
"""


def test_boilerplate_param_restatement_stays_typical(tmp_path):
    root = _install(tmp_path, _DECK_BOILERPLATE)
    report = pdk.list_corners(root=str(root), variant="gf180mcuD")
    assert _devices(report, "ss") == {"06v0": "typical"}


def test_param_lines_normalisation():
    assert _param_lines(".param a=1\n+ b = 2\n.model x y\n") == frozenset(
        {".param a=1", "+ b = 2"}
    )
    assert _param_lines(".param  a=1\n") == _param_lines(".param a=1\n")
    assert _param_lines(".model x y\n") == frozenset()


def test_differing_param_names_reduces_symmetric_difference_to_names():
    typical = frozenset({".param nfet_06v0_vth0=0", ".param rsh_nplus_u_m=60"})
    ss = frozenset({".param nfet_06v0_vth0=-0.1298", ".param cap_mim_scale=1.07"})
    assert _differing_param_names(ss, typical) == frozenset(
        {"nfet_06v0_vth0", "cap_mim_scale", "rsh_nplus_u_m"}
    )
    assert _differing_param_names(typical, typical) == frozenset()
    assert _differing_param_names(None, typical) == frozenset()
    assert _differing_param_names(ss, None) == frozenset()


def test_prefix_flavour_uses_the_flavour_shape_rule():
    assert _prefix_flavour("nfet_06v0_vth0") == "06v0"
    assert _prefix_flavour("nfet_06v0_nvt_dvth0") == "06v0_nvt"
    # Fewer than three parts: maps to itself, matching no real flavour.
    assert _prefix_flavour("rsh_nplus_u_m") == "nplus_u"
    assert _prefix_flavour("cap_mim_scale") == "mim"
    assert _prefix_flavour("noise_corner") == "noise_corner"


@pytest.mark.parametrize(
    ("typical", "slow", "skew"),
    [
        ("1 unused=1", "1 unused=2", "typical"),
        ("1 unused=1", "2 unused=1", "param"),
        ("1 unused=1", "1\n .param unused = 1", "typical"),
        ("1 unused=1", "1 unused=", "unknown"),
        ("1 unused=1", "1 unused=1 unused=2", "unknown"),
        ("1 unused='a == b'", "1 unused='a == c'", "typical"),
    ],
)
def test_grouped_assignments_in_pdk_cli_and_sim_coverage(
    tmp_path, capsys, typical, slow, skew
):
    deck = _DECK_CONSUMED_PARAM.replace(
        ".param nfet_06v0_vth0=0\n", f".param nfet_06v0_vth0={typical}\n"
    ).replace(".param nfet_06v0_vth0=-0.1298\n", f".param nfet_06v0_vth0={slow}\n")
    root = _install(tmp_path, deck)
    assert (
        main(
            [
                "pdk",
                "corners",
                "--pdk",
                "gf180mcuD",
                "--pdk-root",
                str(root),
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert _devices(json.loads(capsys.readouterr().out), "ss")["06v0"] == skew

    request = {"models": {"pdk": "gf180mcuD", "pdk_root": str(root)}}
    env = sim._corner_coverage_environment(request, _points("typical", "ss"))
    rows = env.get("corner_coverage", {}).get("sections", [])
    assert any("06v0" in row.get("unmoved_devices", []) for row in rows) == (
        skew == "typical"
    )
    assert any("06v0" in row.get("unknown_devices", []) for row in rows) == (
        skew == "unknown"
    )
