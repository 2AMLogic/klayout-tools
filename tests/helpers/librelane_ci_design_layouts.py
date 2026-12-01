"""The layouts ``librelane-ci-designs`` ships, and the ``klt`` inputs to check them
(issue #8210, slice 4 of #8206).

The corpus is almost entirely RTL plus a flow config; seven GDS paths identify
**five distinct files**. Two pairs of paths share bytes. Every one is a
non-trivial sky130A layout of ``sky130_fd_sc_hd`` /
``sky130_ef_sc_hd`` cells -- nothing is empty or a placeholder -- so none is
dropped. The table below records the inspection of each distinct file
(``LAYOUTS``), the file identity test pins every path to its SHA-256, and
``docs/design/librelane-corpora.md`` carries the same facts in prose.

Two recipes turn a layout into the input a ``klt`` check needs:

* ``erc_spec`` -- the repo's sky130 stack spec with the layout's supply nets
  declared and, where the stock ``/5`` text layers carry no rail label, the
  text layers the layout actually uses;
* ``spm_lvs_request`` -- the ``klt lvs`` request that compares ``spm.magic.gds``
  with its shipped gate-level Verilog (``spm.nl.v``), abstracting every
  standard cell with the PDK's own LEF and reading pin order from the PDK's own
  CDL, so the compare needs a real sky130A install (``sky130a_libs_ref``).

``native_drc_args`` builds the pinned KLayout DRC command. The curated DRC
and extraction checks take the layout path as it ships.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: The corpus name in ``scripts/librelane-corpora-pins.env``.
CORPUS = "ci-designs"

#: The repo's sky130 conductor stack for ``klt erc`` (gate = poly).
SKY130_STACK_SPEC = REPO_ROOT / "scripts/research/erc_profile_specs/sky130_stack.json"

#: The sky130A DRC runset LibreLane's ``klayout.drc`` step runs, as shipped by
#: open_pdks ``f6eeac7dad08`` (``libs.tech/klayout/drc/sky130A_mr.drc``), and
#: the ``-rd`` switches that make it declare 256 rule categories. ``seal`` and
#: ``thr`` are read by the deck but unset here; ``klt drc`` reports that as a
#: warning, not an error.
MR_DECK = "sky130A_mr.drc"
MR_DECK_SHA256 = "caf4a6b08cb12f78d6bb2d120737424c786b3bae8d6489234b9b269e91107bfc"
MR_DECK_VARS = ("feol=true", "beol=true", "floating_met=false", "offgrid=true")
MR_DECK_CATEGORIES = 256
#: The standalone ``klayout`` binary (``klayout -v``) the native verdict was
#: recorded with. Deck bytes and category count are not the whole input: on
#: 0.30.10 the same deck reports 37 findings on ``spm`` (see the doc).
MR_DECK_KLAYOUT_BINARY = "0.30.12"


@dataclass(frozen=True)
class Layout:
    """One distinct shipped GDS.

    ``paths`` are corpus-relative and name every path the file ships at; tests
    run on the first. ``sha256``/``size`` describe the file bytes as shipped
    (the gzip stream for ``aes``). ``cells``, ``layer_pairs``,
    ``top_instances`` and ``masters`` are the inspection: cells defined in the
    stream, occupied layer/datatype pairs, placements directly under the top
    cell, and distinct cell types among them. ``supplies`` are the nets to
    declare ``kind: supply`` for ``klt erc``; ``text_layers`` overrides a
    stackup role's ``label_layer`` when the layout labels that role elsewhere.
    """

    name: str
    paths: tuple[str, ...]
    sha256: str
    size: int
    top: str
    cells: int
    layer_pairs: int
    top_instances: int
    masters: int
    supplies: tuple[str, ...]
    text_layers: dict[str, str] = field(default_factory=dict)


#: ``spm`` alone is under the ~1 MB default-tier line; every other layout is
#: 8-16 MB and its checks are ``slow``-marked (``docs/design/librelane-
#: corpora.md``, "Tiers").
SPM = Layout(
    name="spm",
    paths=(
        "manual_macro_placement_test/macros/spm/gds/spm.magic.gds",
        "manual_macro_placement_test/macros/spm/mag_gds/spm.magic.gds",
    ),
    sha256="366ffdf579fa6a7a893fad1f93cc2d1b7ed91cf3a23e425d7b5a76b1114eb43a",
    size=760848,
    top="spm",
    cells=24,
    layer_pairs=40,
    top_instances=1084,
    masters=23,
    supplies=("VGND", "VPWR"),
)

#: Four ``user_proj_example`` paths hold three distinct files of one
#: layout (geometrically identical; they differ in header metadata and top cell
#: name). Only ``user_proj_example.gds`` is shared. Labels are ``69/16``
#: (signal) and ``71/16`` (``vccd1``/``vssd1``), so the stock ``/5`` text layers
#: find no rail.
UPW = "caravel_upw/macros/"
IO_PLACER = "io_placer/macros/"


def _user_proj_example(
    name: str, paths: tuple[str, ...], sha256: str, size: int, top: str
) -> Layout:
    return Layout(
        name=name,
        paths=paths,
        sha256=sha256,
        size=size,
        top=top,
        cells=58,
        layer_pairs=35,
        top_instances=53229,
        masters=57,
        supplies=("vccd1", "vssd1"),
        text_layers={"met2": "69/16", "met4": "71/16"},
    )


USER_PROJ_EXAMPLE = _user_proj_example(
    "user_proj_example",
    (UPW + "user_proj_example.gds", IO_PLACER + "user_proj_example.gds"),
    "0965cfe3c5e6bcfdc991b3dc6d3c6e3ffc6196a025de053de0d24f6257424008",
    8095958,
    "user_proj_example",
)
USER_PROJ_EXAMPLE2_UPW = _user_proj_example(
    "user_proj_example2-upw",
    (UPW + "user_proj_example2.gds",),
    "0195417993c210ad251ba605e1bd61a91f05458370870ee7daacb42bb0d506a6",
    7940144,
    "user_proj_example2",
)
USER_PROJ_EXAMPLE2_IO = _user_proj_example(
    "user_proj_example2-io",
    (IO_PLACER + "user_proj_example2.gds",),
    "293c23b16edde4e1253dde873817860b01dc89424df91ddb5943974c4b91e585",
    7940130,
    "user_proj_example2",
)

#: The one gzipped input (``klt`` reads a ``.gds.gz`` path directly).
AES = Layout(
    name="aes",
    paths=("aes_user_project_wrapper/gds/aes_example.gds.gz",),
    sha256="2f972500044bfb0b46bb97719face413acd2dbe2b5616964b5594f79afe7d9c8",
    size=16177234,
    top="aes_example",
    cells=203,
    layer_pairs=36,
    top_instances=104610,
    masters=202,
    supplies=("VGND", "VPWR"),
)

#: Every distinct shipped layout, smallest first. ``slow`` is False only for
#: the layout under ~1 MB.
LAYOUTS: tuple[Layout, ...] = (
    SPM,
    USER_PROJ_EXAMPLE,
    USER_PROJ_EXAMPLE2_UPW,
    USER_PROJ_EXAMPLE2_IO,
    AES,
)

#: ``spm``'s companions: its LEF (the 36 signal pin names) and its shipped
#: gate-level Verilog (the matching netlist for ``klt lvs``).
SPM_MACRO = "manual_macro_placement_test/macros/spm"
SPM_LEF = SPM_MACRO + "/lef/spm.lef"
SPM_NL = SPM_MACRO + "/nl/spm.nl.v"
SUPPLY_PINS = ("VGND", "VPWR", "VPB", "VNB")


def native_drc_args(gds: Path, libs_ref: Path, timeout_s: int) -> list[str]:
    """Build the pinned native sky130A DRC command used by both corpus checks."""
    deck = libs_ref.parent / "libs.tech/klayout/drc" / MR_DECK
    args = [
        "drc",
        str(gds),
        "--engine",
        "klayout",
        "--pdk",
        "sky130A",
        "--deck-file",
        str(deck),
    ]
    for var in MR_DECK_VARS:
        args += ["--deck-var", var]
    args += [
        "--expect-rule-categories",
        str(MR_DECK_CATEGORIES),
        "--expect-deck-hash",
        f"sha256:{MR_DECK_SHA256}",
        "--timeout-s",
        str(timeout_s),
        "--format",
        "json",
    ]
    return args


def corpus_path(root: Path, relative: str) -> Path:
    """``relative`` under the fetched corpus root ``root``."""
    return Path(root) / relative


def erc_spec(layout: Layout, dest: Path) -> Path:
    """Write the ``klt erc`` spec for ``layout`` to ``dest``: the sky130 stack,
    ``layout.supplies`` declared as supply nets, ``layout.text_layers`` applied."""
    spec = json.loads(SKY130_STACK_SPEC.read_text(encoding="utf-8"))
    for role, layer in layout.text_layers.items():
        entry = next(e for e in spec["stackup"] if e["name"] == role)
        entry["label_layer"] = layer
    spec["nets"] = [{"name": net, "kind": "supply"} for net in layout.supplies]
    dest.write_text(json.dumps(spec, indent=1), encoding="utf-8")
    return dest


def sky130a_libs_ref() -> Path | None:
    """``libs.ref`` of a resolved sky130A install, or ``None`` when ``klt pdk``
    resolves none (the ``klt lvs`` compare then has no pin-order or LEF source)."""
    from klayout_tools.pdk import PdkNotFoundError, find_pdk

    try:
        info = find_pdk(variant="sky130A")
    except PdkNotFoundError:
        return None
    libs_ref = info["assets"]["libs_ref"]
    return Path(libs_ref) if libs_ref else None


def lef_signal_pins(lef_text: str) -> list[str]:
    """The ``PIN`` names a LEF declares, in file order, without the supply rails."""
    pins = re.findall(r"^\s*PIN\s+(\S+)", lef_text, re.MULTILINE)
    return [pin for pin in pins if pin not in SUPPLY_PINS]


def spm_lvs_request(
    *,
    layout_file: str,
    reference: str,
    declared_pins: list[str],
    libs_ref: Path,
) -> dict:
    """The ``klt lvs`` request comparing the ``spm`` layout with its gate-level
    Verilog. Every ``sky130_fd_sc_hd__*`` / ``sky130_ef_sc_hd__*`` cell is a
    pin-only black box on the layout side, its pins read from the PDK's own
    LEF; the Verilog's pin order comes from the PDK's own CDL plus the one EF
    decap the CDL does not carry. The 36 signal pins are anchored by name and
    counted strictly; the two rails are graded against ``expected_nets``."""
    fd_sc = str(libs_ref / "sky130_fd_sc_hd")
    return {
        "layout": {
            "file": layout_file,
            "deck": "sky130",
            "top": "spm",
            "top_cell_pins": True,
            "declared_pins": declared_pins,
            "abstract_cells": ["sky130_fd_sc_hd__*", "sky130_ef_sc_hd__*"],
            "abstract_cell_lef": [
                f"{fd_sc}/lef/sky130_fd_sc_hd.lef",
                f"{fd_sc}/lef/sky130_ef_sc_hd.lef",
            ],
        },
        "reference": {
            "netlist": reference,
            "top": "spm",
            "form": "gate-level-verilog",
            "pdk": "sky130A",
            "library": "sky130_fd_sc_hd",
            "pin_order_files": [
                f"{fd_sc}/cdl/sky130_fd_sc_hd.cdl",
                f"{fd_sc}/spice/sky130_ef_sc_hd__decap_12.spice",
            ],
        },
        "options": {
            "strict_top_level_pin_count": True,
            "anchor_top_level_pins": True,
            "power_connectivity": {"expected_nets": {"VGND": "VGND", "VPWR": "VPWR"}},
        },
    }
