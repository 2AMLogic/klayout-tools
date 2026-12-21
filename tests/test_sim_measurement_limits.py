"""``measurements[].limits`` is type-checked before any corner runs (issue #10228).

A string bound used to reach ``_evaluate_limits`` unvalidated and crash the
sweep with a ``TypeError`` traceback *after* the grid had been simulated; a
boolean bound was compared as ``0``/``1`` and graded. ``--dry-run`` reported
both as ``status: "valid"``. ``sim_measurement_limits.validate``, which the
measurement-form validator calls first, now refuses them at request
validation. Lives in its own file because ``tests/test_sim.py`` sits at its
file-size-ratchet ceiling and cannot grow.
"""

from __future__ import annotations

import json
import re

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim, sim_derive, sim_forms
from klayout_tools.cli import main
from test_sim import _write_body, _write_request

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_ABSENT = object()

#: Bound values no ``_evaluate_limits`` comparison can honour: the strings
#: raise there (after the simulation), and Python compares the booleans as
#: ``0``/``1``.
_BAD_BOUNDS = ["2", "3u", True, False, [2]]

#: Bound values a request may declare. An int or float is left exactly as
#: written, ``null`` is an undeclared bound, and a supply-relative object
#: (#3918) is shape-checked by ``sim_supply_relative`` once supplies are known.
_GOOD_BOUNDS = [2, 2.5, -1, 0, 1e-9, None, {"frac_of": "vdd", "fraction": 0.5}]

#: ``limits`` values that are not an object at all.
_NON_OBJECT_LIMITS = ["max 2", 2, 0.5, True, [1, 2]]

#: A minimal body per form. The limits check runs before any form-body
#: validator, so these only have to be non-``None``.
_BODY = {form: {"placeholder": 1} for form in sim_forms.FORMS}
_BODY["spice"] = ".meas tran x find v(a) at=1e-9"
_BODY["expr"] = "v(a)"

_MEASUREMENT = {
    "name": "vout",
    "unit": "V",
    "spice": ".meas tran vout FIND v(out) AT=1u",
}


def _spec(limits, **fields):
    spec = {**_MEASUREMENT, **fields}
    if limits is not _ABSENT:
        spec["limits"] = limits
    return spec


def _request(tmp_path, measurements, *, stepped=False):
    """A request whose measurements are ``measurements``, on the scalar
    (``analysis``) or the ``analysis_steps[]`` path."""
    _write_body(tmp_path)
    scope = {"measurements": measurements}
    if stepped:
        request = {
            "netlist": "body.spice",
            "analysis_steps": [
                {
                    "name": "tran1",
                    "analysis": {"kind": "tran", "args": "1n 1u"},
                    **scope,
                }
            ],
        }
    else:
        request = {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            **scope,
        }
    return _write_request(tmp_path, request)


def _refuse_dispatch(monkeypatch):
    """No engine runs and no corner is dispatched: both would mean the
    refusal came too late."""

    def unexpected(*args, **kwargs):
        pytest.fail("a corner was dispatched")

    monkeypatch.setattr(sim, "_run_corner", unexpected)
    _stub_subprocess_run(monkeypatch)


# --------------------------------------------------------------------------- #
# Request validation (`_validate_measurement_forms`)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("bound", _BAD_BOUNDS)
def test_non_numeric_bound_is_refused_naming_field_and_value(key, bound):
    with pytest.raises(sim.SimError) as excinfo:
        sim._validate_measurement_forms([_spec({key: bound})])
    message = str(excinfo.value)
    assert f"measurement 'vout': limits.{key} must be a number" in message
    assert repr(bound) in message


@pytest.mark.parametrize("limits", _NON_OBJECT_LIMITS)
def test_non_object_limits_is_refused_naming_field_and_value(limits):
    with pytest.raises(sim.SimError) as excinfo:
        sim._validate_measurement_forms([_spec(limits)])
    message = str(excinfo.value)
    assert "measurement 'vout': 'limits' must be an object" in message
    assert repr(limits) in message


@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("bound", _GOOD_BOUNDS)
def test_declared_bound_passes_through_unchanged(key, bound):
    limits = {key: bound}
    spec = _spec(limits)
    sim._validate_measurement_forms([spec])
    assert spec["limits"] is limits
    assert spec["limits"] == {key: bound}


@pytest.mark.parametrize(
    "limits",
    [
        None,
        {},
        {"exclusive_max": False},
        {"maximum": 1.8, "minimum": 1.6},
    ],
)
def test_null_empty_and_unrecognised_limits_stay_accepted(limits):
    """``null`` is an undeclared ``limits`` (the report emits it for a
    measurement without bounds); an unrecognised key keeps its own
    ``coverage.unrecognized_limit_keys`` disclosure instead of a refusal."""
    spec = _spec(limits)
    sim._validate_measurement_forms([spec])
    assert spec["limits"] == limits


def test_absent_limits_key_stays_accepted():
    spec = _spec(_ABSENT)
    sim._validate_measurement_forms([spec])
    assert "limits" not in spec


@pytest.mark.parametrize("form", sim_forms.FORMS)
def test_every_registered_form_runs_the_limits_check(form):
    """The check precedes the per-form validators, none of which can return
    early past it -- so a form registered later cannot ship without it."""
    spec = {"name": "m", form: _BODY[form], "limits": {"max": "2"}}
    with pytest.raises(
        sim.SimError, match=r"measurement 'm': limits\.max must be a number"
    ):
        sim._validate_measurement_forms([spec])


def test_step_scoped_measurement_is_checked_by_the_single_spec_validator():
    """``analysis_steps[].measurements[]`` is validated one spec at a time."""
    spec = {"name": "vout", "expr": "v(out)", "limits": {"max": "2"}}
    with pytest.raises(
        sim.SimError, match=r"measurement 'vout': limits\.max must be a number"
    ):
        sim_derive.validate_step_form(spec, "op1")


# --------------------------------------------------------------------------- #
# Before any corner starts, on a real run and under --dry-run alike
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry-run"])
@pytest.mark.parametrize("stepped", [False, True], ids=["scalar", "steps"])
@pytest.mark.parametrize("bound", _BAD_BOUNDS)
def test_bad_bound_is_refused_before_any_corner_runs(
    tmp_path, monkeypatch, stepped, dry_run, bound
):
    _refuse_dispatch(monkeypatch)
    path = _request(tmp_path, [_spec({"max": bound})], stepped=stepped)
    with pytest.raises(
        sim.SimError, match=r"measurement 'vout': limits\.max must be a number"
    ):
        sim.run_sim(str(path), backend="local", dry_run=dry_run)


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry-run"])
@pytest.mark.parametrize("stepped", [False, True], ids=["scalar", "steps"])
def test_non_object_limits_is_refused_before_any_corner_runs(
    tmp_path, monkeypatch, stepped, dry_run
):
    _refuse_dispatch(monkeypatch)
    path = _request(tmp_path, [_spec("max 2")], stepped=stepped)
    with pytest.raises(
        sim.SimError, match=r"measurement 'vout': 'limits' must be an object"
    ):
        sim.run_sim(str(path), backend="local", dry_run=dry_run)


def test_step_request_top_level_measurement_is_refused_under_dry_run(
    tmp_path, monkeypatch
):
    """A steps request's top-level ``measurements[]`` (derived expressions)
    is a second entry point into the same validator."""
    _refuse_dispatch(monkeypatch)
    _write_body(tmp_path)
    path = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis_steps": [
                {
                    "name": "op1",
                    "analysis": {"kind": "op", "args": ""},
                    "measurements": [{"name": "vout", "expr": "v(out)"}],
                }
            ],
            "measurements": [
                {"name": "twice", "expr": "op1.vout * 2", "limits": {"min": "1"}}
            ],
        },
    )
    with pytest.raises(
        sim.SimError, match=r"measurement 'twice': limits\.min must be a number"
    ):
        sim.run_sim(str(path), backend="local", dry_run=True)


@pytest.mark.parametrize("stepped", [False, True])
@pytest.mark.parametrize("flag", ["exclusive_min", "exclusive_max"])
def test_non_boolean_exclusive_flag_is_refused_under_dry_run_before_dispatch(
    tmp_path, monkeypatch, stepped, flag
):
    """``_evaluate_limits`` reads a flag with ``is True``; the flag's boolean
    rule is ``sim_supply_relative.validate_limits``'s, which runs on the
    flattened spec (so a step's measurement is named ``<step>.<name>``).
    Guarded here on both paths beside the bound rules."""
    _refuse_dispatch(monkeypatch)
    path = _request(
        tmp_path, [_spec({"min": 0, "max": 2, flag: "true"})], stepped=stepped
    )
    name = "tran1.vout" if stepped else "vout"
    with pytest.raises(
        sim.SimError,
        match=rf"measurement '{re.escape(name)}': limits\.{flag} must be a boolean",
    ):
        sim.run_sim(str(path), backend="local", dry_run=True)


@pytest.mark.parametrize(
    ("limits", "refusals"),
    [
        ({"max": "2"}, ["limits.max must be a number (got '2')"]),
        ({"max": "3u"}, ["limits.max must be a number (got '3u')"]),
        ({"max": True}, ["limits.max must be a number (got True)"]),
        ({"min": False}, ["limits.min must be a number (got False)"]),
        ("max 2", ["'limits' must be an object", "(got 'max 2')"]),
    ],
)
def test_cli_dry_run_exits_1_with_the_error_envelope(
    tmp_path, capsys, limits, refusals
):
    """The string bound is the one that used to pass ``--dry-run`` and then
    crash after the run with a bare traceback."""
    path = _request(tmp_path, [_spec(limits)])
    assert main(["sim", str(path), "--dry-run", "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    envelope = json.loads(captured.err)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "sim"
    message = envelope["error"]["message"]
    assert f"measurement 'vout': {refusals[0]}" in message
    assert all(part in message for part in refusals[1:])


# --------------------------------------------------------------------------- #
# Valid bounds are unchanged
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("limits", "value", "status", "margin"),
    [
        ({"max": 2}, 1.7, "pass", 0.3),
        ({"min": 1, "max": 2.0}, 1.7, "pass", 0.3),
        ({"max": 1.5}, 1.7, "fail", -0.2),
        ({"min": 2}, 1.7, "fail", -0.3),
        ({"min": 1, "max": 2, "exclusive_max": True}, 2, "fail", 0),
    ],
)
def test_numeric_bounds_still_grade_as_declared(
    tmp_path, monkeypatch, limits, value, status, margin
):
    path = _request(tmp_path, [_spec(limits)])
    _stub_subprocess_run(monkeypatch, log_text=f"vout = {value}\n")
    report = sim.run_sim(str(path), backend="local")
    row = report["corners"][0]["measurements"][0]
    assert row["status"] == status
    assert row["margin"] == pytest.approx(margin)
    assert report["measurements"][0]["limits"] == limits
