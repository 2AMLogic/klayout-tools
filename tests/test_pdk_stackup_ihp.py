"""Curated IHP sg13g2 / sg13cmos5l stack-up tables (``klayout_tools.
pdk_stackup_ihp``, issue #10062), checked against the figures published in the
pinned upstream they cite -- ``IHP-GmbH/IHP-Open-PDK`` at ``266cbed6``: the
process specifications' layer-thickness tables, the ITF files' dielectric
pitches, permittivities and resistances, and the conductivity arithmetic of the
openEMS/Palace stackups. Every published figure below is transcribed
independently of the module under test. The live tech-LEF overlay through IHP's
own ``lef/*_tech.lef`` layout is covered by
``tests/test_pdk_stackup_ihp_lef.py``.
"""

import pytest

from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk_stackup
from klayout_tools.pdk_stackup_ihp import SG13CMOS5L_STACKUP, SG13G2_STACKUP

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

# --------------------------------------------------------------------------- #
# Published figures, transcribed independently of the module under test.
# --------------------------------------------------------------------------- #

#: SG13G2 Process Specification Rev. 1.2, section 2.16 "Layer Thickness
#: Values", plus the 400 nm `Activ` level of its Fig. 1.1.1 cross-section
#: (`ihp-sg13g2/libs.doc/doc/SG13G2_os_process_spec.pdf` @ 266cbed6), in nm.
#: SG13CMOS5L Process Specification Rev. 0.2, section 3.6, states the same
#: values for every level it keeps.
_SPEC_NM = {
    "ACTIV": 400,
    "TILD0": 640,
    "TMET1": 420,
    "TILD1": 540,
    "TMET2": 490,
    "TILD2": 540,
    "TMET3": 490,
    "TILD3": 540,
    "TMET4": 490,
    "TILD4": 540,
    "TMET5": 490,
    "TILDTM1": 850,
    "TTM1": 2000,
    "TILTM2": 2800,
    "TTM2": 3000,
    "TPASS1": 1500,
    "TPASS2": 400,
}

#: Each cross-section bottom-up: (level, the parameter(s) giving its
#: thickness). An isolator is filled by the via level named for it. The
#: CMOS-only variant drops Via4, Metal5, TopVia2 and TopMetal2, so its
#: TopVia1 sits directly on Metal4 and everything above shifts down.
_SG13G2_COLUMN = [
    ("pmd", "ACTIV", "TILD0"),  # Activ level + ILDO, one slab
    ("Metal1", "TMET1"),
    ("Via1", "TILD1"),
    ("Metal2", "TMET2"),
    ("Via2", "TILD2"),
    ("Metal3", "TMET3"),
    ("Via3", "TILD3"),
    ("Metal4", "TMET4"),
    ("Via4", "TILD4"),
    ("Metal5", "TMET5"),
    ("TopVia1", "TILDTM1"),
    ("TopMetal1", "TTM1"),
    ("TopVia2", "TILTM2"),
    ("TopMetal2", "TTM2"),
    ("TPASS1", "TPASS1"),
    ("TPASS2", "TPASS2"),
]
_SG13CMOS5L_COLUMN = [
    entry
    for entry in _SG13G2_COLUMN
    if entry[0] not in ("Via4", "Metal5", "TopVia2", "TopMetal2")
]


def _spec_elevations(column=_SG13G2_COLUMN):
    """z0/z1 of every cross-section level in um, accumulated from z = 0."""
    elevations = {}
    z = 0.0
    for entry in column:
        top = z + sum(_SPEC_NM[p] for p in entry[1:]) / 1000.0
        elevations[entry[0]] = (z, top)
        z = top
    return elevations


_SG13G2_LEVELS = [
    "Metal1",
    "Via1",
    "Metal2",
    "Via2",
    "Metal3",
    "Via3",
    "Metal4",
    "Via4",
    "Metal5",
    "TopVia1",
    "TopMetal1",
    "TopVia2",
    "TopMetal2",
]
_SG13CMOS5L_LEVELS = [
    "Metal1",
    "Via1",
    "Metal2",
    "Via2",
    "Metal3",
    "Via3",
    "Metal4",
    "TopVia1",
    "TopMetal1",
]

_VARIANTS = [
    (SG13G2_STACKUP, _SG13G2_COLUMN, _SG13G2_LEVELS),
    (SG13CMOS5L_STACKUP, _SG13CMOS5L_COLUMN, _SG13CMOS5L_LEVELS),
]

#: `ihp-sg13g2/libs.tech/parasitics/itf/sg13g2_typ.itf` @ 266cbed6 (and
#: `ihp-sg13cmos5l/.../sg13cmos5l_typ.itf`): THICKNESS of each conductor and
#: of the dielectric listed above it. `"__over__"` pairs each dielectric with
#: the conductor embedded below it and the conductor above it (`None`: the
#: dielectric extends over the top metal).
_ITF_SG13G2 = {
    "TopMetal2": 3.0,
    "oxTopMetal2": 4.5,
    "TopMetal1": 2.0,
    "oxTopMetal1": 4.8,
    "Metal5": 0.490,
    "ox5": 1.34,
    "Metal4": 0.490,
    "ox4": 1.03,
    "Metal3": 0.490,
    "ox3": 1.03,
    "Metal2": 0.490,
    "ox2": 1.03,
    "Metal1": 0.420,
    "ox1": 0.960,
    "__over__": [
        ("oxTopMetal2", "TopMetal2", None),
        ("oxTopMetal1", "TopMetal1", "TopMetal2"),
        ("ox5", "Metal5", "TopMetal1"),
        ("ox4", "Metal4", "Metal5"),
        ("ox3", "Metal3", "Metal4"),
        ("ox2", "Metal2", "Metal3"),
        ("ox1", "Metal1", "Metal2"),
    ],
}
_ITF_SG13CMOS5L = {
    "TopMetal1": 2.0,
    "oxTopMetal1": 3.5,
    "Metal4": 0.490,
    "ox4": 1.34,
    "Metal1": 0.420,
    "ox1": 0.960,
    "__over__": [
        ("oxTopMetal1", "TopMetal1", None),
        ("ox4", "Metal4", "TopMetal1"),
        ("ox1", "Metal1", "Metal2"),
    ],
}

#: ITF typical `RPSQ` (ohm/sq) and `RPV` with `AREA` (ohm, um^2).
_ITF_RPSQ = {
    "Metal1": 0.110,
    "Metal2": 0.088,
    "Metal3": 0.088,
    "Metal4": 0.088,
    "Metal5": 0.088,
    "TopMetal1": 0.018,
    "TopMetal2": 0.011,
}
_ITF_RPV = {
    "Via1": (9.0, 0.0361),
    "Via2": (9.0, 0.0361),
    "Via3": (9.0, 0.0361),
    "Via4": (9.0, 0.0361),
    "TopVia1": (2.2, 0.1764),
    "TopVia2": (1.1, 0.81),
}

#: `Conductivity` (S/m) of the openEMS stackup at 74e612e8
#: (`XML_stackup/latest/IHP/SG13G2_FDTD_300um.xml`), to its 3-4 digits.
_EM_CONDUCTIVITY = {
    "Metal1": 21640000.0,
    "Metal2": 23190000.0,
    "Metal3": 23190000.0,
    "Metal4": 23190000.0,
    "Metal5": 23190000.0,
    "TopMetal1": 27800000.0,
    "TopMetal2": 30300000.0,
    "Via1": 1660000.0,
    "Via2": 1660000.0,
    "Via3": 1660000.0,
    "Via4": 1660000.0,
    "TopVia1": 2191000.0,
    "TopVia2": 3143000.0,
}

#: Section 2.17 "Parasitic Capacitances" targets (aF/um^2) with the isolator
#: they cross and the two metal levels it separates.
_SPEC_AREA_CAPS = [
    ("CAMET1/2", 68.0, "TILD1", "Metal1", "Metal2"),
    ("CATOPMET1", 42.5, "TILDTM1", "Metal5", "TopMetal1"),
    ("CATOPMET2", 13.0, "TILTM2", "TopMetal1", "TopMetal2"),
]

#: `ihp-sg13g2/libs.tech/klayout/tech/sg13g2.map` @ 266cbed6.
_IHP_GDS = {
    "Metal1": "8/0",
    "Via1": "19/0",
    "Metal2": "10/0",
    "Via2": "29/0",
    "Metal3": "30/0",
    "Via3": "49/0",
    "Metal4": "50/0",
    "Via4": "66/0",
    "Metal5": "67/0",
    "TopVia1": "125/0",
    "TopMetal1": "126/0",
    "TopVia2": "133/0",
    "TopMetal2": "134/0",
}


def _extents(table):
    """name -> (z0, z1) for every conductor, in stack order."""
    return {
        name: (z0, z0 + thickness)
        for name, _kind, _lef, _gds, _material, z0, thickness in table["conductors"]
    }


def _slabs(table):
    return {name: (z0, z1) for name, _m, z0, z1, _eps, _note in table["dielectrics"]}


def _assert_partitioned_and_embedded(table):
    slabs = list(_slabs(table).values())
    assert slabs[0][0] == 0.0
    for current, following in zip(slabs, slabs[1:], strict=False):
        assert current[1] == pytest.approx(following[0], abs=1e-9)
    for name, (z0, z1) in _extents(table).items():
        containing = [
            n for n, (d0, d1) in _slabs(table).items() if d0 <= z0 and z1 <= d1 + 1e-9
        ]
        assert len(containing) == 1, (name, containing)


# --------------------------------------------------------------------------- #
# 1. The curated tables against the published figures.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("table", "column", "levels"), _VARIANTS, ids=["sg13g2", "sg13cmos5l"]
)
def test_every_conductor_sits_where_its_cross_section_puts_it(table, column, levels):
    """Each conductor's z-extent equals its own specification's cross-section
    accumulated from z = 0."""
    published = _spec_elevations(column)
    curated = _extents(table)
    assert list(curated) == levels
    for name, extent in curated.items():
        assert extent == pytest.approx(published[name]), name


@pytest.mark.parametrize(
    "table", [SG13G2_STACKUP, SG13CMOS5L_STACKUP], ids=["sg13g2", "sg13cmos5l"]
)
def test_conductor_stack_is_gap_free(table):
    extents = list(_extents(table).values())
    for (_z0, top), (next_z0, _next_top) in zip(extents, extents[1:], strict=False):
        assert top == pytest.approx(next_z0, abs=1e-9)


@pytest.mark.parametrize(
    ("table", "column", "_levels"), _VARIANTS, ids=["sg13g2", "sg13cmos5l"]
)
def test_dielectrics_partition_the_stack_and_embed_every_conductor(
    table, column, _levels
):
    """Dielectric adjacency and conductor containment in the default
    curated-thickness mode: a contiguous partition from z = 0 to the top of
    the passivation, each conductor inside exactly one slab."""
    _assert_partitioned_and_embedded(table)
    assert _slabs(table)["passivation"] == pytest.approx(
        _spec_elevations(column)["TPASS2"]
    )


def test_sg13g2_slab_boundaries_are_the_cross_section_isolators():
    published = _spec_elevations()
    slabs = _slabs(SG13G2_STACKUP)
    assert list(slabs) == [
        "pmd",
        "ild2",
        "ild3",
        "ild4",
        "ild5",
        "ild6",
        "ild7",
        "ild8",
        "passivation",
    ]
    assert slabs["pmd"] == pytest.approx(published["pmd"])
    assert slabs["ild2"] == pytest.approx(
        (published["Metal1"][0], published["Metal2"][0])
    )
    assert slabs["ild6"] == pytest.approx(
        (published["Metal5"][0], published["TopMetal1"][0])
    )
    assert slabs["ild7"] == pytest.approx(
        (published["TopMetal1"][0], published["TopMetal2"][0])
    )
    assert slabs["ild8"] == pytest.approx(
        (published["TopMetal2"][0], published["TPASS1"][1])
    )  # the TopMetal2 level plus the TPASS1 oxide over it
    assert slabs["passivation"] == pytest.approx(published["TPASS2"])


def test_sg13cmos5l_top_levels_follow_its_own_specification():
    """SG13CMOS5L Process Specification Rev. 0.2, section 3.6: `TILDTM1`
    850 nm between Metal4 and TopMetal1, then `TPASS1` 1500 nm oxide and
    `TPASS2` 400 nm SiN -- so TopMetal1 sits 1.03 um (Via4 + Metal5) lower
    than in sg13g2, which still has those two levels under it."""
    published = _spec_elevations(_SG13CMOS5L_COLUMN)
    assert published["TopMetal1"] == pytest.approx((5.40, 7.40))
    assert published["TPASS2"] == pytest.approx((8.90, 9.30))
    assert _spec_elevations()["TopMetal1"][0] - published["TopMetal1"][
        0
    ] == pytest.approx(1.03)
    assert _extents(SG13CMOS5L_STACKUP)["TopVia1"] == pytest.approx(
        (published["Metal4"][1], published["TopMetal1"][0])
    )
    slabs = _slabs(SG13CMOS5L_STACKUP)
    assert slabs["ild5"] == pytest.approx(
        (published["Metal4"][0], published["TopMetal1"][0])
    )
    assert slabs["ild6"] == pytest.approx(
        (published["TopMetal1"][0], published["TPASS1"][1])
    )  # the TopMetal1 level plus the TPASS1 oxide over it
    assert set(slabs) == {"pmd", "ild2", "ild3", "ild4", "ild5", "ild6", "passivation"}


@pytest.mark.parametrize(
    ("itf", "table"),
    [(_ITF_SG13G2, SG13G2_STACKUP), (_ITF_SG13CMOS5L, SG13CMOS5L_STACKUP)],
    ids=["sg13g2", "sg13cmos5l"],
)
def test_itf_dielectric_thickness_embeds_the_conductor_below_it(itf, table):
    """The ITF is a second IHP statement of the same z axis: each dielectric's
    THICKNESS is the conductor below it plus the clear gap above that
    conductor's top, so the ITF corroborates the elevations rather than
    disagreeing with them."""
    conductors = _extents(table)
    for dielectric, below, above in itf["__over__"]:
        top = conductors[below][1]
        gap = (
            _SPEC_NM["TPASS1"] / 1000.0 if above is None else conductors[above][0] - top
        )
        assert itf[dielectric] == pytest.approx(itf[below] + gap, abs=1e-9), dielectric


def test_permittivity_is_corroborated_by_the_area_capacitances():
    """eps_r = C_area * d / eps0 over each published metal-to-metal area
    capacitance lands on the curated 4.1 to within 1.2%."""
    conductors = _extents(SG13G2_STACKUP)
    for name, area_cap, isolator, below, above in _SPEC_AREA_CAPS:
        thickness = _SPEC_NM[isolator] / 1000.0
        assert conductors[above][0] - conductors[below][1] == pytest.approx(thickness)
        derived = area_cap * thickness / pdk_stackup.VACUUM_PERMITTIVITY_AF_PER_UM
        assert derived == pytest.approx(4.1, rel=0.012), name
    for table in (SG13G2_STACKUP, SG13CMOS5L_STACKUP):
        for name, _m, _z0, _z1, permittivity, _note in table["dielectrics"]:
            assert permittivity == (6.6 if name == "passivation" else 4.1), name


def test_itf_resistances_reproduce_the_em_stackup_conductivities():
    """sigma = 1 / (RPSQ * t) and sigma = via height / (RPV * AREA) reproduce
    the openEMS/Palace `Conductivity` values to the digits they carry (0.2%)
    -- the arithmetic that shows those stackups were derived from the ITF."""
    thickness = {n: z1 - z0 for n, (z0, z1) in _extents(SG13G2_STACKUP).items()}
    for layer, rpsq in _ITF_RPSQ.items():
        sigma = 1.0 / (rpsq * thickness[layer] * 1e-6)
        assert sigma == pytest.approx(_EM_CONDUCTIVITY[layer], rel=2e-3), layer
    for via, (rpv, area) in _ITF_RPV.items():
        sigma = thickness[via] * 1e-6 / (rpv * area * 1e-12)
        assert sigma == pytest.approx(_EM_CONDUCTIVITY[via], rel=2e-3), via


def test_pmd_permittivity_is_the_series_weighted_value_of_its_films():
    """The one composite slab -- fox 0.40 um / ER 3.95, nitride 0.05 / 6.5,
    dummyOx 0.59 / 4.1 in `sg13g2_typ.itf` -- has a series-weighted eps_r of
    4.11, and the specification gives the ILDO as d_eff = 620 nm at 4.1."""
    series = 0.40 / 3.95 + 0.05 / 6.5 + 0.59 / 4.1
    assert 1.04 / series == pytest.approx(4.1, abs=0.02)
    assert _slabs(SG13G2_STACKUP)["pmd"] == (0.0, 1.04)
    assert _slabs(SG13CMOS5L_STACKUP)["pmd"] == (0.0, 1.04)


@pytest.mark.parametrize(
    "table", [SG13G2_STACKUP, SG13CMOS5L_STACKUP], ids=["sg13g2", "sg13cmos5l"]
)
def test_gds_layers_and_lef_names_match_the_ihp_files(table):
    for name, _kind, lef_layer, gds_layer, *_rest in table["conductors"]:
        assert gds_layer == _IHP_GDS[name]
        assert lef_layer == name  # the tech LEF's own spelling, verbatim


@pytest.mark.parametrize(
    "table", [SG13G2_STACKUP, SG13CMOS5L_STACKUP], ids=["sg13g2", "sg13cmos5l"]
)
def test_materials_are_aluminium_with_no_asserted_via_plug_metal(table):
    """Section 1 of each specification: "5 thin Al metal layers, two thick Al
    metal layers". No open IHP source names the via-plug metal, so none is
    asserted."""
    for name, kind, _lef, _gds, material, _z0, _t in table["conductors"]:
        if kind == "conductor":
            assert material == "aluminium", name
        else:
            assert "not stated" in material, name


@pytest.mark.parametrize(
    "table", [SG13G2_STACKUP, SG13CMOS5L_STACKUP], ids=["sg13g2", "sg13cmos5l"]
)
def test_curated_resistance_is_the_itf_typical_column(table):
    """The curated fallback is the ITF's target column, which each
    specification's resistance table brackets between its min and max
    (RSMET1 85/110/135, RSMET2..5 73/88/103, RSTM1 15/18/21, RSTM2
    7.5/11/14.5 mohm/sq; RVIA1..4 5/9/20, RTV1 1/2.2/4, RTV2 0.5/1.1/2.2 ohm)."""
    for name, kind, lef_layer, *_ in table["conductors"]:
        published = table["curated_resistance"][lef_layer]
        if kind == "conductor":
            assert published == {"sheet_resistance_ohm_per_sq": _ITF_RPSQ[name]}
        else:
            assert published == {"via_resistance_ohm": _ITF_RPV[name][0]}


# --------------------------------------------------------------------------- #
# 2. The substrate: IHP's epi on bulk, as `substrate_layers`.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "table", [SG13G2_STACKUP, SG13CMOS5L_STACKUP], ids=["sg13g2", "sg13cmos5l"]
)
def test_substrate_layers_split_the_legacy_substrate_at_the_epi_interface(table):
    """Fig. 1.1.2 / Fig. 1.2: a 3750 nm, 20 ohm-cm epi on a 750 um, 50 ohm-cm
    bulk. The layers are contiguous and bottom-to-top, share the bulk-epi
    boundary, and together span exactly the legacy `substrate` interval."""
    layers = pdk_stackup._substrate_layers(table)
    substrate = table["substrate"]
    assert [layer["name"] for layer in layers] == ["bulk", "epi"]
    assert [(layer["z0_um"], layer["z1_um"]) for layer in layers] == [
        (-753.75, -3.75),
        (-3.75, 0.0),
    ]
    assert layers[0]["z1_um"] == layers[1]["z0_um"] == -3.75
    assert (layers[0]["z0_um"], layers[-1]["z1_um"]) == (
        substrate["z0_um"],
        substrate["z1_um"],
    )


def test_substrate_figures_are_the_published_ones():
    """The legacy single figure is the bulk's (RSBLK target 50 ohm-cm; the EM
    stackups' `Substrate` material is 2.0 S/m = 1 / (50 ohm-cm), `EPI` is
    5.0 S/m = 1 / (20 ohm-cm)). The epi's 20 ohm-cm lives only in
    `substrate_layers`; nothing blends it into the legacy block."""
    bulk, epi = pdk_stackup._substrate_layers(SG13G2_STACKUP)
    assert bulk["resistivity_ohm_cm"] == 50.0
    assert 1.0 / (bulk["resistivity_ohm_cm"] * 1e-2) == pytest.approx(2.0)
    assert epi["resistivity_ohm_cm"] == 20.0
    assert 1.0 / (epi["resistivity_ohm_cm"] * 1e-2) == pytest.approx(5.0)
    assert (
        SG13G2_STACKUP["substrate"]["resistivity_ohm_cm"] == bulk["resistivity_ohm_cm"]
    )
    assert 37.5 < bulk["resistivity_ohm_cm"] < 62.5  # RSBLK min / max
    for layer in (bulk, epi):
        assert layer["material"] == "silicon"
        assert layer["permittivity"] == 11.9  # stated by IHP, not a textbook value
        assert layer["loss_tangent"] is None  # never characterized -> null
        assert layer["source"]
