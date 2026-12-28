"""Native gf180mcu runset ids the curated deck does not transcribe: FEOL,
device, marker and fill decks (issue #10165).

Data only, split from :mod:`.gf180mcu` for the per-file size ratchet, and
the FEOL counterpart of :mod:`.gf180mcu_unmodeled_beol`: same rules, each id
spelled as its ``rule_decks/<file>.rb`` emits it and grouped under that
file. Only ids neither cited in a rule's ``provenance`` nor credited through
an alias (``tests/helpers/gf180mcu_native_aliases.py``) appear. Remove an id
when its rule is added.
"""

from __future__ import annotations

#: Native rule ids the deck does not transcribe, keyed by the runset file
#: that defines them (``libs.tech/klayout/tech/drc/rule_decks/``).

UNMODELED_FEOL_RULES: dict[str, tuple[str, ...]] = {
    # `comp.rb` remainder: channel width, field area, well/DNWELL space,
    # LVPWELL enclosure and butted COMP, in their 3.3V (`_LV`) spellings.
    # `DF.4d_LV` stays listed: the deck checks all of COMP, not NCOMP.
    "comp.rb": (
        "DF.10",
        "DF.11",
        "DF.16_LV",
        "DF.17_LV",
        "DF.18",
        "DF.19_LV",
        "DF.2a_LV",
        "DF.2b",
        "DF.3b",
        "DF.3c_LV",
        "DF.4a_LV",
        "DF.4b_LV",
        "DF.4c_LV",
        "DF.4d_LV",
        "DF.4e_LV",
        "DF.5_LV",
        "DF.6_LV",
        "DF.7_LV",
        "DF.8_LV",
        "DF.9",
    ),
    # `nwell.rb` remainder: width, different-potential space, DNWELL and
    # LVPWELL space and enclosure; `NW.2a_LV` is aliased to
    # `nwell.space.1`.
    "nwell.rb": (
        "NW.1a_LV",
        "NW.1b_LV",
        "NW.2b_LV",
        "NW.3",
        "NW.4",
        "NW.5_LV",
        "NW.6",
    ),
    # `dnwell.rb`: DNWELL width, space and PCOMP guard ring (`DN.1`-`DN.3`).
    "dnwell.rb": (
        "DN.1",
        "DN.2a",
        "DN.2b",
        "DN.3",
    ),
    # `lvpwell.rb`: LVPWELL width, space and DNWELL rules (`LPW.*`).
    "lvpwell.rb": (
        "LPW.11",
        "LPW.12",
        "LPW.1_LV",
        "LPW.2a_LV",
        "LPW.2b_LV",
        "LPW.3",
        "LPW.5",
    ),
    # `poly2.rb` remainder: gate width, end caps, field-poly space, bent
    # gates and the V5_Xtor rules; `PL.1_LV` is aliased to
    # `poly2.width.1`.
    "poly2.rb": (
        "PL.11",
        "PL.12",
        "PL.1a_LV",
        "PL.2_LV",
        "PL.4_LV",
        "PL.5a_LV",
        "PL.5b_LV",
        "PL.6",
        "PL.7_LV",
        "PL.9",
    ),
    # `nplus.rb` remainder: unsalicided overlap, butted-COMP context,
    # DNWELL/Nwell extension and area rules.
    "nplus.rb": (
        "NP.10",
        "NP.11",
        "NP.12",
        "NP.3bi",
        "NP.3bii",
        "NP.3ci",
        "NP.3d",
        "NP.3e",
        "NP.4a",
        "NP.4b",
        "NP.5ci",
        "NP.5cii",
        "NP.5di",
        "NP.5dii",
        "NP.6",
        "NP.7",
        "NP.8a",
        "NP.8b",
        "NP.9",
    ),
    # `pplus.rb` remainder: the Pplus counterparts of `nplus.rb`'s.
    "pplus.rb": (
        "PP.10",
        "PP.11",
        "PP.12",
        "PP.3bi",
        "PP.3bii",
        "PP.3ci",
        "PP.3cii",
        "PP.3d",
        "PP.3e",
        "PP.4a",
        "PP.4b",
        "PP.5ci",
        "PP.5cii",
        "PP.5dii",
        "PP.6",
        "PP.7",
        "PP.8a",
        "PP.8b",
        "PP.9",
    ),
    # `sab.rb` remainder: salicide-block overlap, extension and space rules
    # (`SB.3`-`SB.16`).
    "sab.rb": (
        "SB.11",
        "SB.12",
        "SB.14a",
        "SB.14b",
        "SB.15a",
        "SB.15b",
        "SB.16",
        "SB.3",
        "SB.5a",
        "SB.5b",
        "SB.6",
        "SB.7",
        "SB.8",
        "SB.9",
    ),
    # `nat.rb`: the native-Vt NMOS rules (`NAT.*`).
    "nat.rb": (
        "NAT.1",
        "NAT.10",
        "NAT.11",
        "NAT.12",
        "NAT.2",
        "NAT.3",
        "NAT.4",
        "NAT.5",
        "NAT.6",
        "NAT.7",
        "NAT.8",
        "NAT.9",
    ),
    # `hres.rb`: the high-sheet Pplus unsalicided Poly2 resistor rules.
    # The deck recognises the device (`gf180mcu_unsalicided_resistors.py`)
    # but transcribes none of its `HRES.*` DRC rules.
    "hres.rb": (
        "HRES.1",
        "HRES.10",
        "HRES.12a",
        "HRES.12b",
        "HRES.2",
        "HRES.3",
        "HRES.4",
        "HRES.5",
        "HRES.6",
        "HRES.7",
        "HRES.8",
        "HRES.9",
    ),
    # `lres.rb`: the Nplus unsalicided Poly2 resistor rules (`LRES.*`).
    "lres.rb": (
        "LRES.1",
        "LRES.2",
        "LRES.3",
        "LRES.4",
        "LRES.5",
        "LRES.6",
        "LRES.7",
        "LRES.9a",
        "LRES.9b",
    ),
    # `pres.rb`: the Pplus unsalicided Poly2 resistor rules (`PRES.*`).
    "pres.rb": (
        "PRES.1",
        "PRES.2",
        "PRES.3",
        "PRES.4",
        "PRES.5",
        "PRES.6",
        "PRES.7",
        "PRES.9a",
        "PRES.9b",
    ),
    # `mim_a.rb`: MiM capacitor Option A (`MIM.*`). The deck transcribes
    # Option B only (`MIMTM.1`-`MIMTM.3`, `MIMTM.10`).
    "mim_a.rb": (
        "MIM.1",
        "MIM.10",
        "MIM.11",
        "MIM.2",
        "MIM.3",
        "MIM.4",
        "MIM.5",
        "MIM.6",
        "MIM.7",
        "MIM.8a",
        "MIM.8b",
        "MIM.9",
    ),
    # `mim_b.rb`: the Option B remainder (`MIMTM.4`-`MIMTM.9`, `MIMTM.11`;
    # `MIMTM.10` is `mim.no_overlap.via3.1`, issue #11665).
    "mim_b.rb": (
        "MIMTM.11",
        "MIMTM.4",
        "MIMTM.5",
        "MIMTM.6",
        "MIMTM.7",
        "MIMTM.8a",
        "MIMTM.8b",
        "MIMTM.9",
    ),
    # `drc_bjt.rb`: DRC_BJT enclosure of DNWELL and PCOMP (`BJT.1`/`BJT.2`).
    "drc_bjt.rb": (
        "BJT.1",
        "BJT.2",
    ),
    # `lvs_bjt.rb`: LVS_BJT enclosure of the emitter COMP.
    "lvs_bjt.rb": ("LVS_BJT.1",),
    # `mcell.rb`: Mcell width, space and area (`MC.*`).
    "mcell.rb": (
        "MC.1",
        "MC.2",
        "MC.3",
        "MC.4",
    ),
    # `otp_mk.rb`: the scaled rules inside OTP_MK (`O.*`).
    "otp_mk.rb": (
        "O.CO.7",
        "O.DF.3a",
        "O.DF.6",
        "O.DF.9",
        "O.PL.2",
        "O.PL.3a",
        "O.PL.4",
        "O.PL.ORT",
        "O.SB.11",
        "O.SB.13_LV",
        "O.SB.13_MV",
        "O.SB.2",
        "O.SB.3",
        "O.SB.4",
        "O.SB.5b_LV",
        "O.SB.9",
    ),
    # `ymtp_mk.rb`: the scaled rules inside YMTP_MK (`Y.*`).
    "ymtp_mk.rb": (
        "Y.DF.16_LV",
        "Y.DF.16_MV",
        "Y.DF.6_MV",
        "Y.NW.2b_LV",
        "Y.NW.2b_MV",
        "Y.PL.1_LV",
        "Y.PL.1_MV",
        "Y.PL.2_LV",
        "Y.PL.2_MV",
        "Y.PL.4_MV",
        "Y.PL.5a_LV",
        "Y.PL.5a_MV",
        "Y.PL.5b_LV",
        "Y.PL.5b_MV",
    ),
    # `sram_3p3.rb`: the 3.3V SRAM rules inside SramCore (`S.*_LV`).
    "sram_3p3.rb": (
        "S.CO.3_LV",
        "S.CO.4_LV",
        "S.CO.6_ii_LV",
        "S.DF.16_LV",
        "S.DF.4c_LV",
        "S.M1.1_LV",
    ),
    # `sram_5p0.rb`: the 5V SRAM rules inside SramCore (`S.*_MV`).
    "sram_5p0.rb": (
        "S.CO.4_MV",
        "S.DF.16_MV",
        "S.DF.4c_MV",
        "S.DF.6_MV",
        "S.DF.7_MV",
        "S.DF.8_MV",
        "S.PL.5a_MV",
        "S.PL.5b_MV",
    ),
    # `dummy_comp.rb`: dummy COMP fill (`DCF.*`).
    "dummy_comp.rb": (
        "DCF.11a",
        "DCF.12",
        "DCF.2b",
        "DCF.4",
        "DCF.5",
        "DCF.6a",
        "DCF.6b",
        "DCF.6c",
        "DCF.6d",
        "DCF.8a",
    ),
    # `dummy_poly2.rb`: dummy Poly2 fill (`DPF.*`).
    "dummy_poly2.rb": (
        "DPF.1",
        "DPF.11",
        "DPF.14",
        "DPF.16",
        "DPF.19",
        "DPF.2b",
        "DPF.4",
        "DPF.5",
        "DPF.6a",
        "DPF.6b",
        "DPF.6c",
        "DPF.6d",
        "DPF.8",
        "DPF.9",
    ),
    # `dummy_exclude.rb`: NDMY/PMNDMY dummy-exclude layers (`DE.*`).
    "dummy_exclude.rb": (
        "DE.2",
        "DE.3",
        "DE.4",
    ),
}
