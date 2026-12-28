"""The option-exclusion gate neither misses nor invents a verdict (#10314).

Each case here once did one or the other: a trailing-backslash continuation or
a wrapped ``extract_devices`` call hid the 2k resistor, while an uncalled
runner helper, a guarded Ruby load and a later-overridden deck default each
rejected a model on no evidence.
"""

from __future__ import annotations

import pytest

from helpers.pdk_option_fixtures import (
    MIMCAP_EXTRACTION,
    RES_EXTRACTION,
    VARIANT,
    deck_with,
    runner_with,
)
from helpers.pdk_option_sim_fixtures import (
    RES_DECK,
    request,
    store,
    write_body,
)
from klayout_tools import sim
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.pdk_option_runner import read_runner
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
)
from klayout_tools.sim_pdk_option_netlist import instance_models

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_2K = "ppolyf_u_2k_6p0"
_1K = "ppolyf_u_1k_6p0"
_TAIL = "r_length=10u r_width=2u"


def _option(info, name="poly_res"):
    options = option_device_families(info)["options"]
    return next(entry for entry in options if entry["option"] == name)


# --------------------------------------------------------------------------- #
# A line ending in two backslashes takes the next one
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "card",
    [
        f"Xr in 0 0 \\\\\n{_2K} {_TAIL}\n",
        f"Xr in 0 0\\\\  \n\n  {_2K} {_TAIL}\n",
        f"Xr in 0 \\\\\n0 \\\\\n{_2K} {_TAIL}\n",
        f"Xr in 0 0 $ note \\\\\n{_2K} {_TAIL}\n",
        f"Xr in 0 0 // note \\\\\n{_2K} {_TAIL}\n",
        f"Xr in 0\n+ 0 \\\\\n{_2K}\n+ {_TAIL}\n",
    ],
)
def test_a_backslash_continued_card_names_its_model(card):
    assert instance_models(card) == [("Xr", _2K)]


def test_a_comment_line_ending_in_backslashes_takes_nothing():
    netlist = f"* note \\\\\nXr in 0 0 {_2K} {_TAIL}\n"

    assert instance_models(netlist) == [("Xr", _2K)]


def test_a_backslash_continued_card_is_gated(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)
    netlist = f"V1 in 0 1\nXr in 0 0 \\\\\n{_2K} {_TAIL}\n"

    with pytest.raises(sim.SimError, match=_2K):
        sim.run_sim(
            str(request(tmp_path, netlist=netlist)),
            dry_run=True,
            fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE],
        )


# --------------------------------------------------------------------------- #
# A wrapped extraction call still belongs to its branch
# --------------------------------------------------------------------------- #


def test_a_wrapped_extraction_call_still_excludes_its_model(tmp_path, monkeypatch):
    call = f"extract_devices(resistor_with_bulk('{_2K}'"
    assert RES_EXTRACTION.count(call) == 1
    wrapped = RES_EXTRACTION.replace(
        call, f"extract_devices(\n      resistor_with_bulk('{_2K}'"
    )
    info = store(
        tmp_path,
        monkeypatch,
        rule_decks={
            "res_extraction.lvs": wrapped,
            "mimcap_extraction.lvs": MIMCAP_EXTRACTION,
        },
    )

    report = check_netlist(write_body(tmp_path, f"X1 in 0 0 {_2K}\n"), pdk=info)

    assert [d["model"] for d in report["diagnostics"]] == [_2K]


# --------------------------------------------------------------------------- #
# Only the mapping that supplies the switches binds anything
# --------------------------------------------------------------------------- #

_LIVE = (
    "def build_switches(arguments):\n"
    "    switches = dict()\n"
    '    switches["mim_cap"] = "2"\n'
    "    return switches\n"
)
_HELPER = (
    "def report_defaults():\n"
    "    labels = dict()\n"
    '    labels["poly_res"] = "2k"\n'
    "    return labels\n"
)
_ENTRY = (
    "def main(arguments):\n"
    "    run(build_switches(arguments))\n"
    'if __name__ == "__main__":\n'
    "    main(arguments)\n"
)


@pytest.mark.parametrize(
    "runner",
    [
        _LIVE + _HELPER,
        _LIVE + _HELPER + _ENTRY,
        _LIVE + _HELPER + _ENTRY + "print(report_defaults())\n",
    ],
    ids=["no-entry-point", "helper-never-called", "helper-also-called"],
)
def test_an_unrelated_returned_mapping_selects_nothing(runner, tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch, runner=runner)

    report = check_netlist(write_body(tmp_path, f"X1 in 0 0 {_1K}\n"), pdk=info)

    assert report["diagnostics"] == []
    assert _option(info)["selected"] is None


def test_the_called_builder_is_read_beside_an_uncalled_one():
    other = 'def other():\n    s = {}\n    s["poly_res"] = "2k"\n    return s\n'

    runner = read_runner(runner_with() + other, VARIANT)

    assert runner.bindings["poly_res"] == "1k"


def test_a_builder_reached_only_as_a_method_is_not_traced():
    text = (
        "class Run:\n"
        "    def build_switches(self):\n"
        "        switches = {}\n"
        '        switches["poly_res"] = "2k"\n'
        "        return switches\n"
        "    def go(self):\n"
        "        run(self.build_switches())\n"
        "Run().go()\n"
    )

    runner = read_runner(text, VARIANT)

    assert runner.bindings == {}
    assert runner.hides("poly_res")


# --------------------------------------------------------------------------- #
# A load that may not run is no evidence
# --------------------------------------------------------------------------- #

_RETIRED = (
    "case POLY_RES\n"
    "when '2k'\n"
    "  extract_devices(resistor('retired_only', 1, NResistor), {})\n"
    "end\n"
)


def _retired_store(tmp_path, monkeypatch, directive):
    info = store(tmp_path, monkeypatch, deck=deck_with() + directive + "\n")
    lvs = tmp_path / "store" / VARIANT / "libs.tech" / "klayout" / "tech" / "lvs"
    (lvs / "retired_rules.rb").write_text(_RETIRED, encoding="utf-8")
    (lvs / "rules").mkdir()
    (lvs / "rules" / "old.rb").write_text(_RETIRED, encoding="utf-8")
    return info


@pytest.mark.parametrize(
    "directive",
    [
        "require_relative 'retired_rules' if false",
        "require_relative('retired_rules') unless true",
        "if false\n  require_relative 'retired_rules'\nend",
        "[].each do |x|\n  load 'retired_rules.rb'\nend",
        "def unused\n  require_relative 'retired_rules'\nend",
        "false &&\n  require_relative 'retired_rules'",
        "false && require_relative('retired_rules')",
        "if false\n# %include retired_rules.rb\nend",
        "Dir[File.join(__dir__, 'rules', '*.rb')].each { |f| require f } if false",
        "if false\n  Dir[File.join(__dir__, 'rules', '*.rb')].each { |f| load f }\nend",
    ],
)
def test_a_guarded_load_leaves_the_runset_incomplete(directive, tmp_path, monkeypatch):
    info = _retired_store(tmp_path, monkeypatch, directive)

    report = check_netlist(write_body(tmp_path, "X1 a b retired_only\n"), pdk=info)

    assert report["diagnostics"] == []
    assert option_device_families(info)["reason"] == "incomplete_lvs_deck"


@pytest.mark.parametrize(
    "directive",
    [
        "require_relative 'retired_rules'",
        "require_relative('retired_rules') # if false",
        "load 'retired_rules.rb';",
        "# %include retired_rules.rb",
        "x = 1 if true\nwhile false do\nend\n[1].each { |v| v }\n"
        "require_relative 'retired_rules'",
        "Dir[File.join(__dir__, 'rules', '*.rb')].each { |f| require f }",
        "x = $a.nil?\nrequire_relative 'retired_rules'",
    ],
)
def test_an_unconditional_load_is_still_followed(directive, tmp_path, monkeypatch):
    info = _retired_store(tmp_path, monkeypatch, directive)

    report = check_netlist(write_body(tmp_path, "X1 a b retired_only\n"), pdk=info)

    assert [d["model"] for d in report["diagnostics"]] == ["retired_only"]


def test_a_guarded_library_require_is_not_a_deck_file(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch, deck=deck_with() + "require 'etc' if x\n")

    assert option_device_families(info)["status"] == "known"


# --------------------------------------------------------------------------- #
# Deck defaults: the include site's order, and the file that declares one
# --------------------------------------------------------------------------- #

_CONFIG = "libs.tech/klayout/tech/lvs/rule_decks/config.lvs"


def _config_store(tmp_path, monkeypatch, driver_default):
    deck = deck_with().replace(
        "POLY_RES = $poly_res || '1k'\n",
        "# %include rule_decks/config.lvs\n" + driver_default,
    )
    return store(
        tmp_path,
        monkeypatch,
        runner=None,
        deck=deck,
        rule_decks={
            "res_extraction.lvs": RES_EXTRACTION,
            "mimcap_extraction.lvs": MIMCAP_EXTRACTION,
            "config.lvs": "POLY_RES = $poly_res || '2k'\n",
        },
    )


def test_conflicting_deck_defaults_select_nothing(tmp_path, monkeypatch):
    info = _config_store(tmp_path, monkeypatch, "POLY_RES = $poly_res || '1k'\n")

    report = check_netlist(write_body(tmp_path, f"X1 in 0 0 {_1K}\n"), pdk=info)

    assert report["diagnostics"] == []
    assert _option(info)["reason"] == "deck_defaults_conflict"


def test_a_default_set_only_by_an_include_is_cited(tmp_path, monkeypatch):
    info = _config_store(tmp_path, monkeypatch, "")

    report = check_netlist(write_body(tmp_path, f"X1 in 0 0 {_1K}\n"), pdk=info)

    [finding] = report["diagnostics"]
    assert finding["selected"] == "2k"
    assert _CONFIG in finding["evidence"] and RES_DECK in finding["evidence"]
