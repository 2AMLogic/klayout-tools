"""The ``mc_frozen_stat_param`` report-level warning (issue #9655).

ngspice accepts a two-argument ``gauss(nom, a)`` / ``agauss(nom, a)`` and
returns the nominal value for every sample; only the three-argument form
randomises. A PDK ``*_stat`` card that drops the comma before its third
argument -- ``'gauss(p_norm, 0.0235  num_sigmas)'`` -- therefore parses as the
two-argument form, and a ``monte_carlo`` sweep over it completes, grades
``pass`` and reports a sigma that leaves the parameter's contribution out,
with nothing in the report saying so. These tests cover the static check that
names the call before any corner is dispatched: pure text cases (no engine),
the library walk, the diagnostic, the ``run_sim`` wiring (stubbed engine), and
one real-engine run that pins the premise the check rests on.

Every library here is synthetic and written under ``tmp_path`` -- CI has no
PDK. The shape (a corner file whose ``.lib <name>_stat`` section
``.include``s a ``.param <mc_name> = 'gauss(<name>_norm, <dev>, num_sigmas)'``
file, plus a model file whose ``.subckt`` bodies carry per-instance
``agauss(...)`` calls) is the one IHP-Open-PDK's
``libs.tech/ngspice/models/cornerMOSlv.lib`` has.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_mc_frozen_stat, sim_mismatch_declarations
from klayout_tools.sim_model_paths import resolve_lib_ref
from test_sim import _write_request

CODE = "mc_frozen_stat_param"

# Line 4 is the released open PDK's own malformed shape: the comma before the
# third argument is missing, so the call has two top-level arguments. Line 6
# is the same slip in an `agauss`. Line 5 is the well-formed sibling.
STAT_LIB = """\
* synthetic statistical library (the shape of an sg13g2 *_stat file)
.param num_sigmas=1
.param p_norm=1.0520
.param mc_pm = 'gauss(p_norm,     0.0235  num_sigmas)'
.param mc_pw = 'gauss(p_norm,     0.0235, num_sigmas)'
.param mc_am = 'agauss(p_norm,    0.0235  num_sigmas)'
"""

WELL_FORMED_STAT = STAT_LIB.replace("0.0235  num_sigmas)'", "0.0235, num_sigmas)'")

MODEL_LIB = """\
* synthetic model file: per-instance mismatch calls, all well-formed
.subckt dev d g s b
+ w='agauss(w, sig_dw, (mm_ok != 1 ? 0 : 1))'
+ l='agauss(l, sig_dl, (mm_ok != 1 ? 0 : 1))'
M1 d g s b nmos w=w l=l
.ends dev
"""

CORNER_LIB = """\
.lib typ_stat
  .include stat.lib
  .include model.lib
.endl typ_stat

.lib typ
  .include model.lib
.endl typ
"""

BODY = "Vpm m 0 {mc_pm}\nVpw w 0 {mc_pw}\n"

MC = {"n": 4, "seed": 1, "vary": "process"}


def _tree(tmp_path, stat=STAT_LIB, model=MODEL_LIB, corner=CORNER_LIB) -> Path:
    """A synthetic model tree; returns its ``corner.lib``."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "stat.lib").write_text(stat)
    (tmp_path / "model.lib").write_text(model)
    (tmp_path / "body.spice").write_text(BODY)
    lib = tmp_path / "corner.lib"
    lib.write_text(corner)
    return lib


def _scan(tmp_path, process=("typ_stat",)):
    points = sim.expand_corners({"process": list(process)}, [])
    _points, lib_ref, resolve = sim_mismatch_declarations.gate_context(
        {"lib": "corner.lib"}, str(tmp_path), points, resolve_lib_ref
    )
    return sim_mc_frozen_stat.scan(points, lib_ref, resolve)


def _rows(calls):
    return [
        (os.path.basename(c.path), c.line, c.param, c.function, c.args) for c in calls
    ]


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
# The library walk: file, exact physical line, active regions only
# --------------------------------------------------------------------------- #


def test_scan_reports_each_short_call_with_its_file_line_and_param(tmp_path):
    _tree(tmp_path)
    assert _rows(_scan(tmp_path)) == [
        ("stat.lib", 4, "mc_pm", "gauss", 2),
        ("stat.lib", 6, "mc_am", "agauss", 2),
    ]


def test_scan_reads_only_the_selected_sections(tmp_path):
    _tree(tmp_path)
    # `typ` pulls in the model file only, whose calls are all well-formed.
    assert _scan(tmp_path, process=("typ",)) == ()


def test_scan_follows_a_nested_lib_card_and_an_include(tmp_path):
    (tmp_path / "inner.lib").write_text(".lib deep\n.include stat2.lib\n.endl deep\n")
    (tmp_path / "stat2.lib").write_text(
        ".param mc_deep = 'gauss(p_norm, 0.0235  num_sigmas)'\n"
    )
    (tmp_path / "outer.lib").write_text(".include inner.lib\n.lib inner.lib deep\n")
    (tmp_path / "corner.lib").write_text(
        ".lib typ_stat\n.include outer.lib\n.endl typ_stat\n"
    )
    # The top-level `.include inner.lib` reads only content outside its
    # `.lib deep ... .endl` block; the `.lib inner.lib deep` card selects it.
    assert _rows(_scan(tmp_path)) == [("stat2.lib", 1, "mc_deep", "gauss", 2)]


def test_a_call_reached_through_two_selected_sections_is_reported_once(tmp_path):
    corner = CORNER_LIB + "\n.lib typ_stat2\n  .include stat.lib\n.endl typ_stat2\n"
    _tree(tmp_path, corner=corner)
    assert len(_scan(tmp_path, process=("typ_stat", "typ_stat2"))) == 2


def test_scan_ignores_comment_lines_and_trailing_comments(tmp_path):
    stat = (
        "* .param commented = 'gauss(p_norm, 0.0235  num_sigmas)'\n"
        ".param a = 1 $ gauss(p_norm, 0.0235  num_sigmas)\n"
        ".param b = 2 ; gauss(p_norm, 0.0235  num_sigmas)\n"
        ".param c = 3 // gauss(p_norm, 0.0235  num_sigmas)\n"
    )
    _tree(tmp_path, stat=stat)
    assert _scan(tmp_path) == ()


def test_a_call_on_a_continuation_line_names_that_line(tmp_path):
    stat = ".param num_sigmas=1\n.param mc_x =\n+ 'gauss(p_norm, 0.0235  num_sigmas)'\n"
    _tree(tmp_path, stat=stat)
    assert _rows(_scan(tmp_path)) == [("stat.lib", 3, "mc_x", "gauss", 2)]


def test_arguments_are_counted_over_the_folded_logical_line(tmp_path):
    """A call split by a `+` continuation is one call: the comma on the next
    line still separates arguments."""
    _tree(tmp_path, stat=".param mc_x = gauss(p_norm,\n+ 0.0235, num_sigmas)\n")
    assert _scan(tmp_path) == ()

    _tree(tmp_path, stat=".param mc_y = gauss(p_norm,\n+ 0.0235  num_sigmas)\n")
    assert _rows(_scan(tmp_path)) == [("stat.lib", 1, "mc_y", "gauss", 2)]


def test_a_comment_dropped_inside_a_continuation_run_does_not_shift_the_line(
    tmp_path,
):
    stat = (
        ".param mc_x =\n"
        "* gauss(a, b) sits on a comment line the fold drops\n"
        "+ 'agauss(p_norm, 0.0235  num_sigmas)'\n"
    )
    _tree(tmp_path, stat=stat)
    assert _rows(_scan(tmp_path)) == [("stat.lib", 3, "mc_x", "agauss", 2)]


def test_a_subcircuit_body_continuation_call_is_reported_at_its_line(tmp_path):
    model = (
        ".subckt dev d g s b\n"
        "+ w='agauss(w, sig_dw, (mm_ok != 1 ? 0 : 1))'\n"
        "+ l='agauss(l, sig_dl  (mm_ok != 1 ? 0 : 1))'\n"
        "M1 d g s b nmos w=w l=l\n"
        ".ends dev\n"
    )
    _tree(tmp_path, stat=".param num_sigmas=1\n", model=model)
    assert _rows(_scan(tmp_path)) == [("model.lib", 3, "l", "agauss", 2)]


def test_an_unreadable_library_contributes_nothing_and_never_raises(tmp_path):
    points = sim.expand_corners({"process": ["typ_stat"]}, [])
    assert sim_mc_frozen_stat.scan(points, "corner.lib", lambda ref: None) == ()
    missing = str(tmp_path / "nope.lib")
    assert sim_mc_frozen_stat.scan(points, missing, lambda ref: ref) == ()


def test_no_process_axis_reads_nothing(tmp_path):
    _tree(tmp_path)
    assert _scan(tmp_path, process=()) == ()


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


# --------------------------------------------------------------------------- #
# Through the real pipeline (stubbed engine)
# --------------------------------------------------------------------------- #


def _mc_request(tmp_path, monte_carlo=MC, stat=STAT_LIB, **extra):
    _tree(tmp_path, stat=stat)
    spec = {
        "netlist": "body.spice",
        "models": {"lib": "corner.lib"},
        "corners": {"process": ["typ_stat"]},
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [{"name": "vpm", "spice": ".meas tran vpm FIND v(m) AT=1u"}],
        **extra,
    }
    if monte_carlo is not None:
        spec["monte_carlo"] = monte_carlo
    return str(_write_request(tmp_path, spec))


def _run(tmp_path, monkeypatch, **request):
    _stub_subprocess_run(
        monkeypatch,
        log_text=(
            "  Measurements for Transient Analysis\n\n"
            "vpm                =  1.05200e+00\n"
        ),
    )
    return sim.run_sim(_mc_request(tmp_path, **request))


def _codes(report):
    top = [d["code"] for d in report.get("diagnostics") or []]
    per_corner = [d["code"] for c in report["corners"] for d in c["diagnostics"]]
    return top + per_corner


def _warning_in(report):
    return [d for d in report.get("diagnostics") or [] if d["code"] == CODE]


def _named(report):
    return [c["param"] for d in _warning_in(report) for c in d["calls"]]


_STUBBED = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


@_STUBBED
def test_run_sim_warns_once_naming_the_frozen_call(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch)

    assert _codes(report).count(CODE) == 1
    (warning,) = _warning_in(report)
    assert warning["severity"] == "warning"
    assert [(c["line"], c["param"]) for c in warning["calls"]] == [
        (4, "mc_pm"),
        (6, "mc_am"),
    ]
    assert warning["calls"][0]["file"] == "stat.lib"


@_STUBBED
def test_run_sim_is_silent_on_a_well_formed_library(tmp_path, monkeypatch):
    assert WELL_FORMED_STAT != STAT_LIB
    report = _run(tmp_path, monkeypatch, stat=WELL_FORMED_STAT)

    assert _codes(report).count(CODE) == 0
    assert CODE not in [d["code"] for d in report.get("diagnostics") or []]


@_STUBBED
def test_no_warning_without_a_monte_carlo_block(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, monte_carlo=None)

    assert len(report["corners"]) == 1
    assert CODE not in _codes(report)


@_STUBBED
def test_the_warning_never_sits_on_a_corner_and_names_only_the_library(
    tmp_path, monkeypatch
):
    """The request netlist's own cards are not a model library: not scanned."""
    (tmp_path / "body.spice").write_text(
        BODY + ".param mc_own = 'gauss(p_norm, 0.0235  num_sigmas)'\n"
    )
    report = _run(tmp_path, monkeypatch)

    assert _named(report) == ["mc_pm", "mc_am"]
    assert all(
        CODE not in [d["code"] for d in c["diagnostics"]] for c in report["corners"]
    )


@_STUBBED
def test_the_warning_leaves_the_verdict_untouched(tmp_path, monkeypatch):
    clean = _run(tmp_path / "clean", monkeypatch, stat=WELL_FORMED_STAT)
    frozen = _run(tmp_path / "frozen", monkeypatch)

    assert _warning_in(clean) == []
    assert len(_warning_in(frozen)) == 1
    assert frozen["status"] == clean["status"] == "pass"
    assert frozen["metrics"] == clean["metrics"]


@_STUBBED
def test_naming_the_code_in_fail_on_diagnostic_is_accepted(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, options={"fail_on_diagnostic": [CODE]})

    assert _codes(report).count(CODE) == 1


@_STUBBED
def test_dry_run_carries_the_warning_too(tmp_path, monkeypatch):
    _stub_subprocess_run(monkeypatch)
    report = sim.run_sim(_mc_request(tmp_path), dry_run=True)

    assert report["dry_run"] is True and report["status"] == "valid"
    assert [d["code"] for d in report["diagnostics"]] == [CODE]


@_STUBBED
def test_a_well_formed_dry_run_still_has_no_diagnostics(tmp_path, monkeypatch):
    _stub_subprocess_run(monkeypatch)
    report = sim.run_sim(_mc_request(tmp_path, stat=WELL_FORMED_STAT), dry_run=True)

    assert "diagnostics" not in report


# --------------------------------------------------------------------------- #
# Against a real engine: the premise the check rests on
# --------------------------------------------------------------------------- #


@_SKIP_NO_NGSPICE
def test_a_real_engine_draws_the_named_parameter_constant(tmp_path):
    """Same deck, same seeds, one comma apart: the short call is the nominal
    value in every sample (``stddev`` exactly ``0``) while its well-formed
    sibling spreads -- and the run still grades ``pass``."""
    measurements = [
        {"name": "vpm", "spice": ".meas tran vpm FIND v(m) AT=1u"},
        {"name": "vpw", "spice": ".meas tran vpw FIND v(w) AT=1u"},
    ]
    _tree(tmp_path)
    spec = {
        "netlist": "body.spice",
        "models": {"lib": "corner.lib"},
        "corners": {"process": ["typ_stat"]},
        "monte_carlo": MC,
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": measurements,
    }

    report = sim.run_sim(str(_write_request(tmp_path, spec)))

    by_name = {entry["name"]: entry for entry in report["measurements"]}
    assert by_name["vpm"]["monte_carlo"]["stddev"] == 0
    assert by_name["vpm"]["monte_carlo"]["mean"] == pytest.approx(1.0520, abs=1e-9)
    assert by_name["vpw"]["monte_carlo"]["stddev"] > 1e-4
    assert report["status"] == "pass"
    assert _named(report) == ["mc_pm", "mc_am"]
