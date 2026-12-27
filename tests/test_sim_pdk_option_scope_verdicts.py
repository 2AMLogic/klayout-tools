"""The option-exclusion check judges only what it can scope (#10314).

Each case here once produced a wrong verdict: a device inside ``.if``, a model
position on a passive or BJT card that was not read, a write to an unrelated
mapping taken as the variant's selection, model names compared with case, an
extraction call quoted in a log message, and ``clean`` reported for a model an
unknown option controls.
"""

from __future__ import annotations

import pytest

from helpers.pdk_option_fixtures import (
    RES_EXTRACTION,
    VARIANT,
    make_option_pdk,
    runner_with,
)
from helpers.pdk_option_sim_fixtures import request, store, warnings, write_body
from klayout_tools import pdk, sim
from klayout_tools.cli import main
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.pdk_option_ruby import ruby_code
from klayout_tools.pdk_option_runner import read_runner
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
)
from klayout_tools.sim_pdk_option_netlist import instance_models, scan_instances

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_CARD_2K = "Xbad in 0 0 ppolyf_u_2k_6p0\n"


# --------------------------------------------------------------------------- #
# `.if` blocks: not established as active
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("opener", [".if (0)", ".if(0)", ".IF (0)"])
def test_a_card_inside_a_conditional_is_not_active(opener):
    text = f"{opener}\n{_CARD_2K}.elseif (1)\nX2 a b res\n.else\nX3 a b res\n.endif\n"

    active, conditional, _ = scan_instances(text + "X4 a b res\n")

    assert active == [("X4", "res")]
    assert [name for name, _ in conditional] == ["Xbad", "X2", "X3"]


def test_a_nested_conditional_stays_inactive_until_the_outer_one_closes():
    text = ".if (a)\n.if (b)\n.endif\nX1 a b res\n.endif\nX2 a b res\n"

    assert instance_models(text) == [("X2", "res")]


def test_an_inactive_excluded_device_never_gates_a_run(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)
    netlist = f"V1 in 0 1\n.if (0)\n{_CARD_2K}.endif\nR1 in 0 1k\n"

    report = sim.run_sim(
        str(request(tmp_path, netlist=netlist)),
        dry_run=True,
        fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE],
    )

    assert warnings(report) == []


def test_a_conditional_excluded_device_is_not_called_clean(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)
    netlist = write_body(tmp_path, f".if (0)\n{_CARD_2K}.endif\n")

    report = check_netlist(netlist, pdk=info)

    assert report["status"] == "not_checked"
    assert report["diagnostics"] == []
    assert report["instance_count"] == 1
    assert report["unjudged"] == [
        {
            "model": "ppolyf_u_2k_6p0",
            "option": "poly_res",
            "reason": "conditional_instance",
            "instances": ["Xbad"],
        }
    ]


# --------------------------------------------------------------------------- #
# Model positions on passive and BJT cards
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "card, model",
    [
        ("Rtest in 0 poly2k l=2u w=1u", "poly2k"),
        ("Rtest in 0 poly2k", "poly2k"),
        ("Rtest in 0 4k poly2k", "poly2k"),
        ("Rtest in 0 {rval} poly2k", "poly2k"),
        ("Ctest in 0 mimcap l=2u w=1u", "mimcap"),
        ("Ltest in 0 1n coil", "coil"),
        ("Qtest c b 0 highgain 2", "highgain"),
        ("Qtest c b e highgain 2 off", "highgain"),
        ("Qtest c b e sub highgain 1 1 1", "highgain"),
        ("Qtest c b e highgain", "highgain"),
        ("Qtest c b e 2N2222", "2N2222"),
    ],
)
def test_a_legal_passive_or_bjt_form_names_its_model(card, model):
    assert instance_models(card + "\n") == [(card.split()[0], model)]


@pytest.mark.parametrize(
    "card",
    [
        "R1 in 0 1k",
        "R1 in 0 4.7Meg tc1=1e-3",
        "R1 in 0 '2*rval'",
        "R1 in 0 1k ac 2k",
        "C1 in 0 1p ic=0",
        "C1 in 0 10uF",
        "L1 in 0 1e-9",
        "Q1 c b 0",
    ],
)
def test_an_ordinary_value_or_node_is_never_a_model(card):
    assert instance_models(card + "\n") == []


# --------------------------------------------------------------------------- #
# The runner: only the mapping that supplies the switches is evidence
# --------------------------------------------------------------------------- #


def _before_return(extra, runner=None):
    runner = runner or runner_with()
    marker = "    return switches\n"
    head, found, tail = runner.rpartition(marker)
    assert found
    return head + extra + marker + tail


def _selection(runner):
    return read_runner(runner, VARIANT).bindings.get("poly_res")


@pytest.mark.parametrize(
    "runner",
    [
        _before_return('    notes = {}\n    notes["poly_res"] = "2k"\n'),
        _before_return('    notes = {"poly_res": "2k"}\n'),
        runner_with() + '\ndef docs():\n    d = {}\n    d["poly_res"] = "2k"\n',
    ],
    ids=["unrelated_write", "unrelated_display", "unreturned_in_a_helper"],
)
def test_an_unrelated_mapping_does_not_move_the_selection(runner):
    assert _selection(runner) == "1k"


_AMBIGUOUS = {
    "uncalled_helper": runner_with()
    + '\ndef unused():\n    switches["poly_res"] = "2k"\n',
    "caller_override": runner_with()
    + '\ndef run(sws):\n    new = sws.copy()\n    new["poly_res"] = "2k"\n',
    "other_option_selector": _before_return(
        '    if arguments.get("--reference-variant") == "D":\n'
        '        switches["poly_res"] = "2k"\n'
    ),
    "self_splat": _before_return('    switches = {**switches, "poly_res": "2k"}\n'),
    "passed_to_a_call": _before_return("    apply_overrides(switches)\n"),
    "aliased": _before_return('    other = switches\n    other["poly_res"] = "2k"\n'),
    "merged_private": _before_return(
        '    notes = {}\n    notes["poly_res"] = "2k"\n    switches.update(notes)\n'
    ),
    "computed_key": _before_return('    switches[name] = "2k"\n'),
    "deleted": _before_return('    del switches["poly_res"]\n'),
    "popped": _before_return('    switches.pop("poly_res")\n'),
    "setdefault": _before_return('    switches.setdefault("poly_res", "2k")\n'),
    "cleared": _before_return("    switches.clear()\n"),
    "copied_and_returned": runner_with().replace(
        "    return switches\n",
        '    new = switches.copy()\n    new["poly_res"] = "2k"\n    return new\n',
    ),
    "global_rebind": runner_with()
    + "\ndef patch():\n    global switches\n    switches = other\n",
}


@pytest.mark.parametrize("form", sorted(_AMBIGUOUS))
def test_a_change_that_may_reach_the_switches_leaves_the_option_unread(form):
    runner = read_runner(_AMBIGUOUS[form], VARIANT)

    assert runner.bindings.get("poly_res") is None
    assert runner.hides("poly_res")


def test_an_unrelated_global_statement_changes_nothing():
    runner = runner_with() + "\ndef log():\n    global logger\n    logger = None\n"

    assert _selection(runner) == "1k"


def test_reporting_the_switches_does_not_lose_them():
    runner = _before_return(
        '    logging.info(switches)\n    print(f"{switches}", len(switches))\n'
        "    for key in switches:\n        logging.info(switches[key])\n"
    )

    assert _selection(runner) == "1k"


def test_an_early_return_makes_later_writes_dead_for_the_variant():
    runner = runner_with().replace(
        '        switches["mim_cap"] = "2"\n    else:',
        '        switches["mim_cap"] = "2"\n        return switches\n    else:',
    )

    assert _selection(_before_return('    switches["poly_res"] = "2k"\n', runner)) == (
        "1k"
    )


def test_a_module_level_mapping_turned_into_flags_is_read():
    text = (
        'sws = {}\nsws["poly_res"] = "2k"\nnotes = {}\nnotes["poly_res"] = "3k"\n'
        'flags = " ".join(f"-rd {k}={v}" for k, v in sws.items())\n'
        'check_call(f"klayout -b {flags}", shell=True)\n'
    )

    assert _selection(text) == "2k"


# --------------------------------------------------------------------------- #
# Rule decks: model identity and executable declarations
# --------------------------------------------------------------------------- #


def _families(tmp_path, res_extraction, **kwargs):
    root = make_option_pdk(
        tmp_path / "pdks",
        rule_decks={"res_extraction.lvs": res_extraction},
        **kwargs,
    )
    return option_device_families(pdk.find_pdk(variant=VARIANT, root=str(root)))


def _poly(families):
    (entry,) = [e for e in families["options"] if e["option"] == "poly_res"]
    return entry


def _in_branch(value, line):
    header = f"when '{value}'\n"
    assert header in RES_EXTRACTION
    return RES_EXTRACTION.replace(header, header + line + "\n")


def test_a_model_the_selection_builds_in_another_case_is_not_excluded(tmp_path):
    deck = _in_branch("1k", "  extract_devices(resistor('Buildable_Res', 1), l)")
    deck = deck.replace(
        "when '2k'\n",
        "when '2k'\n  extract_devices(resistor('BUILDABLE_RES', 1), l)\n",
    )

    excluded = _poly(_families(tmp_path, deck))["excluded"]

    assert "buildable_res" not in {model.lower() for model in excluded}


@pytest.mark.parametrize(
    "line",
    [
        "logger.info(\"Example: extract_devices(resistor('log_only', 42), l)\")",
        "logger.info('extract_devices(resistor(\"log_only\", 42), l)')",
        "note = <<~MSG\n  extract_devices(resistor('log_only', 42), l)\nMSG",
        "note = 'usage:\n  extract_devices(resistor(\"log_only\", 42), l)\n'",
        "note = %q{extract_devices(resistor('log_only', 42), l)}",
    ],
    ids=["double_quoted", "single_quoted", "heredoc", "multi_line", "percent"],
)
def test_a_quoted_extraction_call_declares_nothing(tmp_path, line):
    poly = _poly(_families(tmp_path, _in_branch("2k", line)))

    assert "log_only" not in poly["excluded"]
    assert "log_only" not in poly["values"]["2k"]


def test_a_quoted_call_does_not_count_as_a_second_declaration(tmp_path):
    quoted = "logger.info(\"extract_devices(resistor('ppolyf_u_2k', 1), l)\")\n"

    excluded = _poly(_families(tmp_path, quoted + RES_EXTRACTION))["excluded"]

    assert "ppolyf_u_2k" in excluded


@pytest.mark.parametrize(
    "line",
    [
        "x = \"# not a comment\"; extract_devices(resistor('kept', 1), l)",
        "# don't\n  extract_devices(resistor('kept', 1), l)  # it's 2k",
        "q = ?'\n  extract_devices(resistor('kept', 1), l)",
        "s = a.split(/['\"]/)\n  extract_devices(resistor('kept', 1), l)",
    ],
    ids=["hash_in_string", "apostrophes_in_comments", "character", "regex"],
)
def test_quotes_that_open_no_string_hide_no_declaration(line):
    assert "extract_devices(resistor('kept', 1), l)" in ruby_code(line + "\ny = 'z'\n")


@pytest.mark.parametrize(
    "before",
    [
        # The installed gf180mcu driver: `#{}` in a backtick command, then a
        # string that spans a line.
        'msg = "a (" + `pmap #{Process.pid} | tail -1`[1, 2] + ") : #{msg}\n"',
        # A quote the scan does not expect (a bare regex argument).
        'parts = line.split /"/',
    ],
    ids=["backtick", "bare_regex"],
)
def test_the_scan_keeps_its_place_across_lines(before):
    after = 'log("s #{x}")\n  extract_devices(resistor(\'kept\', 1), l)\nlog("e")\n'

    assert ruby_code(f"{before}\n{after}").endswith(after.rstrip("\n") + "\n")


def test_an_unterminated_string_is_scanned_in_linear_time():
    """Overlapping alternatives would try every split of each ``#{}``."""
    text = 'x = "' + "#{a}" * 200

    # Returning at all is the assertion: the comment rule then cuts at the
    # first `#`, as it does outside any string.
    assert ruby_code(text) == 'x = "'


# --------------------------------------------------------------------------- #
# An unknown option carries into the standalone verdict
# --------------------------------------------------------------------------- #

_COMPUTED = runner_with().replace(
    'switches["poly_res"] = "1k"', 'switches["poly_res"] = arguments["--resistor"]'
)


def test_a_model_an_unknown_option_controls_is_not_checked(
    tmp_path, monkeypatch, capsys
):
    info = store(tmp_path, monkeypatch, runner=_COMPUTED)
    netlist = write_body(tmp_path, _CARD_2K)

    report = check_netlist(netlist, pdk=info)
    code = main(["sim", "--check-models", netlist, "--pdk", VARIANT])

    assert report["capability"]["status"] == "known"
    assert report["status"] == "not_checked"
    assert report["unjudged"][0]["reason"] == "option_unknown"
    assert code == 4
    assert "unjudged: ppolyf_u_2k_6p0 (Xbad) - option_unknown" in (
        capsys.readouterr().out
    )


def test_a_netlist_outside_the_unknown_option_stays_clean(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch, runner=_COMPUTED)
    netlist = write_body(tmp_path, "C1 a b cap_mim_2f0fF\nR1 a b rm1\n")

    report = check_netlist(netlist, pdk=info)

    assert (report["status"], report["unjudged"]) == ("clean", [])


def test_a_model_under_an_unread_when_clause_is_undecided(tmp_path):
    deck = RES_EXTRACTION.replace("when '3k'\n", "when THREE_K\n")

    poly = _poly(_families(tmp_path, deck))

    assert poly["reason"] == "branch_values_not_literal"
    assert "ppolyf_u_3k_6p0" in poly["undecided"]
    assert "rm1" not in poly["undecided"]
