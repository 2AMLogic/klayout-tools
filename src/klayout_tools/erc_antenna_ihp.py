"""IHP antenna-ratio limit tables for `klt erc --pdk ihp-sg13g2` (#3784) and
`--pdk ihp-sg13cmos5l` (#11814).

Split out of :mod:`klayout_tools.erc_antenna`, which registers them, to respect
the per-file size ratchet, like :mod:`klayout_tools.erc_antenna_gf180mcu`.
"""

from __future__ import annotations

#: IHP SG13G2 antenna-ratio limit (maximum cumulative metal area / gate area
#: *without* a protection diode), from IHP-Open-PDK v0.3.0
#: `ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/sg13g2_tech_default.json`
#: key `Ant_b` (= 200; the runset is `rule_decks/antenna.drc`, which checks
#: it cumulatively at Metal1..Metal5, TopMetal1 and TopMetal2). Fetched
#: 2026-10-17 from the local v0.3.0 snapshot.
#:
#: Only Ant.b is representable as a `levels[]` verdict. Ant.a (GatPoly over
#: field oxide), Ant.c (Cont/gate) and Ant.d (cumulative via/gate) are not:
#: the gate role is never graded and cont/via are `vias[]` roles, not
#: `stackup` roles (same reason sky130's licon1/mcon/via1 never get a
#: verdict). Ant.e/Ant.f (the with-diode limits, 20000 and 500) are not used
#: because `klt erc` does not model protection diodes, so the conservative
#: "w/o diode" limit applies, as for sky130.
SG13G2_ANTENNA_RATIO_MAX_EGAR: dict[str, tuple[float, str]] = {
    "Metal1": (200.0, "Ant_b"),
    "Metal2": (200.0, "Ant_b"),
    "Metal3": (200.0, "Ant_b"),
    "Metal4": (200.0, "Ant_b"),
    "Metal5": (200.0, "Ant_b"),
    "TopMetal1": (200.0, "Ant_b"),
    "TopMetal2": (200.0, "Ant_b"),
}

SG13G2_ANTENNA_SOURCE_URL = (
    "https://github.com/IHP-GmbH/IHP-Open-PDK/blob/v0.3.0/ihp-sg13g2/"
    "libs.tech/klayout/tech/drc/rule_decks/sg13g2_tech_default.json"
)
SG13G2_ANTENNA_SOURCE_NOTE = "IHP-Open-PDK v0.3.0, w/o-diode limit"

#: IHP SG13CMOS5L antenna-ratio limit (#11814), same quantity as the SG13G2
#: table above but read from CMOS5L's own runset: key `Ant_b` (= 200) of
#: `ihp-sg13cmos5l/libs.tech/klayout/tech/drc/rule_decks/sg13cmos5l_tech_default.json`,
#: checked by `rule_decks/antenna.drc` cumulatively at Metal1..Metal4 and
#: TopMetal1. Metal5 and TopMetal2 are forbidden layers in this process, so
#: they are deliberately absent. No IHP-Open-PDK release carries CMOS5L, so
#: the citation is pinned to a commit.
SG13CMOS5L_ANTENNA_RATIO_MAX_EGAR: dict[str, tuple[float, str]] = {
    "Metal1": (200.0, "Ant_b"),
    "Metal2": (200.0, "Ant_b"),
    "Metal3": (200.0, "Ant_b"),
    "Metal4": (200.0, "Ant_b"),
    "TopMetal1": (200.0, "Ant_b"),
}

SG13CMOS5L_ANTENNA_SOURCE_URL = (
    "https://github.com/IHP-GmbH/IHP-Open-PDK/blob/"
    "f7bca32694fe3d58be0cc7d9df4b9f5db7161a14/ihp-sg13cmos5l/"
    "libs.tech/klayout/tech/drc/rule_decks/sg13cmos5l_tech_default.json"
)
SG13CMOS5L_ANTENNA_SOURCE_NOTE = "IHP-Open-PDK f7bca32, w/o-diode limit"
