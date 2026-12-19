"""``family_mismatch`` activity for ihp-sg13g2 (issues #9479, #9494).

sg13g2 selects per-instance mismatch with a process-corner *section* of each
device family's own corner library (``cornerMOSlv/hv.lib``: ``mos_<c>`` /
``mos_<c>_mismatch``; ``cornerRES.lib``: ``res_<c>`` / ``res_<c>_mismatch``;
``cornerCAP.lib``: ``cap_<c>`` / ``cap_<c>_mismatch``; ``cornerHBT.lib``:
``hbt_<c>`` / ``hbt_<c>_mismatch``), so one request names sections of several
families at once -- typically in the explicit ``corners.process[].sections[]``
``{lib, section}`` shape. Each family must be judged by its own sections only;
the diode family has no mismatch section at all in IHP-Open-PDK v0.3.0.

Lives beside, not inside, ``test_sim.py``: that file is over the file-size
ratchet's hard limit, and its sg13g2 MOS-only cases
(``..._sg13g2_mosfet_is_section_dependent``) stay where they are.
"""

from __future__ import annotations

import re

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim, sim_mismatch_activity
from test_sim import _write_request

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

# One instance each of the MOS, resistor and diode families: an sg13g2 MOS
# subcircuit call, a plain resistor element, and an ESD diode subcircuit call.
_BODY = (
    "Vdd vdd 0 DC 1.2\n"
    "XM1 mid g out b sg13_lv_nmos L=0.13u W=1u\n"
    "R1 vdd mid 1k\n"
    "XD1 vdd pad 0 diodevdd_2kv\n"
)

# The #9494 families: a MIM-capacitor subcircuit call and an HBT subcircuit
# call.
_CAP_HBT_BODY = (
    "Vdd vdd 0 DC 1.2\nXC1 vdd mid cap_cmim l=7u w=7u\nXQ1 vdd base mid npn13G2\n"
)

_FIVE_FAMILY_BODY = _BODY + "XC1 vdd mid cap_cmim l=7u w=7u\nXQ1 vdd base mid npn13G2\n"


def _family_activity(tmp_path, monkeypatch, corners, body=_BODY, models_lib=None):
    """``{family: entry}`` of ``environment.monte_carlo.family_mismatch`` for an
    sg13g2 ``vary: "mismatch"`` request carrying ``corners`` (``None`` omits
    the block) over ``body`` and, when ``models_lib`` is given, that
    ``models.lib``."""
    _models_dir(tmp_path)
    (tmp_path / "body.spice").write_text(body)
    models: dict = {"pdk": "ihp-sg13g2", "pdk_root": str(tmp_path)}
    if models_lib is not None:
        models["lib"] = str(models_lib)
    spec: dict = {
        "netlist": "body.spice",
        "models": models,
        "monte_carlo": {"n": 2, "seed": 1, "vary": "mismatch"},
        "analysis": {"kind": "tran", "args": "1n 1u"},
    }
    if corners is not None:
        spec["corners"] = corners
    request = _write_request(tmp_path, spec)
    _stub_subprocess_run(monkeypatch)

    report = sim.run_sim(str(request))

    entries = report["environment"]["monte_carlo"]["family_mismatch"]
    return {entry["family"]: entry for entry in entries}


def _models_dir(tmp_path):
    """The stand-in PDK's ``libs.tech/ngspice/models`` directory (CI has no
    PDK), where a relative ``lib`` ref resolves under ``models.pdk``."""
    path = tmp_path / "ihp-sg13g2" / "libs.tech" / "ngspice" / "models"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _explicit_corner(tmp_path, *sections):
    """A ``corners.process`` block in the explicit ``{name, sections: [{lib,
    section}]}`` shape, one stand-in ``.lib`` file per section."""
    models_dir = _models_dir(tmp_path)
    refs = []
    for index, section in enumerate(sections):
        lib = models_dir / f"corner{index}.lib"
        lib.write_text(f".lib {section}\n.param x=1\n.endl {section}\n")
        refs.append({"lib": f"libs.tech/ngspice/models/{lib.name}", "section": section})
    return {"process": [{"name": "tt", "sections": refs}]}


@pytest.mark.parametrize(
    "sections, expected",
    [
        # The filer's request: mismatch sections for MOS and resistor, plain
        # diode section.
        (
            ("mos_tt_mismatch", "res_typ_mismatch", "dio_tt"),
            {"mosfet": True, "resistor": True, "diode": False},
        ),
        (
            ("mos_tt", "res_typ", "dio_tt"),
            {"mosfet": False, "resistor": False, "diode": False},
        ),
        # `*_stat` is process statistics (one shared draw), not mismatch.
        (
            ("mos_tt_stat", "res_typ_stat", "dio_tt_stat"),
            {"mosfet": False, "resistor": False, "diode": False},
        ),
        # Each family follows its own section, not its neighbour's.
        (
            ("mos_tt_mismatch", "res_typ", "dio_tt"),
            {"mosfet": True, "resistor": False, "diode": False},
        ),
        (
            ("mos_tt", "res_typ_mismatch", "dio_tt"),
            {"mosfet": False, "resistor": True, "diode": False},
        ),
        (
            ("mos_ss_mismatch", "res_wcs_mismatch", "dio_ss"),
            {"mosfet": True, "resistor": True, "diode": False},
        ),
        # No section of a family selected: that family stays "not determined".
        (
            ("dio_tt",),
            {"mosfet": None, "resistor": None, "diode": False},
        ),
        (
            ("mos_tt_mismatch", "dio_tt"),
            {"mosfet": True, "resistor": None, "diode": False},
        ),
    ],
)
def test_explicit_sections_resolve_each_family_from_its_own_sections(
    tmp_path, monkeypatch, sections, expected
):
    corners = _explicit_corner(tmp_path, *sections)

    by_family = _family_activity(tmp_path, monkeypatch, corners)

    assert {name: entry["active"] for name, entry in by_family.items()} == expected


@pytest.mark.parametrize(
    "sections, expected",
    [
        (
            ("cap_typ_mismatch", "hbt_typ_mismatch"),
            {"capacitor": True, "bipolar": True},
        ),
        (
            ("cap_typ", "hbt_typ"),
            {"capacitor": False, "bipolar": False},
        ),
        # `*_stat` is process statistics (one shared draw), not mismatch.
        (
            ("cap_typ_stat", "hbt_typ_stat"),
            {"capacitor": False, "bipolar": False},
        ),
        # Each family follows its own section, not its neighbour's.
        (
            ("cap_wcs_mismatch", "hbt_bcs"),
            {"capacitor": True, "bipolar": False},
        ),
        (
            ("cap_typ", "hbt_wcs_mismatch"),
            {"capacitor": False, "bipolar": True},
        ),
        # Mixed within one family: that family stays "not determined".
        (
            ("cap_typ_mismatch", "cap_bcs", "hbt_typ_mismatch"),
            {"capacitor": None, "bipolar": True},
        ),
        # No `cap_*` / `hbt_*` section selected: both stay "not determined".
        (
            ("mos_tt_mismatch", "res_typ_mismatch", "dio_tt"),
            {"capacitor": None, "bipolar": None},
        ),
    ],
)
def test_explicit_sections_resolve_capacitor_and_bipolar(
    tmp_path, monkeypatch, sections, expected
):
    corners = _explicit_corner(tmp_path, *sections)

    by_family = _family_activity(tmp_path, monkeypatch, corners, body=_CAP_HBT_BODY)

    assert {name: entry["active"] for name, entry in by_family.items()} == expected


def test_four_section_families_named_together_answer_independently(
    tmp_path, monkeypatch
):
    corners = _explicit_corner(
        tmp_path, "mos_tt_mismatch", "res_typ", "cap_typ_mismatch", "hbt_typ", "dio_tt"
    )

    by_family = _family_activity(tmp_path, monkeypatch, corners, body=_FIVE_FAMILY_BODY)

    assert {name: entry["active"] for name, entry in by_family.items()} == {
        "mosfet": True,
        "resistor": False,
        "capacitor": True,
        "bipolar": False,
        "diode": False,
    }


def test_no_corners_process_leaves_capacitor_and_bipolar_undetermined(
    tmp_path, monkeypatch
):
    by_family = _family_activity(tmp_path, monkeypatch, None, body=_CAP_HBT_BODY)

    for family in ("capacitor", "bipolar"):
        assert by_family[family]["active"] is None
        assert "set corners.process" in by_family[family]["note"]
        assert "#9494" in by_family[family]["note"]


@pytest.mark.parametrize(
    "sections, family, needles",
    [
        # An active note names the library that carries the per-instance draw.
        (
            ("cap_typ_mismatch", "hbt_typ"),
            "capacitor",
            ("cap_typ_mismatch", "capacitors_mod_mismatch.lib", "cap_carea_mm"),
        ),
        (
            ("cap_typ", "hbt_typ_mismatch"),
            "bipolar",
            ("hbt_typ_mismatch", "sg13g2_hbt_mod_mismatch.lib", "qarea"),
        ),
        # An inactive one names the section to select instead.
        (("cap_typ", "hbt_typ_mismatch"), "capacitor", ("cap_typ", "cap_typ_mismatch")),
        (("cap_typ_mismatch", "hbt_typ"), "bipolar", ("hbt_typ", "hbt_typ_mismatch")),
    ],
)
def test_capacitor_and_bipolar_notes_name_their_own_mechanism(
    tmp_path, monkeypatch, sections, family, needles
):
    corners = _explicit_corner(tmp_path, *sections)

    entry = _family_activity(tmp_path, monkeypatch, corners, body=_CAP_HBT_BODY)[family]

    for needle in needles:
        assert needle in entry["note"]
    assert "not independently verified" not in entry["note"]


def test_no_corners_process_leaves_mos_and_resistor_undetermined(tmp_path, monkeypatch):
    by_family = _family_activity(tmp_path, monkeypatch, None)

    assert by_family["mosfet"]["active"] is None
    assert by_family["resistor"]["active"] is None
    assert "set corners.process" in by_family["resistor"]["note"]
    # The diode answer does not depend on any section.
    assert by_family["diode"]["active"] is False


def test_diode_note_states_the_pdk_has_no_mismatch_model(tmp_path, monkeypatch):
    """`active: false` for a family the PDK cannot vary must say *why*, and
    name the files that back it, so it reads differently from a bare "not
    verified" `null`."""
    corners = _explicit_corner(tmp_path, "mos_tt_mismatch", "dio_tt")

    note = _family_activity(tmp_path, monkeypatch, corners)["diode"]["note"]

    for needle in ("v0.3.0", "cornerDIO.lib", "sg13g2_esd.lib", "diodes.lib"):
        assert needle in note
    assert "not independently verified" not in note


def _string_corner(tmp_path, *points):
    """A ``corners.process`` block with one ``{name, sections: [str, ...]}``
    bundle per ``(name, sections)`` point; every section named gets a
    stand-in ``.lib`` block in ``models.lib``, where a bare name resolves."""
    sections = [name for _, names in points for name in names]
    (tmp_path / "models.lib").write_text(
        "".join(f".lib {name}\n.endl {name}\n" for name in sections)
    )
    return {"process": [{"name": name, "sections": names} for name, names in points]}


@pytest.mark.parametrize(
    "points, expected_active, mixed, disagreeing",
    [
        pytest.param(
            [
                ("a", ["mos_tt_mismatch", "res_typ_mismatch"]),
                ("b", ["mos_tt_mismatch", "res_wcs"]),
            ],
            {"mosfet": True, "resistor": None, "diode": False},
            "resistor",
            ("res_typ_mismatch", "res_wcs"),
            id="resistor",
        ),
        pytest.param(
            [
                ("tt", ["mos_tt_mismatch", "res_typ_mismatch"]),
                ("ss", ["mos_ss", "res_typ_mismatch"]),
            ],
            {"mosfet": None, "resistor": True, "diode": False},
            "mosfet",
            ("mos_tt_mismatch", "mos_ss"),
            id="mosfet",
        ),
        # The issue's own request: no `res_*` section at all, so the resistor
        # keeps the static "section unknown" note in the same report.
        pytest.param(
            [("tt", ["mos_tt_mismatch"]), ("ss", ["mos_ss"])],
            {"mosfet": None, "resistor": None, "diode": False},
            "mosfet",
            ("mos_tt_mismatch", "mos_ss"),
            id="mosfet-only",
        ),
    ],
)
def test_mixed_sections_within_one_family_stay_undetermined(
    tmp_path, monkeypatch, points, expected_active, mixed, disagreeing
):
    """Two process corners whose own sections of one family disagree (one
    `*_mismatch`, one plain) cannot be summarised as one answer -- `null` for
    MOS and resistor alike. The note that comes with it names the disagreeing
    sections and says mismatch is active at some corners and not others
    (issue #9495): it must not fall back to the static "section unknown"
    note, whose "set corners.process" instruction misleads here. That note
    is still what a family with no section of its own selected gets."""
    corners = _string_corner(tmp_path, *points)

    by_family = _family_activity(
        tmp_path, monkeypatch, corners, models_lib=tmp_path / "models.lib"
    )

    activity = {name: entry["active"] for name, entry in by_family.items()}
    assert activity == expected_active
    entry = by_family[mixed]
    assert set(entry) == {"family", "active", "note"}
    note = entry["note"]
    for needle in (*disagreeing, "some selected corners and not others"):
        assert needle in note
    assert "set corners.process" not in note
    for family, active in expected_active.items():
        if active is None and family != mixed:
            assert "set corners.process" in by_family[family]["note"]


@pytest.mark.parametrize(
    "family, sections, expected",
    [
        ("mosfet", ["MOS_TT_MISMATCH"], True),  # case-insensitive, like before
        ("resistor", ["RES_TYP_MISMATCH"], True),
        ("resistor", ["res_typ_mismatch", "res_bcs_mismatch"], True),
        ("resistor", ["res_typ", "res_wcs_stat"], False),
        ("resistor", ["mos_tt_mismatch", "dio_tt"], None),  # none of its own
        ("resistor", ["res_typ_mismatch", "res_typ"], None),  # mixed
        ("resistor", [], None),
        ("resistor", None, None),
        ("capacitor", ["CAP_TYP_MISMATCH"], True),
        ("capacitor", ["cap_bcs_mismatch", "cap_wcs_mismatch"], True),
        ("capacitor", ["cap_typ", "cap_typ_stat"], False),
        ("capacitor", ["hbt_typ_mismatch", "dio_tt"], None),  # none of its own
        ("capacitor", ["cap_typ_mismatch", "cap_typ"], None),  # mixed
        ("capacitor", None, None),
        ("bipolar", ["HBT_TYP_MISMATCH"], True),
        ("bipolar", ["hbt_bcs_mismatch", "hbt_wcs_mismatch"], True),
        ("bipolar", ["hbt_typ", "hbt_typ_stat"], False),
        ("bipolar", ["cap_typ_mismatch", "dio_tt"], None),  # none of its own
        ("bipolar", ["hbt_typ_mismatch", "hbt_typ"], None),  # mixed
        ("bipolar", None, None),
    ],
)
def test_section_activity_helper(family, sections, expected):
    result = sim_mismatch_activity._sg13g2_section_activity(family, sections)

    assert (result["active"] if result else None) is expected


def test_sg13g2_capacitor_and_bipolar_static_entries_are_section_fallbacks():
    """Without a selected section the report falls back to the static entry,
    which must stay "not determined" rather than guess."""
    table = sim_mismatch_activity._MISMATCH_ACTIVITY

    for family, example in (
        ("capacitor", "cap_typ_mismatch"),
        ("bipolar", "hbt_typ_mismatch"),
    ):
        note = table[("sg13g2", family)]["note"]
        assert table[("sg13g2", family)]["active"] is None
        for needle in (example, "set corners.process", "#9494"):
            assert needle in note


def _mixed_case(family):
    """A helper case for ``family`` built from its own spec: its ``*_mismatch``
    example section and the plain section of the same corner."""
    mismatch = sim_mismatch_activity._SG13G2_SECTION_FAMILIES[family]["example"]
    plain = mismatch.removesuffix("_mismatch")
    return family, [plain, mismatch], [mismatch], [plain]


@pytest.mark.parametrize(
    "family, sections, mismatch_sections, plain_sections",
    [
        # Every family in the table, from its own spec: one added later
        # (#9494) gets the same treatment without a branch of its own.
        *[
            _mixed_case(family)
            for family in sorted(sim_mismatch_activity._SG13G2_SECTION_FAMILIES)
        ],
        # Case variants, repeated across corners, several on a side: each name
        # is listed once, as the request wrote it.
        pytest.param(
            "resistor",
            ["RES_TYP_MISMATCH", "res_bcs_mismatch", "res_wcs", "RES_TYP_MISMATCH"],
            ["RES_TYP_MISMATCH", "res_bcs_mismatch"],
            ["res_wcs"],
            id="case-variants",
        ),
    ],
)
def test_section_activity_helper_mixed_sections_return_their_own_entry(
    family, sections, mismatch_sections, plain_sections
):
    """The mix is a third return shape, not the ``None`` that keeps the static
    entry: same keys, ``active: None``, and a note naming each side once, as
    whole names."""
    result = sim_mismatch_activity._sg13g2_section_activity(family, sections)

    assert result is not None
    assert set(result) == {"active", "note"}
    assert result["active"] is None
    note = result["note"]
    mentioned = re.findall(r"\w+", note)
    for name in (*mismatch_sections, *plain_sections):
        assert mentioned.count(name) == 1
    assert "*_mismatch sections: " + ", ".join(mismatch_sections) in note
    assert "plain: " + ", ".join(plain_sections) in note
    assert "some selected corners and not others" in note
    assert "set corners.process" not in note


def test_other_pdk_families_keep_their_curated_entries():
    """The sg13g2 additions must not leak into the other curated PDKs."""
    table = sim_mismatch_activity._MISMATCH_ACTIVITY
    assert table[("gf180mcu", "resistor")]["active"] is False
    assert table[("sky130", "resistor")]["active"] is True
    assert table[("gf180mcu", "capacitor")]["active"] is False
    assert table[("sky130", "bipolar")]["active"] is True
    assert ("gf180mcu", "diode") not in table
    assert ("sky130", "diode") not in table
