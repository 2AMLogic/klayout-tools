"""CMOS5L MOS capacitors from the fetch script's IHP-Open-PDK pin.

Upstream at this commit, the CMOS5L cap_derivations.lvs and
custom_moscap_extractor.lvs are git symlinks into the sg13g2 rule_decks
directory, so the citations name the sg13g2 path, where the rule text is.
A provisioned PDK can dereference the links and show regular files, so
``ls -l`` on an install does not settle this. List the pinned tarball with
``tar -tzvf`` instead.
"""

from .extraction import LabelledMosCapacitor
from .rules import RuleProvenance

# cap_derivations.lvs: nmoscap_cap_exc / pmoscap_cap_exc, plus the common
# thick-oxide, blocked-well and transistor exclusions. NWell holes are derived.
_EXCLUDES = (
    (33, 0),  # emwind_drw
    (156, 0),  # emwihv_drw
    (28, 0),  # salblock_drw
    (128, 0),  # polyres_drw
    (111, 0),  # extblock_drw
    (24, 0),  # res_drw
    (1, 20),  # activ_mask
    (99, 31),  # recog_diode
    (99, 30),  # recog_esd
    (27, 0),  # ind_drw
    (27, 2),  # ind_pin
    (40, 0),  # substrate_drw
    (44, 0),  # thickgateox_drw
    (46, 21),  # pwell_block
    (26, 0),  # trans_drw
)

MOS_CAPACITORS = tuple(
    LabelledMosCapacitor(
        name=f"sg13_moscap_{polarity}",
        label=f"moscap_{polarity}",
        text_layer=(63, 0),
        pplus=(14, 0),
        nplus_block=(7, 21),
        in_well=polarity == "p",
        excludes=_EXCLUDES,
        tie_reach_um=1.5,  # *_dev_mk = *_core.sized(1.5.um)
        provenance=RuleProvenance(
            source_repo="IHP-GmbH/IHP-Open-PDK",
            commit="f7bca32694fe3d58be0cc7d9df4b9f5db7161a14",
            source_path="ihp-sg13g2/libs.tech/klayout/tech/lvs/rule_decks/cap_derivations.lvs",
            rule_id=f"{polarity}moscap_core",
        ),
    )
    for polarity in ("n", "p")
)
