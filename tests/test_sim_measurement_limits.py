"""``measurements[].limits`` is validated before any corner runs (issues
#10228 and #10355).

A string bound used to reach ``_evaluate_limits`` unvalidated and crash the
sweep with a ``TypeError`` traceback *after* the grid had been simulated; a
boolean bound was compared as ``0``/``1`` and graded. ``--dry-run`` reported
both as ``status: "valid"``. ``sim_measurement_limits.validate``, which the
measurement-form validator calls first, now refuses them at request
validation. A ``NaN``/``Infinity`` bound passed that same type check, and
``NaN`` graded every value ``pass``; the validator now requires a finite
number, as does ``sim._validate_plausible_range`` for the plausibility
bounds. Lives in its own file because the file-size ratchet caps
``tests/test_sim.py`` at its current size, so it cannot grow.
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

#: Strings and lists break comparison, booleans grade as integers, and a
#: null bound would silently skip its comparison.
_BAD_BOUNDS = ["2", "3u", True, False, [2], None]

#: Bound values a request may declare. An int or float is left exactly as
#: written, and a supply-relative object
#: (#3918) is shape-checked by ``sim_supply_relative`` once supplies are known.
_GOOD_BOUNDS = [2, 2.5, -1, 0, 1e-9, {"frac_of": "vdd", "fraction": 0.5}]

#: ``limits`` values that are not an object at all.
_NON_OBJECT_LIMITS = ["max 2", 2, 0.5, True, [1, 2], None]

#: The ``json`` loader accepts ``NaN``/``Infinity``/``-Infinity`` bare and
#: they pass ``is_number``, but every comparison against ``nan`` is false, so
#: a ``nan`` bound graded every value ``pass`` (issue #10355). The last is an
#: integer too large for a ``float``, which the finite guard refuses too.
_NON_FINITE_BOUNDS = [float("nan"), float("inf"), float("-inf"), 10**400]
_NON_FINITE_IDS = ["nan", "inf", "-inf", "huge-int"]

#: The three places a measurement is declared, and the name its error carries.
_DECLARATIONS = [("scalar", "vout"), ("step-local", "vout"), ("top-level", "twice")]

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


def _request(tmp_path, measurements, *, stepped=False, top_level=(), **extra):
    """A request whose measurements are ``measurements``, on the scalar
    (``analysis``) or the ``analysis_steps[]`` path, plus a stepped request's
    top-level ``measurements`` and any ``extra`` fields (``options``,
    ``corners``)."""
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
    if top_level:
        request["measurements"] = list(top_level)
    return _write_request(tmp_path, {**request, **extra})


def _declared_request(tmp_path, spec, where):
    """A request declaring ``spec`` ``where``: a scalar request's
    ``measurements[]``, a step's own ``analysis_steps[].measurements[]``, or a
    steps request's top-level ``measurements[]`` (a derived expression)."""
    if where == "top-level":
        derived = {"name": "twice", "expr": "tran1.vout * 2", "limits": spec["limits"]}
        step = [{"name": "vout", "expr": "v(out)"}]
        return _request(tmp_path, step, stepped=True, top_level=[derived])
    return _request(tmp_path, [spec], stepped=where == "step-local")


def _refuse_dispatch(monkeypatch):
    """No engine runs and no corner is dispatched: both would mean the
    refusal came too late."""

    def unexpected(*args, **kwargs):
        pytest.fail("a corner was dispatched")

    monkeypatch.setattr(sim, "_run_corner", unexpected)
    _stub_subprocess_run(monkeypatch)


def _refuse_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON literal {token}")


def _dry_run_envelope(capsys, path: str) -> str:
    """The error ``message`` of an in-process ``klt sim --dry-run`` that
    exited 1 with an envelope a strict RFC 8259 parser accepts."""
    assert main(["sim", path, "--dry-run", "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    envelope = json.loads(captured.err, parse_constant=_refuse_constant)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "sim"
    return envelope["error"]["message"]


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
        {},
        {"exclusive_max": False},
        {"maximum": 1.8, "minimum": 1.6},
    ],
)
def test_limits_without_numeric_bounds_stay_accepted(limits):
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


@pytest.mark.parametrize("stepped", [False, True], ids=["scalar", "steps"])
@pytest.mark.parametrize(
    ("limits", "refusals"),
    [
        (None, ["'limits' must be an object", "(got None)"]),
        ({"min": None}, ["limits.min must be a number (got None)"]),
        ({"max": None}, ["limits.max must be a number (got None)"]),
        ({"max": "2"}, ["limits.max must be a number (got '2')"]),
        ({"max": "3u"}, ["limits.max must be a number (got '3u')"]),
        ({"max": True}, ["limits.max must be a number (got True)"]),
        ({"min": False}, ["limits.min must be a number (got False)"]),
        ("max 2", ["'limits' must be an object", "(got 'max 2')"]),
    ],
)
def test_cli_dry_run_exits_1_with_the_error_envelope(
    tmp_path, capsys, limits, refusals, stepped
):
    """The string bound is the one that used to pass ``--dry-run`` and then
    crash after the run with a bare traceback."""
    path = _request(tmp_path, [_spec(limits)], stepped=stepped)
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
# Non-finite bounds (issue #10355)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("bound", _NON_FINITE_BOUNDS, ids=_NON_FINITE_IDS)
def test_non_finite_bound_is_refused_naming_field_and_value(key, bound):
    with pytest.raises(sim.SimError) as excinfo:
        sim._validate_measurement_forms([_spec({key: bound})])
    message = str(excinfo.value)
    assert f"measurement 'vout': limits.{key} must be a finite number" in message
    assert repr(bound) in message


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry-run"])
@pytest.mark.parametrize(("where", "name"), _DECLARATIONS)
@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("bound", _NON_FINITE_BOUNDS, ids=_NON_FINITE_IDS)
def test_non_finite_bound_is_refused_before_any_corner_runs(
    tmp_path, monkeypatch, where, name, key, bound, dry_run
):
    """Every declaration site reaches ``sim_measurement_limits.validate``
    first, so the refusal precedes dispatch on a normal run and a dry-run."""
    _refuse_dispatch(monkeypatch)
    path = _declared_request(tmp_path, _spec({key: bound}), where)
    with pytest.raises(
        sim.SimError,
        match=rf"measurement '{name}': limits\.{key} must be a finite number",
    ):
        sim.run_sim(str(path), backend="local", dry_run=dry_run)


@pytest.mark.parametrize(("where", "name"), _DECLARATIONS)
@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("bound", _NON_FINITE_BOUNDS, ids=_NON_FINITE_IDS)
def test_cli_dry_run_non_finite_bound_exits_1_with_a_strict_json_envelope(
    tmp_path, capsys, where, name, key, bound
):
    """The report used to echo the bare ``NaN``/``Infinity`` tokens, which a
    strict parser rejects; the refusal itself must be strictly parseable."""
    path = _declared_request(tmp_path, _spec({key: bound}), where)
    message = _dry_run_envelope(capsys, str(path))
    assert f"measurement '{name}': limits.{key} must be a finite number" in message
    assert repr(bound) in message


# --------------------------------------------------------------------------- #
# Plausibility bounds (issue #10355): `measurements[].plausible_range` and
# `options.node_voltage_bounds` share `sim._validate_plausible_range`, which
# needs the same finite rule -- a `nan` bound never fires. Here, not in
# `tests/test_sim.py`, for the same ratchet reason as the limits cases.
# --------------------------------------------------------------------------- #

_PLAUSIBILITY_FIELDS = [
    "request.measurements['vout'].plausible_range",
    "request.options.node_voltage_bounds",
]


def _plausibility_request(tmp_path, field, bounds):
    """A scalar request declaring ``bounds`` as ``field``."""
    measurement = {**_MEASUREMENT, "unit": "V"}
    if field == _PLAUSIBILITY_FIELDS[0]:
        measurement["plausible_range"] = bounds
        return _request(tmp_path, [measurement])
    return _request(tmp_path, [measurement], options={"node_voltage_bounds": bounds})


@pytest.mark.parametrize("field", _PLAUSIBILITY_FIELDS)
@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("bound", _NON_FINITE_BOUNDS, ids=_NON_FINITE_IDS)
def test_non_finite_plausibility_bound_is_refused_naming_field_and_value(
    field, key, bound
):
    with pytest.raises(sim.SimError) as excinfo:
        sim._validate_plausible_range({key: bound}, field)
    assert f"{field}.{key} must be finite (got {bound!r})" in str(excinfo.value)


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry-run"])
@pytest.mark.parametrize("field", _PLAUSIBILITY_FIELDS)
@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("bound", _NON_FINITE_BOUNDS, ids=_NON_FINITE_IDS)
def test_non_finite_plausibility_bound_is_refused_before_any_corner_runs(
    tmp_path, monkeypatch, field, key, bound, dry_run
):
    _refuse_dispatch(monkeypatch)
    path = _plausibility_request(tmp_path, field, {key: bound})
    with pytest.raises(
        sim.SimError, match=rf"{re.escape(field)}\.{key} must be finite"
    ):
        sim.run_sim(str(path), backend="local", dry_run=dry_run)


@pytest.mark.parametrize("field", _PLAUSIBILITY_FIELDS)
@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("bound", _NON_FINITE_BOUNDS, ids=_NON_FINITE_IDS)
def test_cli_dry_run_non_finite_plausibility_bound_exits_1_with_a_strict_json_envelope(
    tmp_path, capsys, field, key, bound
):
    path = _plausibility_request(tmp_path, field, {key: bound})
    message = _dry_run_envelope(capsys, str(path))
    assert f"{field}.{key} must be finite (got {bound!r})" in message


# --------------------------------------------------------------------------- #
# Valid bounds are unchanged
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "limits",
    [
        {"min": 0, "max": 1.05},
        {"min": 0.45, "max": 2.5},
        {"min": {"frac_of": "vdd", "fraction": 0.5}, "max": 1.05},
    ],
)
def test_valid_bound_leaves_dry_run_output_byte_identical(tmp_path, capsys, limits):
    """Finite int/float and supply-relative bounds: the ``--dry-run`` output
    is byte-identical to that of the same request without ``limits``, it
    exits 0 and a strict parser accepts it."""

    def dry_run(path) -> str:
        assert main(["sim", str(path), "--dry-run", "--format", "json"]) == 0
        out = capsys.readouterr().out
        assert json.loads(out, parse_constant=_refuse_constant)["status"] == "valid"
        return out

    corners = {"supply_v": {"vdd": [1.8]}}
    plain = _request(tmp_path, [_spec(_ABSENT)], corners=corners)
    bounded = _request(tmp_path, [{**_spec(limits), "unit": "V"}], corners=corners)
    assert dry_run(plain) == dry_run(bounded)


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
