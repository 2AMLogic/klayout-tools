"""An exclusion rests only on evidence shown to be used (issue #10314).

A selection counts when the runner is shown to pass it to KLayout, a
declaration when it runs whenever its branch does, and a runset when every file
it loads and every class it declares is accounted for. Each case here once got
a verdict from less than that.
"""

from __future__ import annotations

import pytest

from helpers.pdk_option_fixtures import (
    LAUNCH_CALL,
    RES_EXTRACTION,
    VARIANT,
    deck_with,
    runner_with,
)
from helpers.pdk_option_sim_fixtures import request, store, write_body
from klayout_tools import sim
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.pdk_option_runner import read_runner
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_2K = "ppolyf_u_2k_6p0"
_1K = "ppolyf_u_1k_6p0"
_TAIL = "r_length=10u r_width=2u"
_WHEN_1K = "when '1k'\n"


def _option(info, name="poly_res"):
    options = option_device_families(info)["options"]
    return next(entry for entry in options if entry["option"] == name)


def _netlist(tmp_path, model):
    return write_body(tmp_path, f"X1 in 0 0 {model} {_TAIL}\n")


def _gate(tmp_path, model):
    return sim.run_sim(
        request(
            tmp_path,
            f"V1 in 0 1\nX1 in 0 0 {model} {_TAIL}\n",
        ),
        dry_run=True,
        fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE],
    )


# --------------------------------------------------------------------------- #
# The runner: a mapping is read only when it becomes the -rd flags
# --------------------------------------------------------------------------- #

_REPORTING_RUNNER = """\
def report_options():
    options = {}
    options["poly_res"] = "2k"
    return options


def run(lvs_file):
    print(report_options())
    check_call(f"klayout -b -r {lvs_file} -rd mim_cap=2", shell=True)
"""


def test_a_dictionary_that_is_only_reported_selects_nothing(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch, runner=_REPORTING_RUNNER)

    report = check_netlist(_netlist(tmp_path, _1K), pdk=info)

    assert report["diagnostics"] == []
    assert _option(info)["selected"] is None
    assert _gate(tmp_path, _1K)["status"] == "valid"


@pytest.mark.parametrize(
    "old, new",
    [
        (LAUNCH_CALL, "print(switches)"),
        (
            LAUNCH_CALL,
            f"tweak(switches)\n    {LAUNCH_CALL}",
        ),
        (
            "    check_call(f",
            '    check_call("klayout -b -r other.lvs", shell=True)\n    check_call(f',
        ),
        ("check_call(f", "print(f"),
        ('return " ".join', 'sws = {}\n    return " ".join'),
        (
            "    check_call(f",
            '    cmd = f"klayout {build_switches_string(sws)}"\n'
            '    cmd = "klayout"\n    check_call(cmd)\n    print(f',
        ),
        (
            LAUNCH_CALL,
            LAUNCH_CALL.replace("switches)", "other)"),
        ),
    ],
    ids=[
        "unused",
        "passed-on",
        "second-launch",
        "never-run",
        "rebound",
        "overwritten-command",
        "other",
    ],
)
def test_a_broken_link_to_the_flags_leaves_the_selection_unknown(old, new):
    text = runner_with()
    assert text.count(old) == 1

    runner = read_runner(text.replace(old, new), VARIANT)

    assert runner.bindings == {}
    assert runner.hides("poly_res")


def test_the_linked_runner_is_read():
    assert read_runner(runner_with(), VARIANT).bindings["poly_res"] == "1k"


@pytest.mark.parametrize(
    "condition, expected",
    [
        ('arguments["--variant"].lower() == "D"', "1k"),
        ('arguments["--variant"].lower() == "d"', "2k"),
        ('arguments["--variant"].upper() == "D"', "2k"),
        ('arguments["--variant"].upper() == "d"', "1k"),
        ('arguments["--variant"] == "gf180mcuD"', "1k"),
        ('arguments["--variant"] == "d"', "1k"),
    ],
)
def test_a_selector_comparison_keeps_its_meaning(condition, expected):
    marker = '        switches["mim_cap"] = "2"\n    else:\n'
    text = runner_with()
    assert text.count(marker) == 1
    extra = f'    if {condition}:\n        switches["poly_res"] = "2k"\n'
    end = "    return switches\n"
    text = text.replace(end, extra + end)

    assert read_runner(text, VARIANT).bindings.get("poly_res") == expected


_RETURN_SWITCHES = "    return switches\n"
_FALLBACK = (
    '    if arguments["--defaults"]:\n        defaults = {}\n        return defaults\n'
)
_SHELL_CALL = (
    '    check_call(f"klayout -b -r {lvs_file} {build_switches_string(sws)}", '
    "shell=True)"
)


@pytest.mark.parametrize(
    "shape",
    [
        _FALLBACK,
        '    if arguments["--defaults"]:\n        return switches\n'
        '    switches["poly_res"] = "1k"\n',
    ],
    ids=["missing-key", "changed-after-return"],
)
def test_all_switch_mappings_returned_must_agree(tmp_path, monkeypatch, shape):
    runner = runner_with(poly_res="2k").replace(
        _RETURN_SWITCHES, shape + _RETURN_SWITCHES
    )
    info = store(tmp_path, monkeypatch, runner=runner)

    _assert_resistors_unchecked(tmp_path, info)


def test_each_selector_spelling_has_its_own_path(tmp_path, monkeypatch):
    runner = runner_with().replace(
        "        exit(1)", '        raise ValueError("variant")'
    )
    runner = runner.replace(
        _RETURN_SWITCHES,
        '    if arguments["--variant"] == "gf180mcuD":\n'
        '        switches["poly_res"] = "2k"\n' + _RETURN_SWITCHES,
    )
    info = store(tmp_path, monkeypatch, runner=runner)

    assert check_netlist(_netlist(tmp_path, _1K), pdk=info)["status"] == "clean"
    assert _gate(tmp_path, _1K)["status"] == "valid"
    with pytest.raises(SimError) as error:
        _gate(tmp_path, _2K)
    assert error.value.code == MODEL_OPTION_EXCLUDED_CODE


def test_successful_spellings_can_disagree_on_one_switch(tmp_path, monkeypatch):
    runner = runner_with().replace(
        "    else:\n        logging.error",
        '    elif arguments["--variant"] == "gf180mcuD":\n'
        '        switches["poly_res"] = "2k"\n'
        '        switches["mim_cap"] = "2"\n'
        "    else:\n        logging.error",
    )
    info = store(tmp_path, monkeypatch, runner=runner)

    _assert_resistors_unchecked(tmp_path, info)
    assert _option(info, "mim_cap")["selected"] == "2"


@pytest.mark.parametrize(
    "call",
    [
        '    check_call([f"klayout -b -r {lvs_file}", build_switches_string(sws)], '
        "shell=True)",
        '    argv = (f"klayout -b -r {lvs_file}", build_switches_string(sws))\n'
        "    check_call(argv, shell=True)",
        '    check_call(f"klayout -b -r {lvs_file}", build_switches_string(sws), '
        "shell=True)",
        _SHELL_CALL.replace("shell=True", "shell=USE_SHELL"),
        '    check_call(["klayout", "-b", "-r", lvs_file, build_switches_string(sws)])',
    ],
    ids=[
        "shell-list",
        "shell-tuple-alias",
        "other-parameter",
        "unknown-shell",
        "unsplit",
    ],
)
def test_only_the_executed_command_can_supply_flags(tmp_path, monkeypatch, call):
    runner = runner_with(poly_res="2k")
    assert _SHELL_CALL in runner
    info = store(tmp_path, monkeypatch, runner=runner.replace(_SHELL_CALL, call))

    _assert_resistors_unchecked(tmp_path, info)


@pytest.mark.parametrize("subject", ["$poly_res", "ALIAS"])
def test_a_constant_fallback_applies_only_to_the_case_subject(
    tmp_path, monkeypatch, subject
):
    deck = RES_EXTRACTION.replace("case POLY_RES", f"case {subject}")
    deck = deck.replace(
        "end\n\n# ===",
        f"else\n  extract_devices(resistor('{_2K}', 2000), layers)\nend\n\n# ===",
        1,
    )
    info = store(
        tmp_path,
        monkeypatch,
        runner=None,
        deck="ALIAS = $poly_res\n" + deck_with(),
        rule_decks={"res_extraction.lvs": deck},
    )

    _assert_resistors_unchecked(tmp_path, info)


def _assert_resistors_unchecked(tmp_path, info):
    for model in (_1K, _2K):
        report = check_netlist(
            _netlist(tmp_path, model),
            pdk=info,
            fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE],
        )
        assert report["status"] == "not_checked"
        assert report["diagnostics"] == []
        gated = _gate(tmp_path, model)
        assert gated["status"] == "valid"
        assert gated.get("diagnostics", []) == []


# --------------------------------------------------------------------------- #
# The decks: every class is attributed, only plain declarations establish one
# --------------------------------------------------------------------------- #


def _decks(extra):
    """The fixture resistor deck with ``extra`` leading the ``1k`` branch."""
    assert RES_EXTRACTION.count(_WHEN_1K) == 1
    return {"res_extraction.lvs": RES_EXTRACTION.replace(_WHEN_1K, _WHEN_1K + extra)}


@pytest.mark.parametrize(
    "statement",
    [
        "extract_devices resistor('{0}', 1), {{}}",
        "extract_devices(resistor '{0}', 1)",
        "extract_devices(resistor(name, 1), {{}})",
        "extract_devices(resistor('{0}' + suffix, 1), {{}})",
        "send(:extract_devices, resistor('{0}', 1), {{}})",
    ],
)
def test_an_unattributed_declaration_excludes_nothing(tmp_path, monkeypatch, statement):
    info = store(
        tmp_path,
        monkeypatch,
        rule_decks=_decks(f"  {statement.format(_2K)}\n"),
    )

    report = option_device_families(info)

    assert report["reason"] == "unread_declaration"
    assert check_netlist(_netlist(tmp_path, _2K), pdk=info)["diagnostics"] == []


_DECLARE = f"extract_devices(resistor('{_2K}', 1), {{}})"


@pytest.mark.parametrize(
    "statement",
    [
        f"  {_DECLARE} if false\n",
        f"  {_DECLARE} unless enabled\n",
        f"  if false\n    {_DECLARE}\n  end\n",
        f"  [].each do |x|\n    {_DECLARE}\n  end\n",
        f"  enabled &&\n    {_DECLARE}\n",
        f"  false and {_DECLARE}\n",
        f"  case MODE\n  when 'x'\n    {_DECLARE}\n  end\n",
    ],
)
def test_a_guarded_declaration_is_unjudged(tmp_path, monkeypatch, statement):
    info = store(tmp_path, monkeypatch, rule_decks=_decks(statement))

    report = check_netlist(_netlist(tmp_path, _2K), pdk=info)

    assert _2K in _option(info)["undecided"]
    assert _2K not in _option(info)["excluded"]
    assert report["diagnostics"] == []
    assert report["status"] != "clean"
    assert [(e["model"], e["reason"]) for e in report["unjudged"]] == [
        (_2K, "conditional_declaration")
    ]


def test_a_plain_declaration_in_the_selected_branch_is_built(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch, rule_decks=_decks(f"  {_DECLARE}\n"))

    report = check_netlist(_netlist(tmp_path, _2K), pdk=info)

    assert report["status"] == "clean"


# --------------------------------------------------------------------------- #
# The closure: a computed load is known only from its own glob
# --------------------------------------------------------------------------- #

_EMPTY_GLOB = "Dir[File.join(__dir__, 'extra', '*.rb')].each { |p| load p }\n"


@pytest.mark.parametrize(
    "directive",
    [
        _EMPTY_GLOB + "aliases = File.join(__dir__, 'aliases.rb')\nload aliases\n",
        _EMPTY_GLOB + "load $aliases\n",
        _EMPTY_GLOB + "load(*aliases)\n",
        "Dir[File.join(__dir__, 'extra', '*.rb')].each { |p| load q }\n",
        "eval(File.read(aliases))\n",
        "files = Dir[File.join(__dir__, 'extra', '*.rb')] + [aliases]\n"
        "files.each { |f| load f }\n",
        "files = Dir[File.join(__dir__, 'extra', '*.rb')]\nfiles << aliases\n"
        "files.each { |f| load f }\n",
        "files = Dir[File.join(__dir__, 'extra', '*.rb')]\n  .push(aliases)\n"
        "files.each { |f| load f }\n",
    ],
)
def test_an_unaccounted_load_leaves_the_runset_incomplete(
    tmp_path, monkeypatch, directive
):
    info = store(tmp_path, monkeypatch, deck=deck_with() + directive)
    lvs = tmp_path / "store" / VARIANT / "libs.tech" / "klayout" / "tech" / "lvs"
    (lvs / "extra").mkdir()
    (lvs / "extra" / "empty.rb").write_text("", encoding="utf-8")

    assert option_device_families(info)["reason"] == "incomplete_lvs_deck"


@pytest.mark.parametrize(
    "directive",
    [
        _EMPTY_GLOB,
        "Dir[File.join(__dir__, 'extra', '*.rb')].each do |p|\n  load(p)\nend\n",
        "files = Dir[File.join(__dir__, 'extra', '*.rb')]\nfiles.each { |f| load f }\n",
    ],
)
def test_a_globs_own_load_is_followed(tmp_path, monkeypatch, directive):
    info = store(tmp_path, monkeypatch, deck=deck_with() + directive)
    lvs = tmp_path / "store" / VARIANT / "libs.tech" / "klayout" / "tech" / "lvs"
    (lvs / "extra").mkdir()
    (lvs / "extra" / "empty.rb").write_text("", encoding="utf-8")

    assert option_device_families(info)["status"] == "known"


def test_the_runner_fixture_selects_variant_d(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch, runner=runner_with(poly_res="2k"))

    assert _option(info)["selected"] == "2k"
