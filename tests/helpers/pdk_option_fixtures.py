"""Fabricated gf180mcuD-shaped LVS runsets for the option-exclusion tests.

Issue #10314: `klt sim` warns when a netlist instantiates a model the resolved
PDK variant's own LVS option selection does not build. The evidence is read
from the variant itself -- the LVS runner's ``-rd`` switch bindings per
variant and the option-controlled ``extract_devices`` declarations in the
runset's rule decks -- so these builders fabricate that exact shape, trimmed
to the two ``case``-switched families of the installed gf180mcuD runset (the
high-sheet-rho poly resistor and the MiM density); its ``unless``-gated metal
resistors (#10341) are ``GATED_METAL_RESISTORS``, appended by the tests of them.
"""

from __future__ import annotations

from pathlib import Path

VARIANT = "gf180mcuD"

#: The runner, trimmed to the ``-rd`` switch table. ``{poly_res}`` /
#: ``{mim_cap}`` are variant D's bindings, so a test can move the selection.
RUNNER = '''\
"""Run GlobalFoundries 180nm MCU LVS.

Usage:
    run_lvs.py (--layout=<layout>) (--netlist=<netlist>) (--variant=<variant>)

Options:
    --variant=<variant>  Select combined options of metal_top, mim_option,
                         and metal_level. Allowed values (A, B, C, D).
                         variant=D: metal_top=11K  mim_option=B  metal_level=5LM
                         poly_res=1K, and mim_cap=2
"""
from docopt import docopt
import os
import logging
from subprocess import check_call


def build_switches(arguments, layout_path, netlist_path):
    switches = dict()

    thrCount = 2 if arguments["--thr"] is None else int(arguments["--thr"])
    switches["thr"] = str(int(thrCount))

    if arguments["--variant"] == "A":
        switches["metal_top"] = "30K"
        switches["mim_option"] = "A"
        switches["metal_level"] = "3LM"
        switches["poly_res"] = "1k"
        switches["mim_cap"] = "2"
    elif arguments["--variant"] == "B":
        switches["metal_top"] = "11K"
        switches["mim_option"] = "B"
        switches["metal_level"] = "4LM"
        switches["poly_res"] = "1k"
        switches["mim_cap"] = "2"
    elif arguments["--variant"] == "D":
        switches["metal_top"] = "11K"
        switches["mim_option"] = "B"
        switches["metal_level"] = "{metal_level}"
        switches["poly_res"] = "{poly_res}"
        switches["mim_cap"] = "{mim_cap}"
    else:
        logging.error("variant switch allowed values are (A , B, C, D) only")
        exit(1)
    return switches


def build_switches_string(sws: dict):
    return " ".join(f"-rd {k}={v}" for k, v in sws.items())


def run_check(lvs_file, sws):
    check_call(f"klayout -b -r {lvs_file} {build_switches_string(sws)}", shell=True)


def main(arguments):
    switches = build_switches(arguments, arguments["--layout"], arguments["--netlist"])
    run_check(os.path.join(os.path.dirname(__file__), "gf180mcu.lvs"), switches)
'''

#: ``RUNNER``'s launch, anchored on ``__file__`` as the installed runner's is.
LAUNCH_CALL = (
    'run_check(os.path.join(os.path.dirname(__file__), "gf180mcu.lvs"), switches)'
)

#: The deck driver: the option constants with their ``-rd`` defaults, and the
#: KLayout ``# %include`` lines that splice the rule decks in. ``{poly}`` /
#: ``{mim}`` are the deck's own defaults.
DECK = """\
require 'English'
require 'logger'

# METAL_LEVEL
METAL_LEVEL = $metal_level || '6LM'

# POLY_RES
POLY_RES = $poly_res || '{poly}'

logger.info("POLY_RES Selected is #{POLY_RES}")

# MIM
MIM_OPTION = $mim_option || 'B'

# MIM
MIM_CAP = $mim_cap || '{mim}'

# %include rule_decks/mimcap_derivations.lvs
# %include rule_decks/res_extraction.lvs
# %include rule_decks/mimcap_extraction.lvs
"""

#: One ``when`` branch of the poly-resistor case per value, in the installed
#: runset's shape (a nested ``if`` whose ``else`` re-extracts the plain
#: class, so the branch boundary rule must ignore deeper ``else``/``end``).
_RES_BRANCH = """\
when '{value}'

  # PPOLYF_U_{label} SUB
  logger.info('Extracting PPOLYF_U_{label} SUB device')
  extract_devices(resistor_with_bulk('{plain}', {sheet}, BResistor),
                  {{ 'R' => ppolyf_u_h_sub, 'C' => poly2_con, 'W' => sub }})

  # PPOLYF_U_{label}_DW
  if CONSIDER_DN_DW_FEATURES
    logger.info('Extracting PPOLYF_U_{label}_DW device')
    extract_devices(resistor_with_bulk('{plain}_dw', {sheet}, BResistor),
                    {{ 'R' => ppolyf_u_dw_h, 'C' => poly2_con, 'W' => dnwell }})
  else
    logger.info('Extracting PPOLYF_U_{label}_DW device as PPOLYF_U_{label}')
    extract_devices(resistor_with_bulk('{plain}', {sheet}, BResistor),
                    {{ 'R' => ppolyf_u_dw_h, 'C' => poly2_con, 'W' => dnwell }})
  end

  # PPOLYF_U_{label}_6P0 SUB
  logger.info('Extracting PPOLYF_U_{label}_6P0 SUB device')
  extract_devices(resistor_with_bulk('{hv}', {sheet}, BResistor),
                  {{ 'R' => ppolyf_u_6p0_h_sub, 'C' => poly2_con, 'W' => sub }})
"""


def _res_branch(value, label, plain, hv, sheet):
    """One ``when`` value of the poly-resistor case (see ``_RES_BRANCH``)."""
    return _RES_BRANCH.format(value=value, label=label, plain=plain, hv=hv, sheet=sheet)


RES_EXTRACTION = (
    "case POLY_RES\n"
    + _res_branch("1k", "1K", "ppolyf_u_1k", "ppolyf_u_1k_6p0", 1000)
    + "\n"
    + _res_branch("2k", "2K", "ppolyf_u_2k", "ppolyf_u_2k_6p0", 2000)
    + "\n"
    + _res_branch("3k", "3K", "ppolyf_u_3k", "ppolyf_u_3k_6p0", 3000)
    + "end\n\n"
    "# ===============\n"
    "# ---- METAL ----\n"
    "# ===============\n\n"
    "# RM1\n"
    "logger.info('Extracting RM1 device')\n"
    "extract_devices(resistor('rm1', 0.09, NResistor),\n"
    "                { 'R' => rm1_res, 'C' => metal1_con })\n"
)

#: One intermediate-metal resistor of the installed ``res_extraction.lvs``
#: (#10341): gated on the metal stack by an ``unless`` comparing ``METAL_LEVEL``
#: to the stacks that stop below it, rather than switched by a ``case``.
#: ``{excluded}`` is the condition after ``unless``.
_GATED_RESISTOR = """\

unless METAL_LEVEL == {excluded}
  # RM{level}
  logger.info('Extracting RM{level} device')
  extract_devices(resistor('rm{level}', 0.09, NResistor),
                  {{ 'R' => rm{level}_res, 'C' => metal{level}_con }})
end
"""

#: ``rm2``..``rm5`` as the installed deck gates them, to follow ``RES_EXTRACTION``'s
#: unconditional ``rm1``: a third option family, left out of the default
#: install so the ``case``-only tests keep their two.
GATED_METAL_RESISTORS = (
    _GATED_RESISTOR.format(level=2, excluded="'2LM'")
    + "\n"
    + _GATED_RESISTOR.format(level=3, excluded="'3LM' || METAL_LEVEL == '2LM'")
    + "\n"
    + _GATED_RESISTOR.format(
        level=4, excluded="'4LM' || METAL_LEVEL == '3LM' || METAL_LEVEL == '2LM'"
    )
    + "\n"
    + _GATED_RESISTOR.format(
        level=5,
        excluded="'5LM' || METAL_LEVEL == '4LM' || METAL_LEVEL == '3LM'"
        " || METAL_LEVEL == '2LM'",
    )
)

#: One ``when`` value of the MiM-density case: the capacitor it extracts.
_MIM_BRANCH = """\
when '{value}'
  logger.info('Extracting {model} device')
  extract_devices(capacitor('{model}', {density}, MIMCap),
                  {{ 'P1' => mim_virtual, 'P2' => fuse_cap }})
"""

MIMCAP_EXTRACTION = (
    "logger.info('Starting MIMCAP EXTRACTION')\n\n"
    "case MIM_CAP\n"
    + _MIM_BRANCH.format(value="1", model="cap_mim_1f0fF", density="1.0e-15")
    + "\n"
    + _MIM_BRANCH.format(value="1.5", model="cap_mim_1f5fF", density="1.5e-15")
    + "\n"
    + _MIM_BRANCH.format(value="2", model="cap_mim_2f0fF", density="2.0e-15")
    + "end\n"
)

#: A layer-connectivity case that names no device: not an option family.
MIMCAP_DERIVATIONS = """\
logger.info('Starting MIMCAP DERIVATIONS')

case MIM_OPTION
when 'A'
  mimcap = mim_option_a
when 'B'
  mimcap = mim_option_b
end
"""


def runner_with(metal_level: str = "5LM", **bindings: str) -> str:
    """``RUNNER`` with variant D's bindings for the named options moved
    (``runner_with(poly_res="2k")``); unbound options keep ``1k``/``2``, and
    variant D keeps ``metal_level=5LM`` unless ``metal_level`` says otherwise."""
    text = RUNNER
    for key, value in {"poly_res": "1k", "mim_cap": "2", **bindings}.items():
        text = text.replace("{" + key + "}", value)
    return text.replace("{metal_level}", metal_level)


def wired(text: str, call: str = "build_switches(arguments)") -> str:
    """``text`` followed by code passing ``call``'s mapping to KLayout."""
    return text + (
        "def launch(arguments):\n"
        f"    switches = {call}\n"
        """    flags = " ".join(f"-rd {k}={v}" for k, v in switches.items())\n"""
        """    check_call(f"klayout -b {flags}", shell=True)\n"""
    )


def deck_with(*, poly: str = "1k", mim: str = "2") -> str:
    """``DECK`` with the two option defaults it declares moved."""
    return DECK.replace("{poly}", poly).replace("{mim}", mim)


#: "the installed gf180mcuD selection" for ``make_option_pdk``'s defaults.
_DEFAULT = object()


def make_option_pdk(
    root: Path,
    *,
    variant: str = VARIANT,
    runner: str | None | object = _DEFAULT,
    deck: str | None | object = _DEFAULT,
    rule_decks: dict[str, str] | None = None,
    sources: str = "open_pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7",
) -> Path:
    """Fabricate a gf180mcuD-shaped install under ``root`` and return ``root``.

    ``root/<variant>/libs.tech/ngspice`` holds the model library a request's
    ``models.lib`` resolves against; ``libs.tech/klayout/tech/lvs`` (the
    nested layout the installed gf180mcuD ships) holds the runner, the deck
    and ``rule_decks/``. By default the runner binds variant D to
    ``poly_res=1k`` / ``mim_cap=2`` and the deck's defaults agree.
    ``runner``/``deck`` of ``None`` omit that file, and ``rule_decks``
    replaces the text of the default ``{res_extraction, mimcap_extraction,
    mimcap_derivations}.lvs`` set; a default it leaves out is written empty,
    since the deck includes all three.
    """
    if runner is _DEFAULT:
        runner = runner_with()
    if deck is _DEFAULT:
        deck = deck_with()
    variant_dir = root / variant
    ngspice = variant_dir / "libs.tech" / "ngspice"
    ngspice.mkdir(parents=True)
    (ngspice / "sm141064.ngspice").write_text(
        ".lib typical\n.lib 'sm141064.spice' res_typical\n.endl typical\n",
        encoding="utf-8",
    )
    if sources is not None:
        (variant_dir / "SOURCES").write_text(sources, encoding="utf-8")
    if runner is None and deck is None and rule_decks is None:
        return root
    lvs = variant_dir / "libs.tech" / "klayout" / "tech" / "lvs"
    lvs.mkdir(parents=True)
    if runner is not None:
        (lvs / "run_lvs.py").write_text(runner, encoding="utf-8")
    if deck is not None:
        (lvs / "gf180mcu.lvs").write_text(deck, encoding="utf-8")
    defaults = {
        "res_extraction.lvs": RES_EXTRACTION,
        "mimcap_extraction.lvs": MIMCAP_EXTRACTION,
        "mimcap_derivations.lvs": MIMCAP_DERIVATIONS,
    }
    decks = (
        defaults
        if rule_decks is None
        else {**dict.fromkeys(defaults, ""), **rule_decks}
    )
    (lvs / "rule_decks").mkdir()
    for name, text in decks.items():
        (lvs / "rule_decks" / name).write_text(text, encoding="utf-8")
    return root
