"""The ``mc_frozen_stat_param`` report-level warning (issue #9655).

ngspice accepts a two-argument ``gauss(nom, a)`` / ``agauss(nom, a)`` and
returns the nominal value for every sample; only the three-argument form
randomises. A PDK ``*_stat`` card that drops the comma before its third
argument -- ``'gauss(p_norm, 0.0235  num_sigmas)'`` -- therefore parses as the
two-argument form, and a ``monte_carlo`` sweep over it completes, grades
``pass`` and reports a sigma that leaves the parameter's contribution out,
with nothing in the report saying so. These tests cover the static check that
names the call before any corner is dispatched: the library walk, the
``run_sim`` wiring (stubbed engine), and one real-engine run that pins the
premise the check rests on. The pure-unit cases (short-call detection on one
logical line, and the diagnostic's rendering) live in
``test_sim_mc_frozen_stat_unit.py``.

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

from helpers.pdk_install_fixtures import make_install as _make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.subprocess_fakes import _stub_subprocess_run
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import pdk, sim, sim_mc_frozen_stat, sim_mismatch_declarations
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
    _points, lib_ref, resolve, _param_file = sim_mismatch_declarations.gate_context(
        {"lib": "corner.lib"}, str(tmp_path), points, resolve_lib_ref
    )
    return sim_mc_frozen_stat.scan(points, lib_ref, resolve)


def _rows(calls):
    return [
        (os.path.basename(c.path), c.line, c.param, c.function, c.args) for c in calls
    ]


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
# PDK discovery does not grow with monte_carlo.n (issue #10187)
# --------------------------------------------------------------------------- #


def _sampled_points(samples, sections):
    """``samples`` Monte Carlo points per process bundle drawing ``sections``."""
    bundle = {"name": "mos", "sections": sections}
    (point,) = sim.expand_corners({"process": [bundle]}, [])
    return sim._expand_monte_carlo(
        [point], {"n": samples, "seed": 1, "vary": "mismatch"}
    )[0]


@pytest.mark.parametrize("samples", [1, 4, 40])
def test_library_sections_resolves_each_distinct_ref_once(samples):
    points = _sampled_points(
        samples,
        [
            {"lib": "corner.lib", "section": "typ_stat"},
            {"lib": "corner.lib", "section": "typ"},
            {"lib": "other.lib", "section": "fast_typ_stat"},
        ],
    )
    resolved: list[str] = []

    pairs = sim_mismatch_declarations.library_sections(
        points, "corner.lib", lambda ref: resolved.append(ref) or ref
    )

    assert pairs == [
        ("corner.lib", "typ_stat"),
        ("corner.lib", "typ"),
        ("other.lib", "fast_typ_stat"),
    ]
    assert resolved == ["corner.lib", "other.lib"]


@_STUBBED
@pytest.mark.usefixtures("pdk_isolation")
def test_pdk_discovery_stays_constant_as_the_sample_count_grows(tmp_path, monkeypatch):
    """Resolving the PDK for one request costs the same at 1 sample as at 40:
    the library walk resolves each declared ref once, and the resolver's PDK
    branch re-runs discovery on every call. The dry run still plans one unit
    per sample and carries the same warning."""
    variant_dir = _make_install(tmp_path / "install", "sg13g2")
    models_dir = variant_dir / "libs.tech" / "ngspice"
    (models_dir / "stat.lib").write_text(STAT_LIB)
    (models_dir / "model.lib").write_text(MODEL_LIB)
    (models_dir / "corner.lib").write_text(CORNER_LIB)
    (tmp_path / "body.spice").write_text(BODY)
    calls: list[tuple] = []
    original = pdk.find_pdk

    def counting(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(pdk, "find_pdk", counting)

    def dry_run(samples):
        calls.clear()
        spec = {
            "netlist": "body.spice",
            "models": {
                "pdk": "sg13g2",
                "pdk_root": str(tmp_path / "install"),
                "lib": "libs.tech/ngspice/corner.lib",
            },
            "corners": {"process": ["typ_stat"]},
            "monte_carlo": {"n": samples, "seed": 1, "vary": "mismatch"},
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [
                {"name": "vpm", "spice": ".meas tran vpm FIND v(m) AT=1u"}
            ],
        }
        report = sim.run_sim(str(_write_request(tmp_path, spec)), dry_run=True)

        assert report["unit_count"] == samples
        assert [d["code"] for d in report["diagnostics"]] == [CODE]
        return len(calls)

    counts = {samples: dry_run(samples) for samples in (1, 4, 40)}

    assert len(set(counts.values())) == 1, counts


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
