"""Pure-unit cases for the ``mc_frozen_stat_param`` warning (issue #9655).

The sibling ``test_sim_mc_frozen_stat_param.py`` walks synthetic libraries and
drives ``run_sim``. These cases need neither a model tree nor an engine: which
``gauss``/``agauss`` calls on one logical line are short and whose value they
are, and how a list of short calls renders as one report-level diagnostic
(``file`` spelled without a host directory, a bounded message). Split from that
file to keep both under the 500-line limit on a new file.
"""

from __future__ import annotations

import os

import pytest

from klayout_tools import sim, sim_mc_frozen_stat

CODE = "mc_frozen_stat_param"


# --------------------------------------------------------------------------- #
# One logical line: which calls are short, and whose value they are
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "code, function, args",
    [
        # The released PDK card: single-quoted, the comma before the third
        # argument dropped.
        ("'gauss(p_norm,     0.0235  num_sigmas)'", "gauss", 2),
        ("'agauss(p_norm,    0.0235  num_sigmas)'", "agauss", 2),
        ("gauss(p_norm, 0.0235)", "gauss", 2),
        ("AGAUSS(p_norm, 0.0235  num_sigmas)", "agauss", 2),
        ("gauss (p_norm, 0.0235  num_sigmas)", "gauss", 2),
        ("gauss(p_norm)", "gauss", 1),
        ("gauss(p_norm 0.0235 num_sigmas)", "gauss", 1),
    ],
)
def test_a_call_with_fewer_than_three_arguments_is_short(code, function, args):
    short = sim_mc_frozen_stat.short_stat_calls(code)
    assert [(call.function, call.args) for call in short] == [(function, args)]


@pytest.mark.parametrize(
    "code",
    [
        "gauss(p_norm, 0.0235, num_sigmas)",
        "'gauss(p_norm,     0.0235, num_sigmas)'",
        "AGAUSS(0,1.0,1)",
        ".param x = MC_PR_SWITCH*agauss(0, 1.0, 1)",
        "agauss(w, sig_dw, (mm_ok != 1 ? 0 : 1))",
        "agauss(0, sig/sqrt(m*l*w*1e12), (mm_ok != 1 ? 0 : 1))",
        "agauss(0, sqrt(f(a, b)), 1)",
        "agauss(0, {limit(a,b)}, 1)",
        # Four arguments is never short.
        "gauss(p_norm, 0.0235, 0.047, num_sigmas)",
        # A zero deviation is a deliberate constant, not a short call.
        "gauss(p_norm, 0, num_sigmas)",
        # Whole-word match only: these are not `gauss`/`agauss` calls.
        "ugauss(p_norm, 0.0235)",
        "uagauss(p_norm, 0.0235)",
        "my_gauss(p_norm, 0.0235)",
        "xgauss(p_norm, 0.0235)",
        ".param gauss_factor = 2",
        ".param agauss = 1",
    ],
)
def test_a_well_formed_call_is_not_short(code):
    assert sim_mc_frozen_stat.short_stat_calls(code) == []


def test_only_short_calls_are_reported_counting_every_call_for_the_ordinal():
    """``ordinal`` indexes every statistical call on the line, so a later
    short call can still be placed on its physical line."""
    code = ".param ok = gauss(x, y, n) bad = agauss(x, y z)"
    short = sim_mc_frozen_stat.short_stat_calls(code)
    assert [(call.ordinal, call.function, call.args, call.owner) for call in short] == [
        (1, "agauss", 2, "bad")
    ]


def test_two_short_calls_on_one_line_are_reported_in_order():
    code = ".param a = gauss(x, y) b = agauss(x, y z)"
    short = sim_mc_frozen_stat.short_stat_calls(code)
    assert [(call.ordinal, call.function, call.args, call.owner) for call in short] == [
        (0, "gauss", 2, "a"),
        (1, "agauss", 2, "b"),
    ]


def test_the_owner_is_the_nearest_assignment_the_call_is_the_value_of():
    code = ".param mc_x = 2 * gauss(p_norm, 0.0235  n) c = 3"
    (call,) = sim_mc_frozen_stat.short_stat_calls(code)
    assert call.owner == "mc_x"


def test_the_owner_is_spelled_as_written():
    (call,) = sim_mc_frozen_stat.short_stat_calls(
        ".param mc_sg13g2_lv_pmos_muew     ='gauss(sg13g2_lv_pmos_muew_norm,"
        "     0.0235  num_sigmas)'"
    )
    assert call.owner == "mc_sg13g2_lv_pmos_muew"


def test_a_call_no_assignment_holds_has_no_owner():
    (call,) = sim_mc_frozen_stat.short_stat_calls("gauss(p_norm, 0.0235  n) + 1")
    assert call.owner is None


# --------------------------------------------------------------------------- #
# The diagnostic
# --------------------------------------------------------------------------- #


def _call(path="/pdk/variant/libs.tech/ngspice/models/stat.lib", line=63):
    return sim_mc_frozen_stat.StatCall(path, line, "mc_pm", "gauss", 2)


def _warning(calls, pdk_root=None, repo_root=None):
    return sim_mc_frozen_stat.diagnostic(calls, pdk_root=pdk_root, repo_root=repo_root)


def test_no_calls_make_no_diagnostic():
    assert _warning(()) is None


def test_the_diagnostic_is_one_warning_naming_every_call():
    diag = _warning((_call(), _call("/repo/models/stat.lib", 7)), "/pdk", "/repo")
    assert diag["code"] == CODE
    assert diag["severity"] == "warning"
    assert diag["calls"] == [
        {
            "file": "$PDK_ROOT/variant/libs.tech/ngspice/models/stat.lib",
            "line": 63,
            "param": "mc_pm",
            "function": "gauss",
            "args": 2,
        },
        {
            "file": "models/stat.lib",
            "line": 7,
            "param": "mc_pm",
            "function": "gauss",
            "args": 2,
        },
    ]
    message = diag["message"]
    assert "2 statistical parameter calls" in message
    assert "stat.lib:63" in message and "mc_pm" in message
    assert "stat.lib:7" in message
    assert "fewer than three arguments" in message


def test_one_call_reads_in_the_singular():
    assert "1 statistical parameter call " in _warning((_call(),))["message"]


def test_code_is_a_selectable_diagnostic_code():
    assert CODE in sim.DIAGNOSTIC_CODES
    assert sim_mc_frozen_stat.FROZEN_STAT_CODE == CODE


@pytest.mark.parametrize(
    "path, pdk_root, expected",
    [
        ("/pdk/variant/libs.tech/x.lib", "/pdk", "$PDK_ROOT/variant/libs.tech/x.lib"),
        # Outside every root: the basename, never the host directory.
        ("/home/someone/pdks/x.lib", None, "x.lib"),
        ("/home/someone/pdks/x.lib", "/pdk", "x.lib"),
    ],
)
def test_file_names_no_host_directory_outside_a_checkout(path, pdk_root, expected):
    reference = sim_mc_frozen_stat.reference(path, pdk_root=pdk_root, repo_root=None)
    assert reference == expected
    assert not os.path.isabs(reference)


def test_file_is_checkout_relative_inside_the_checkout(tmp_path):
    reference = sim_mc_frozen_stat.reference(
        str(tmp_path / "models" / "stat.lib"), pdk_root=None, repo_root=str(tmp_path)
    )
    assert reference == "models/stat.lib"


def test_nothing_in_the_diagnostic_names_a_host_directory():
    diag = _warning((_call("/home/someone/pdks/stat.lib", 4),))
    assert diag["calls"][0]["file"] == "stat.lib"
    assert "/home" not in diag["message"]
    assert not any(os.path.isabs(str(value)) for value in diag["calls"][0].values())


def test_the_message_names_a_bounded_number_of_calls():
    calls = tuple(_call(line=index) for index in range(1, 9))
    diag = _warning(calls)
    assert len(diag["calls"]) == 8
    assert "8 statistical parameter calls" in diag["message"]
    assert "stat.lib:5" in diag["message"]
    assert "stat.lib:6" not in diag["message"]
    assert "3 more" in diag["message"]


def test_a_call_without_an_owner_still_names_file_and_line():
    call = sim_mc_frozen_stat.StatCall("/pdk/stat.lib", 4, None, "agauss", 1)
    diag = _warning((call,), pdk_root="/pdk")
    assert diag["calls"] == [
        {
            "file": "$PDK_ROOT/stat.lib",
            "line": 4,
            "param": None,
            "function": "agauss",
            "args": 1,
        }
    ]
    assert "$PDK_ROOT/stat.lib:4" in diag["message"]
