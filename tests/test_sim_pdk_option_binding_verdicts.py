"""Evidence is bound to what the tool itself reads (#10314).

Each case once produced a wrong verdict: a runner value taken from a mapping
other than the one given to KLayout, or as it stood after the flags were built;
a netlist scanned as written rather than as ``netlist_overrides`` rewrote it; a
library declaration split by a backslash continuation; and a computed Ruby
``when`` value read as its own text.
"""

from __future__ import annotations

import pytest

from helpers.pdk_option_fixtures import VARIANT
from helpers.pdk_option_sim_fixtures import request, store, warnings, write_body
from klayout_tools import sim
from klayout_tools.pdk_option_deck import deck_families
from klayout_tools.pdk_option_ruby import ruby_code
from klayout_tools.pdk_option_runner import read_runner
from klayout_tools.sim_pdk_option_check import MODEL_OPTION_EXCLUDED_CODE
from klayout_tools.sim_pdk_option_netlist import element_lines
from klayout_tools.sim_pdk_option_params import composed_params

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


# --------------------------------------------------------------------------- #
# The mapping behind the flags, as it stood when they were built
# --------------------------------------------------------------------------- #


def _join(name):
    return f'flags = " ".join(f"-rd {{k}}={{v}}" for k, v in {name}.items())\n'


_LAUNCH = 'check_call(f"klayout -b -r gf180mcu.lvs {flags}", shell=True)\n'
_SET_2K = 's = {}\ns["poly_res"] = "2k"\n'

_CHANGED_AFTER = {
    "module": _SET_2K + _join("s") + 's["poly_res"] = "1k"\n' + _LAUNCH,
    "update": _SET_2K + _join("s") + 's.update(poly_res="1k")\n' + _LAUNCH,
    "rebound": _SET_2K + _join("s") + 's = {"poly_res": "1k"}\n' + _LAUNCH,
    "function": (
        "def main():\n"
        '    s = {"poly_res": "2k"}\n'
        f"    {_join('s')}"
        '    s["poly_res"] = "1k"\n'
        f"    {_LAUNCH}"
        "    return s\n"
    ),
    "source_of_a_copy": (
        's = {"poly_res": "2k"}\nt = s.copy()\ns["poly_res"] = "1k"\n'
        + _join("t")
        + _LAUNCH
    ),
    "keyword_override": (
        's = {"poly_res": "1k"}\nt = dict(s, poly_res="2k")\n' + _join("t") + _LAUNCH
    ),
}


@pytest.mark.parametrize("text", _CHANGED_AFTER.values(), ids=_CHANGED_AFTER)
def test_a_mapping_not_read_as_the_flags_held_it_binds_nothing(text):
    runner = read_runner(text, VARIANT)

    assert runner.bindings == {}
    assert runner.cause == "flags_not_traced"


def test_a_write_before_the_flags_are_built_is_read():
    runner = read_runner(_SET_2K + _join("s") + _LAUNCH, VARIANT)

    assert runner.bindings == {"poly_res": "2k"}


def test_a_write_to_the_copy_passed_on_is_read():
    text = 's = {}\nt = s.copy()\nt["poly_res"] = "2k"\n' + _join("t") + _LAUNCH

    assert read_runner(text, VARIANT).bindings == {"poly_res": "2k"}


def test_a_write_under_a_later_name_is_not_lost():
    text = (
        'def build():\n    s = {}\n    s["poly_res"] = "1k"\n    return s\n'
        's = build()\ns["poly_res"] = "2k"\n' + _join("s") + _LAUNCH
    )

    runner = read_runner(text, VARIANT)

    assert "poly_res" not in runner.bindings
    assert runner.hides("poly_res")


def test_a_mapping_that_is_only_logged_is_not_evidence():
    text = (
        's = {}\ns["threads"] = "4"\n'
        'logged = {}\nlogged["poly_res"] = "2k"\n'
        "for key, value in logged.items():\n"
        '    logging.info("%s=%s", key, value)\n' + _join("s") + _LAUNCH
    )

    runner = read_runner(text, VARIANT)

    assert runner.bindings == {"threads": "4"}
    assert runner.hidden_by("poly_res") == "no_literal_binding"


# --------------------------------------------------------------------------- #
# The netlist as dispatched
# --------------------------------------------------------------------------- #


def test_a_value_an_override_replacement_declares_is_not_a_model(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)
    write_body(
        tmp_path,
        ".subckt dut a b\nR1 a b 1k\n.ends\n.param ppolyf_u_2k_6p0=1000\n",
        name="repl.spice",
    )
    netlist = (
        ".subckt dut a b\nR9 a b 1k\n.ends\n"
        "V1 in 0 1\nR1 in 0 ppolyf_u_2k_6p0\nXdut in 0 dut\n"
    )
    override = {"subckt": [{"name": "dut", "replacement": "repl.spice"}]}

    report = sim.run_sim(
        request(tmp_path, netlist, netlist_overrides=override),
        dry_run=True,
        fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE],
    )

    assert warnings(report) == []


# --------------------------------------------------------------------------- #
# Backslash continuations in the decks around the netlist
# --------------------------------------------------------------------------- #


def test_a_split_library_declaration_is_read_like_a_single_line(tmp_path):
    netlist = write_body(tmp_path, "R1 in 0 ppolyf_u_2k_6p0\n")
    library = write_body(
        tmp_path,
        ".lib typical\n.param other=1 \\\\\nppolyf_u_2k_6p0=1000\n.endl\n",
        name="models.lib",
    )

    class Point:
        param_file = None
        process = None
        process_sections = ("typical",)

        def section_lib(self, index, default):
            return default

    names = composed_params(netlist, [Point()], library)

    assert names == {"other", "ppolyf_u_2k_6p0"}


def test_a_joined_line_keeps_the_numbers_of_the_lines_after_it():
    cards = element_lines("a \\\\\n\nb\n.include x\n")

    assert [(first, card.split()) for first, card in cards if card] == [
        (0, ["a", "b"]),
        (3, [".include", "x"]),
    ]


# --------------------------------------------------------------------------- #
# Computed `when` values
# --------------------------------------------------------------------------- #


def _poly_family(when):
    deck = (
        "POLY_RES = $poly_res || '1k'\n"
        "sheet = 1\n"
        "case POLY_RES\n"
        f"when {when}\n"
        "  extract_devices(resistor_with_bulk('shared_poly', 1000, R), {})\n"
        "end\n"
    )
    return deck_families([(ruby_code(deck), "res.lvs")])["poly_res"]


@pytest.mark.parametrize(
    "when",
    [
        '"#{sheet}k", "2k"',
        "\"#{names['a']}\"",
        '"#$sheet"',
        '"#@sheet"',
        '"\\x31k"',
    ],
)
def test_a_computed_when_value_leaves_the_family_unreadable(when):
    family = _poly_family(when)

    assert family.ambiguous
    assert family.values == {}


@pytest.mark.parametrize("when", ["\"1k\", '2k'", "'#{sheet}k'", '"#1"'])
def test_a_literal_when_value_is_read(when):
    family = _poly_family(when)

    assert not family.ambiguous
    assert family.values
