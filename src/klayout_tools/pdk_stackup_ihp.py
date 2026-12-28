"""Curated IHP-Open-PDK BEOL stack-up tables for ``klt pdk stackup`` (issue
#10062).

Two tables -- ``sg13g2`` and ``sg13cmos5l`` -- transcribed from one pinned
upstream: ``IHP-GmbH/IHP-Open-PDK`` at commit
``266cbed6138836b16a0e19f3728d1f515007870a`` (release tag ``v.0.4.0``,
2026-11-19, Apache-2.0). That commit records IHP's two EM-solver stackup
submodules at ``ihp-sg13g2/libs.tech/openems`` =
``74e612e819e77bc38c92e19c1143049528e0c147`` (``VolkerMuehlhaus/
openems_ihp_sg13g2``, since renamed ``gds2openEMS``) and
``ihp-sg13g2/libs.tech/palace`` =
``c8abeadc6ef8e4126d82f02a6adfd58c5b893c50``
(``VolkerMuehlhaus/gds2palace_ihp_sg13g2``). Every path below is relative to
that commit's tree. Nothing comes from an NDA'd source or a third-party EM
reconstruction: IHP itself ships the process specification, the interconnect
technology file (ITF), a KLayout XSection script written for EM modelling,
and the two solver stackups, and they agree with each other.

The data half of :mod:`klayout_tools.pdk_stackup`, which imports these
tables and owns all logic. Pure data: nothing is imported from
:mod:`klayout_tools` here. The sky130/gf180mcu tables live in
:mod:`klayout_tools.pdk_stackup_sky130` and
:mod:`klayout_tools.pdk_stackup_gf180mcu` and the asap7 table in
:mod:`klayout_tools.pdk_stackup_asap7`.
"""

from __future__ import annotations

from typing import Any

#: Via-level material string for both IHP tables. The open sources state the
#: metal levels are aluminium (each process specification's section 1) but
#: name no via-plug metal -- the only plug statement is the ``RCONT``,
#: "contribution of a single W-plug" footnote of the SG13G2 specification's
#: attachment A, which describes the *contact* level, not ``Via1``-``Via4`` or
#: ``TopVia1``/``TopVia2``. A plug metal is therefore not asserted.
_VIA_MATERIAL = "via plug (metal not stated in open IHP sources)"

#: The wafer both IHP processes are built on, shared by the two tables (each
#: process specification draws the identical ``Fig. 1.1.2``/``Fig. 1.2``):
#: a 3.75 um, 20 ohm-cm epitaxial layer on a 750 um, 50 ohm-cm bulk.
_SUBSTRATE_SOURCE = (
    "permittivity: 11.9, stated for both the epitaxial layer and the bulk by"
    " the IHP process specification (Fig. 1.1.2 of SG13G2_os_process_spec.pdf,"
    " Fig. 1.2 of SG13CMOS5L_os_process_spec.pdf) and by the openEMS/Palace"
    " stackups' `Substrate`/`EPI` materials -- an IHP-published figure, unlike"
    " the textbook value of the sky130/gf180mcu entries. resistivity_ohm_cm:"
    " 50, the bulk figure: `Substrate Resistivity RSBLK 37.5 / 50 / 62.5"
    " ohm-cm` (min/target/max) in section 2.13 of the SG13G2 specification"
    " and section 3.1 of the SG13CMOS5L one, and `Si bulk, 50 ohm-cm` in"
    " their cross-section figures"
    " (Conductivity = 2.0 S/m in both EM stackups: 1 / (50 ohm-cm) = 2.0"
    " S/m). The 3.75 um, 20 ohm-cm epitaxial layer that the surface and every"
    " device sit in is NOT blended into this single figure -- it is its own"
    " element of `substrate_layers` (issue #10062). A consumer that must"
    " treat the wafer as one homogeneous half-space (the spreading-resistance"
    " estimate, for example) gets the bulk figure, which carries every"
    " current path longer than the epi is thick. z1_um = 0 is this table's"
    " elevation origin, the top of the silicon substrate -- the origin of"
    " IHP's own EM cross-sections. z0_um: -753.75 is the figure's `Si bulk,"
    " 750 um` plus the 3.75 um epi on top of it; IHP publishes its wafer"
    " thickness, so unlike the sky130/gf180mcu entries no SEMI standard figure"
    " is substituted"
)

_IHP_SUBSTRATE: dict[str, Any] = {
    "name": "substrate",
    "material": "silicon",
    "z0_um": -753.75,
    "z1_um": 0.0,
    "resistivity_ohm_cm": 50.0,
    "permittivity": 11.9,
    "loss_tangent": None,
    "source": _SUBSTRATE_SOURCE,
}

#: Ordered bottom to top, contiguous, and together spanning exactly the
#: legacy ``substrate`` interval above (asserted in ``tests/
#: test_pdk_stackup_ihp.py``). ``loss_tangent`` is ``null`` in both: no open
#: IHP source states one, and the EM stackups' ``DielectricLossTangent="0"``
#: is a solver's lossless-material default, not a characterized value.
_IHP_SUBSTRATE_LAYERS: list[dict[str, Any]] = [
    {
        "name": "bulk",
        "material": "silicon",
        "z0_um": -753.75,
        "z1_um": -3.75,
        "resistivity_ohm_cm": 50.0,
        "permittivity": 11.9,
        "loss_tangent": None,
        "source": (
            "IHP-Open-PDK 266cbed6, process specification cross-section"
            " (`Si bulk, eR = 11.9, 50 ohm-cm, 750 um`) and substrate"
            " resistivity table (`RSBLK 37.5 / 50 / 62.5 ohm-cm`, target 50);"
            " openEMS XML_stackup/latest/IHP/SG13G2_FDTD_300um.xml @"
            " 74e612e8 and Palace XML_stackup/latest/IHP/SG13G2_FEM_200um.xml"
            " @ c8abeadc carry the same layer as material `Substrate`"
            " (Semiconductor, Permittivity 11.9, Conductivity 2.0 S/m)"
        ),
    },
    {
        "name": "epi",
        "material": "silicon",
        "z0_um": -3.75,
        "z1_um": 0.0,
        "resistivity_ohm_cm": 20.0,
        "permittivity": 11.9,
        "loss_tangent": None,
        "source": (
            "IHP-Open-PDK 266cbed6, process specification cross-section"
            " (`Epi layer, 3750 nm, eR = 11.9, 20 ohm-cm`); openEMS"
            " XML_stackup/latest/IHP/SG13G2_FDTD_300um.xml @ 74e612e8 and"
            " Palace XML_stackup/latest/IHP/SG13G2_FEM_200um.xml @ c8abeadc"
            " carry it as material `EPI` (Semiconductor, Permittivity 11.9,"
            " Conductivity 5.0 S/m = 1 / (20 ohm-cm)) under dielectric `EPI`"
            " Thickness 3.7500, directly below the `SiO2` dielectric"
        ),
    },
]

#: The one slab below Metal1. Its permittivity is the series-weighted value
#: of the three films the ITF names in it (re-derived in the tests):
#: 1.04 / (0.40/3.95 + 0.05/6.5 + 0.59/4.1) = 4.11 -> 4.1.
_PMD_NOTE = (
    "spans the planarized FEOL topography and the ILDO: the 400 nm"
    " `Activ`/STI level of the process specification's cross-section plus"
    " `TILD0` 640 nm (oxide 590 nm + nitride 50 nm, `dummyOx` + `nitride` in"
    " sg13g2_typ.itf), lumped into one planar slab exactly as IHP's own EM"
    " cross-section models them (`imd0 = deposit(t_activ + t_cont)` in"
    " sg13g2_for_EM.xs). FEOL conductors (`Cont`, `GatPoly`, `Activ`) are"
    " deliberately not emitted. The slab's permittivity is 4.1: the"
    " series-weighted value of its ITF films (fox ER=3.95, nitride ER=6.5,"
    " dummyOx ER=4.1) is 4.11, and the specification gives the ILDO as"
    " `d_eff = 620 nm` at `eR = 4.1`"
)

#: IHP sg13g2 BEOL stack-up (issue #10062).
#:
#: **Elevation/thickness source** --
#: ``ihp-sg13g2/libs.doc/doc/SG13G2_os_process_spec.pdf`` (SG13G2 Process
#: Specification Rev. 1.2, shipped in the PDK), section 2.16 "Layer Thickness
#: Values" and the cross-section of Fig. 1.1.1. Transcribed verbatim (nm):
#:
#:     TMET1 420   TMET2..TMET5 490   TTM1 2000   TTM2 3000
#:     TILD0 640   (between Metal1 and Activ)
#:     TILD1..TILD4 540
#:     TILDTM1 850  (between TopMetal1 and Metal5)
#:     TILTM2 2800  (between TopMetal2 and TopMetal1)
#:     TPASS1 1500  (oxide layer)   TPASS2 400  (SiN layer)
#:
#: plus the 400 nm ``Activ`` level Fig. 1.1.1 draws below ``Cont``. The stack
#: is cumulative from z = 0, the silicon surface (the origin of IHP's EM
#: cross-sections, see :data:`_IHP_SUBSTRATE`): 0.40 + 0.64 = 1.04 is Metal1's
#: bottom, each via fills the whole isolator thickness up to the next metal's
#: bottom (1.04 + 0.42 = 1.46, + 0.54 = 2.00, + 0.49 = 2.49, + 0.54 = 3.03,
#: 3.52, 4.06, 4.55, 5.09, 5.58, + 0.85 = 6.43, + 2.0 = 8.43, + 2.8 = 11.23,
#: + 3.0 = 14.23, + 1.5 = 15.73, + 0.4 = 16.13), so it is gap-free by
#: construction (asserted in ``tests/test_pdk_stackup_ihp.py``).
#:
#: **Corroboration** -- three more IHP files state the same z axis:
#:
#: - ``ihp-sg13g2/libs.tech/klayout/tech/xsect/sg13g2_for_EM.xs`` (IHP's
#:   KLayout XSection script for EM simulation): ``substrate = bulk; z = 0``,
#:   then ``t_activ 0.4``, ``t_cont 0.64``, ``t_metal1 0.42``, ``t_via1..4
#:   0.54``, ``t_metal2..5 0.49``, ``t_topvia1 0.85``, ``t_tm1 2.0``,
#:   ``t_topvia2 2.8``, ``t_tm2 3``, ``t_passi1 1.5``, ``t_passi2 0.4``.
#: - The openEMS stackup submodule at 74e612e8,
#:   ``XML_stackup/latest/IHP/SG13G2_FDTD_300um.xml``: per-layer ``Zmax``
#:   0.42 / 0.54 / 0.49 / 0.54 / 0.49 / 0.54 / 0.49 / 0.54 / 0.49 / 0.8503 /
#:   2.0 / 2.8 / 3.0 and ``SiO2`` dielectric ``Thickness="15.7303"`` over
#:   ``EPI`` 3.75 -- 15.7303 is z = 0 to the top of ``TPASS1`` here (that
#:   stackup gives TopVia1 as 0.8503 um; the specification, the ``.xs``
#:   script and the Palace stackup all say 0.85).
#: - ``ihp-sg13g2/libs.tech/parasitics/itf/sg13g2_typ.itf``, whose dielectric
#:   ``THICKNESS`` spans one full pitch (the conductor embedded below it plus
#:   the clear gap above that conductor's top):
#:
#:       ox1          0.960 = Metal1    0.420 + TILD1   0.540
#:       ox2..ox4     1.03  = Metal2..5 0.490 + TILD2-4 0.540
#:       ox5          1.34  = Metal5    0.490 + TILDTM1 0.850
#:       oxTopMetal1  4.8   = TopMetal1 2.0   + TILTM2  2.8
#:       oxTopMetal2  4.5   = TopMetal2 3.0   + TPASS1  1.5
#:       nitTop       0.4   = TPASS2
#:       dummyOx 0.59 + nitride 0.05 = 0.64 = TILD0
#:
#: **Permittivity source** -- the same ITF's ``ER``: 4.1 on ``ox1``..``ox5``,
#: ``oxTopMetal1``, ``oxTopMetal2`` and ``dummyOx``; 6.6 on ``nitTop`` (the
#: process specification agrees: ``eR = 4.1 +/- 0.1`` on every interlayer
#: dielectric and ``6.6 +/- 0.1`` on the 400 nm passivation). Corroborated by
#: the specification's section 2.17 area capacitances over the isolator
#: thickness of section 2.16, ``eps_r = C_area * d / eps0`` with eps0 =
#: 8.854 aF/um (re-derived in ``tests/test_pdk_stackup_ihp.py``):
#:
#:     CAMET1/2    68   aF/um^2 @ TILD1   0.54 um  ->  eps_r = 4.15
#:     CATOPMET1   42.5 aF/um^2 @ TILDTM1 0.85 um  ->  eps_r = 4.08
#:     CATOPMET2   13   aF/um^2 @ TILTM2  2.8  um  ->  eps_r = 4.11
#:
#: **Resistance source** -- the ITF's typical ``RPSQ``/``RPV`` are the curated
#: fallback (the table's ``curated_resistance`` below, used only when no tech
#: LEF states a value), and the openEMS/Palace conductivities re-derive from
#: them to the digits those stackups carry (re-derived in
#: ``tests/test_pdk_stackup_ihp.py``): ``sigma = 1 / (RPSQ * t)`` gives Metal1
#: 1/(0.110 * 0.42e-6) = 21.64e6, Metal2..5 23.19e6, TopMetal1 27.8e6,
#: TopMetal2 30.3e6 S/m, and ``sigma = h / (RPV * AREA)`` gives Via1..4
#: 0.54e-6/(9 * 0.0361e-12) = 1.66e6, TopVia1 2.191e6, TopVia2 3.143e6 S/m --
#: the stackups' own numbers.
#: The install's tech LEF normally wins over these (it states ``RESISTANCE
#: RPERSQ`` = the specification's *max* column, 0.135 / 0.103 / 0.021 / 0.0145
#: ohm/sq); see :func:`klayout_tools.pdk_stackup.stackup`.
#:
#: **Material source** -- section 1: "The backend option offers 5 thin Al
#: metal layers, two thick Al metal layers (2 and 3 um thick)". Via-plug metal
#: is not stated: see :data:`_VIA_MATERIAL`.
#:
#: **GDS layer/datatype source** --
#: ``ihp-sg13g2/libs.tech/klayout/tech/sg13g2.map`` (IHP's own LEF/DEF
#: layer map), cross-checked against the ``layer("8/0")``-style statements of
#: ``sg13g2_for_EM.xs`` and the ``LayerInfo`` table of
#: ``libs.tech/klayout/python/sg13g2_pycell_lib/sg13_tech_info.py``. The
#: issue also names ``sg13g2_tech.json``; at the pinned commit its ``Layers``
#: object is empty, so the mapping is taken from those three files instead.
#:
#: **Tech-LEF layer names** -- ``ihp-sg13g2/libs.ref/sg13g2_stdcell/lef/
#: sg13g2_tech.lef`` names its layers ``Metal1``..``TopMetal2`` exactly as the
#: ``lef_layer`` values below; ``stackup()`` finds it through the IHP
#: ``lef/*_tech.lef`` layout (no ``techlef/`` directory).
#:
#: **Deliberately out of scope** -- FEOL conductors (``Cont``, ``GatPoly``,
#: ``Activ``) and the MIM capacitor (``MIM``/``VMIM``, which sit inside the
#: TopVia1 level): none of them is a routing level, and the MIM's 40 nm
#: dielectric (``TISMIM``) is far below anything this one-slab-per-level
#: representation can resolve.
SG13G2_STACKUP: dict[str, Any] = {
    "family": "sg13g2",
    "description": (
        "IHP sg13g2 BEOL stack-up (Metal1 through TopMetal2: five thin and"
        " two thick Al levels)"
    ),
    "variant_prefixes": ("ihp-sg13g2", "sg13g2"),
    "references": [
        "IHP-Open-PDK 266cbed6 ihp-sg13g2/libs.doc/doc/SG13G2_os_process_spec.pdf"
        " -- section 2.16 `Layer Thickness Values` and Fig. 1.1.1 (elevation,"
        " thickness), section 1 (Al metals), section 2.13/2.14 (resistance),"
        " section 2.17 (permittivity corroboration), Fig. 1.1.2 and RSBLK"
        " (substrate)",
        "IHP-Open-PDK 266cbed6 ihp-sg13g2/libs.tech/parasitics/itf/"
        "sg13g2_typ.itf -- `ER` (permittivity), `RPSQ`/`RPV` (curated"
        " resistance fallback, conductivity corroboration)",
        "IHP-Open-PDK 266cbed6 ihp-sg13g2/libs.tech/klayout/tech/xsect/"
        "sg13g2_for_EM.xs -- IHP's KLayout XSection for EM simulation"
        " (elevation corroboration, z = 0 origin)",
        "IHP-Open-PDK 266cbed6 ihp-sg13g2/libs.tech/klayout/tech/sg13g2.map"
        " -- GDS layer/datatype per routing and cut layer",
        "IHP-Open-PDK 266cbed6 submodule ihp-sg13g2/libs.tech/openems ="
        " 74e612e8 (VolkerMuehlhaus/openems_ihp_sg13g2),"
        " XML_stackup/latest/IHP/SG13G2_FDTD_300um.xml -- substrate/epi"
        " layers and thicknesses (corroboration)",
        "IHP-Open-PDK 266cbed6 submodule ihp-sg13g2/libs.tech/palace ="
        " c8abeadc (VolkerMuehlhaus/gds2palace_ihp_sg13g2),"
        " XML_stackup/latest/IHP/SG13G2_FEM_200um.xml -- same (corroboration)",
    ],
    "substrate": _IHP_SUBSTRATE,
    "substrate_layers": _IHP_SUBSTRATE_LAYERS,
    # (name, kind, lef_layer, gds_layer, material, z0_um, thickness_um)
    "conductors": [
        ("Metal1", "conductor", "Metal1", "8/0", "aluminium", 1.04, 0.42),
        ("Via1", "via", "Via1", "19/0", _VIA_MATERIAL, 1.46, 0.54),
        ("Metal2", "conductor", "Metal2", "10/0", "aluminium", 2.00, 0.49),
        ("Via2", "via", "Via2", "29/0", _VIA_MATERIAL, 2.49, 0.54),
        ("Metal3", "conductor", "Metal3", "30/0", "aluminium", 3.03, 0.49),
        ("Via3", "via", "Via3", "49/0", _VIA_MATERIAL, 3.52, 0.54),
        ("Metal4", "conductor", "Metal4", "50/0", "aluminium", 4.06, 0.49),
        ("Via4", "via", "Via4", "66/0", _VIA_MATERIAL, 4.55, 0.54),
        ("Metal5", "conductor", "Metal5", "67/0", "aluminium", 5.09, 0.49),
        ("TopVia1", "via", "TopVia1", "125/0", _VIA_MATERIAL, 5.58, 0.85),
        ("TopMetal1", "conductor", "TopMetal1", "126/0", "aluminium", 6.43, 2.0),
        ("TopVia2", "via", "TopVia2", "133/0", _VIA_MATERIAL, 8.43, 2.8),
        (
            "TopMetal2",
            "conductor",
            "TopMetal2",
            "134/0",
            "aluminium",
            11.23,
            3.0,
        ),
    ],
    # (name, material, z0_um, z1_um, permittivity, note)
    #
    # A contiguous z partition from the silicon surface to the top of the
    # passivation; each `ildN` slab spans one metal level plus the via above
    # it, so every conductor is embedded in exactly one slab (same invariant
    # the sky130/gf180mcu tables satisfy, asserted in the tests).
    "dielectrics": [
        ("pmd", "silicon dioxide", 0.0, 1.04, 4.1, _PMD_NOTE),
        ("ild2", "silicon dioxide", 1.04, 2.00, 4.1, None),
        ("ild3", "silicon dioxide", 2.00, 3.03, 4.1, None),
        ("ild4", "silicon dioxide", 3.03, 4.06, 4.1, None),
        ("ild5", "silicon dioxide", 4.06, 5.09, 4.1, None),
        ("ild6", "silicon dioxide", 5.09, 6.43, 4.1, None),
        ("ild7", "silicon dioxide", 6.43, 11.23, 4.1, None),
        (
            "ild8",
            "silicon dioxide",
            11.23,
            15.73,
            4.1,
            "spans the TopMetal2 level (11.23-14.23) plus the TPASS1 1.5 um"
            " passivation oxide over it (ITF `oxTopMetal2`, ER=4.1)",
        ),
        (
            "passivation",
            "silicon nitride",
            15.73,
            16.13,
            6.6,
            "TPASS2, the 400 nm SiN passivation layer (ITF `nitTop`, ER=6.6;"
            " the specification's cross-section gives `eR = 6.6 +/- 0.1`)."
            " Unlike sky130's null passivation, IHP publishes this one's"
            " permittivity",
        ),
    ],
    # Curated published resistance, keyed by LEF layer, used only when no
    # tech LEF at the requested corner declares one (sg13g2_typ.itf typical
    # column; the process specification's sections 2.13/2.14 give the same
    # targets between their min and max).
    "curated_resistance": {
        "Metal1": {"sheet_resistance_ohm_per_sq": 0.110},
        "Metal2": {"sheet_resistance_ohm_per_sq": 0.088},
        "Metal3": {"sheet_resistance_ohm_per_sq": 0.088},
        "Metal4": {"sheet_resistance_ohm_per_sq": 0.088},
        "Metal5": {"sheet_resistance_ohm_per_sq": 0.088},
        "TopMetal1": {"sheet_resistance_ohm_per_sq": 0.018},
        "TopMetal2": {"sheet_resistance_ohm_per_sq": 0.011},
        "Via1": {"via_resistance_ohm": 9.0},
        "Via2": {"via_resistance_ohm": 9.0},
        "Via3": {"via_resistance_ohm": 9.0},
        "Via4": {"via_resistance_ohm": 9.0},
        "TopVia1": {"via_resistance_ohm": 2.2},
        "TopVia2": {"via_resistance_ohm": 1.1},
    },
}

#: IHP sg13cmos5l BEOL stack-up (issue #10062): the CMOS-only variant of the
#: same process -- "4 thin Al metal layers and one thick Al metal layers"
#: (``ihp-sg13cmos5l/libs.doc/doc/SG13CMOS5L_os_process_spec.pdf``, SG13CMOS5L
#: Process Specification Rev. 0.2, section 1.1) -- so it is the sg13g2 stack
#: with Metal5, Via4 and the TopMetal2 level removed, not a renumbered copy:
#: ``TopVia1`` joins ``Metal4`` to ``TopMetal1`` here.
#:
#: **Elevation/thickness source** -- the same specification's section 3.6
#: "Layer Thickness Values": ``TILD0`` 640, ``TMET1`` 420, ``TILD1`` 540,
#: ``TMET2`` 490, ``TILD2`` 540, ``TMET3`` 490, ``TILD3`` 540, ``TMET4`` 490,
#: ``TILDTM1`` 850 (between Metal4 and TopMetal1), ``TTM1`` 2000, ``TPASS1``
#: 1500 (oxide), ``TPASS2`` 400 (SiN), and its Fig. 1.1/1.2 draw the 400 nm
#: ``Activ`` level and the same 3750 nm / 750 um epi-on-bulk wafer as sg13g2
#: (substrate resistivity ``RSBLK 37.5 / 50 / 62.5 ohm-cm``).
#:
#: **Corroboration** --
#: ``ihp-sg13cmos5l/libs.tech/klayout/tech/xsect/sg13cmos5l_for_EM.xs`` (same
#: ``t_*`` values as sg13g2's script, "M1-M4-TM1 metal stack (CMOS-only, no
#: MIM, no TM2)");
#: ``ihp-sg13cmos5l/libs.tech/parasitics/itf/sg13cmos5l_typ.itf``, whose
#: dielectric pitches again embed the conductor below (``ox4`` 1.34 = Metal4
#: 0.49 + ``TILDTM1`` 0.85; ``oxTopMetal1`` 3.5 = TopMetal1 2.0 + ``TPASS1``
#: 1.5) and whose ``ER`` is 4.1 on every oxide and 6.6 on ``nitTop``; and the
#: Palace stackup's ``XML_stackup/latest/IHP/SG13CMOS5L_200um.xml`` @
#: c8abeadc, whose ``SiO2`` dielectric is ``Thickness="8.9"`` -- z = 0 to the
#: top of ``TPASS1`` here (5.40 + 2.0 + 1.5). Its section 3.7 capacitance
#: ``CAMET1/2`` 68 aF/um^2 over ``TILD1`` 0.54 um re-derives ``eps_r = 4.15``
#: as for sg13g2.
#:
#: **Resistance source** -- ``sg13cmos5l_typ.itf`` typical ``RPSQ``/``RPV`` are
#: identical to sg13g2's for every layer this variant keeps (the
#: specification's tables 3.1/3.4 agree: ``RSMET1`` 110, ``RSMET2..4`` 88,
#: ``RSTM1`` 18 mohm/sq; ``RVIA1..3`` 9 ohm; its ``TopMetal1 - Metal4`` via
#: resistance is printed ``tbd``, the ITF states 2.2 ohm).
#:
#: **GDS layer/datatype source** --
#: ``ihp-sg13cmos5l/libs.tech/klayout/tech/sg13cmos5l.map`` -- the same
#: numbers as sg13g2 for every kept layer ("Via4, Metal5, TopVia2, TopMetal2
#: not available in SG13CMOS5L PDK"). The tech LEF is
#: ``ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/lef/sg13cmos5l_tech.lef``.
SG13CMOS5L_STACKUP: dict[str, Any] = {
    "family": "sg13cmos5l",
    "description": (
        "IHP sg13cmos5l BEOL stack-up (Metal1 through TopMetal1: four thin"
        " and one thick Al levels)"
    ),
    "variant_prefixes": ("ihp-sg13cmos5l", "sg13cmos5l"),
    "references": [
        "IHP-Open-PDK 266cbed6 ihp-sg13cmos5l/libs.doc/doc/"
        "SG13CMOS5L_os_process_spec.pdf -- section 3.6 `Layer Thickness"
        " Values` (elevation, thickness), section 1.1 (Al metals), tables"
        " 3.1/3.4 (resistance), section 3.7 (permittivity corroboration),"
        " Fig. 1.2 and RSBLK (substrate)",
        "IHP-Open-PDK 266cbed6 ihp-sg13cmos5l/libs.tech/parasitics/itf/"
        "sg13cmos5l_typ.itf -- `ER` (permittivity), `RPSQ`/`RPV` (curated"
        " resistance fallback)",
        "IHP-Open-PDK 266cbed6 ihp-sg13cmos5l/libs.tech/klayout/tech/xsect/"
        "sg13cmos5l_for_EM.xs -- IHP's KLayout XSection for EM simulation"
        " (elevation corroboration, z = 0 origin)",
        "IHP-Open-PDK 266cbed6 ihp-sg13cmos5l/libs.tech/klayout/tech/"
        "sg13cmos5l.map -- GDS layer/datatype per routing and cut layer",
        "IHP-Open-PDK 266cbed6 submodule ihp-sg13g2/libs.tech/palace ="
        " c8abeadc (VolkerMuehlhaus/gds2palace_ihp_sg13g2),"
        " XML_stackup/latest/IHP/SG13CMOS5L_200um.xml -- substrate/epi"
        " layers and thicknesses (corroboration)",
    ],
    "substrate": _IHP_SUBSTRATE,
    "substrate_layers": _IHP_SUBSTRATE_LAYERS,
    "conductors": [
        ("Metal1", "conductor", "Metal1", "8/0", "aluminium", 1.04, 0.42),
        ("Via1", "via", "Via1", "19/0", _VIA_MATERIAL, 1.46, 0.54),
        ("Metal2", "conductor", "Metal2", "10/0", "aluminium", 2.00, 0.49),
        ("Via2", "via", "Via2", "29/0", _VIA_MATERIAL, 2.49, 0.54),
        ("Metal3", "conductor", "Metal3", "30/0", "aluminium", 3.03, 0.49),
        ("Via3", "via", "Via3", "49/0", _VIA_MATERIAL, 3.52, 0.54),
        ("Metal4", "conductor", "Metal4", "50/0", "aluminium", 4.06, 0.49),
        ("TopVia1", "via", "TopVia1", "125/0", _VIA_MATERIAL, 4.55, 0.85),
        ("TopMetal1", "conductor", "TopMetal1", "126/0", "aluminium", 5.40, 2.0),
    ],
    "dielectrics": [
        ("pmd", "silicon dioxide", 0.0, 1.04, 4.1, _PMD_NOTE),
        ("ild2", "silicon dioxide", 1.04, 2.00, 4.1, None),
        ("ild3", "silicon dioxide", 2.00, 3.03, 4.1, None),
        ("ild4", "silicon dioxide", 3.03, 4.06, 4.1, None),
        ("ild5", "silicon dioxide", 4.06, 5.40, 4.1, None),
        (
            "ild6",
            "silicon dioxide",
            5.40,
            8.90,
            4.1,
            "spans the TopMetal1 level (5.40-7.40) plus the TPASS1 1.5 um"
            " passivation oxide over it (ITF `oxTopMetal1`, ER=4.1)",
        ),
        ("passivation", "silicon nitride", 8.90, 9.30, 6.6, None),
    ],
    "curated_resistance": {
        "Metal1": {"sheet_resistance_ohm_per_sq": 0.110},
        "Metal2": {"sheet_resistance_ohm_per_sq": 0.088},
        "Metal3": {"sheet_resistance_ohm_per_sq": 0.088},
        "Metal4": {"sheet_resistance_ohm_per_sq": 0.088},
        "TopMetal1": {"sheet_resistance_ohm_per_sq": 0.018},
        "Via1": {"via_resistance_ohm": 9.0},
        "Via2": {"via_resistance_ohm": 9.0},
        "Via3": {"via_resistance_ohm": 9.0},
        "TopVia1": {"via_resistance_ohm": 2.2},
    },
}
