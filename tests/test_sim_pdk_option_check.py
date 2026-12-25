"""`klt sim` warns when a netlist instantiates a model the resolved PDK
variant's LVS option selection does not build (issue #10314).

The check runs where a corner-grid request is prepared, so this module
covers it through `run_sim`: the `model_option_excluded` warning in the
`--dry-run` and real reports on the local and batch backends, its
`options.fail_on_diagnostic` promotion to a preflight error before any engine
or batch dispatch, and the cases where nothing is asserted. The netlist scan
is `tests/test_sim_pdk_option_scan.py`; the netlist-only entry point is
`tests/test_sim_check_models_cli.py`. Fixtures: a trimmed gf180mcuD install
whose variant D selects `poly_res=1k`, so a 2k poly resistor is excluded.
"""

from __future__ import annotations

import json

import pytest

from helpers.pdk_option_fixtures import VARIANT
from helpers.pdk_option_sim_fixtures import (
    ONE_K,
    RES_DECK,
    RUNNER,
    TWO_K,
    batch_request,
    install_fake_batch,
    request,
    store,
    warnings,
    write_body,
)
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    preflight,
)
from test_sim_save_mode import _capture_decks

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_CODE = MODEL_OPTION_EXCLUDED_CODE

# --------------------------------------------------------------------------- #
# fail_on_diagnostic: the promotion to a preflight error
# --------------------------------------------------------------------------- #


def test_preflight_returns_the_warnings_when_nothing_is_selected(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)

    warnings = preflight(write_body(tmp_path, TWO_K), info, ())

    assert [w["code"] for w in warnings] == [_CODE]


def test_preflight_fails_when_the_selected_code_is_emitted(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)

    with pytest.raises(SimError) as excinfo:
        preflight(write_body(tmp_path, TWO_K), info, (_CODE,))

    error = excinfo.value
    assert error.code == _CODE
    assert "ppolyf_u_2k_6p0" in str(error)
    assert [d["code"] for d in error.details["diagnostics"]] == [_CODE]
    assert error.details["diagnostics"][0]["instances"] == ["Xr"]


def test_a_selected_code_with_no_finding_is_a_no_op(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)

    assert preflight(write_body(tmp_path, ONE_K), info, (_CODE,)) == []


def test_another_selected_code_never_promotes_the_warning(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)

    warnings = preflight(write_body(tmp_path, TWO_K), info, ("singular_matrix",))

    assert [w["code"] for w in warnings] == [_CODE]


def test_the_code_is_selectable_and_never_a_grading_marker():
    assert _CODE in sim.DIAGNOSTIC_CODES
    assert _CODE not in sim._GRADING_MARKER_CODES
    assert sim._validate_fail_on_diagnostic([_CODE]) == (_CODE,)


# --------------------------------------------------------------------------- #
# The corner sweep: --dry-run and the real report on every backend
# --------------------------------------------------------------------------- #


def test_dry_run_report_carries_the_warning(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)

    report = sim.run_sim(str(request(tmp_path)), dry_run=True)

    assert report["status"] == "valid"
    (warning,) = warnings(report)
    assert warning["model"] == "ppolyf_u_2k_6p0"
    assert warning["instances"] == ["Xr"]


def test_dry_run_without_a_finding_has_no_warning(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)

    report = sim.run_sim(str(request(tmp_path, netlist=ONE_K)), dry_run=True)

    assert warnings(report) == []


def test_dry_run_text_prints_the_diagnostic(tmp_path, monkeypatch, capsys):
    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    exit_code = main(["sim", str(request(tmp_path)), "--dry-run"])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "diagnostic: warning model_option_excluded - " in out
    line = next(ln for ln in out.splitlines() if "model_option_excluded" in ln)
    assert "ppolyf_u_2k_6p0" in line and "poly_res=1k" in line


def test_local_run_report_carries_the_warning_at_the_top_level(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)
    _capture_decks(monkeypatch)

    report = sim.run_sim(str(request(tmp_path)))

    assert report["corners"], "the request runs; the warning never refuses it"
    (warning,) = warnings(report)
    assert warning["code"] == _CODE
    assert "ppolyf_u_2k_6p0" in warning["message"]
    # A report-level record: the corner itself is untouched.
    assert all(
        _CODE not in {d["code"] for d in c["diagnostics"]} for c in report["corners"]
    )


def test_batch_dry_run_report_carries_the_warning(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    report = sim.run_sim(str(batch_request(tmp_path)), dry_run=True)

    assert report["backend"] == "batch"
    (warning,) = warnings(report)
    assert warning["model"] == "ppolyf_u_2k_6p0"
    assert warning["evidence"] == [RUNNER, RES_DECK]


def test_batch_run_retains_the_warning_in_the_collected_report(tmp_path, monkeypatch):
    """The check runs where the request is prepared on the client, so the
    warning is in the report a batch run returns (no fleet needed)."""
    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    dispatched = install_fake_batch(monkeypatch)

    report = sim.run_sim(
        str(batch_request(tmp_path)), artifacts_dir=str(tmp_path / "artifacts")
    )

    assert dispatched and len(dispatched[0]) == 1
    (warning,) = warnings(report)
    assert warning["code"] == _CODE
    assert warning["variant"] == VARIANT


def test_batch_run_does_not_dispatch_when_the_selected_code_is_emitted(
    tmp_path, monkeypatch
):
    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    dispatched = install_fake_batch(monkeypatch)

    with pytest.raises(SimError) as excinfo:
        sim.run_sim(
            str(batch_request(tmp_path)),
            fail_on_diagnostic=[_CODE],
            artifacts_dir=str(tmp_path / "artifacts"),
        )

    assert excinfo.value.code == _CODE
    assert dispatched == []


def test_local_run_fails_before_the_engine_when_the_selected_code_is_emitted(
    tmp_path, monkeypatch
):
    store(tmp_path, monkeypatch)
    decks = _capture_decks(monkeypatch)

    with pytest.raises(SimError) as excinfo:
        sim.run_sim(str(request(tmp_path)), fail_on_diagnostic=[_CODE])

    assert excinfo.value.code == _CODE
    assert decks == []


def test_the_request_option_promotes_like_the_flag(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)
    decks = _capture_decks(monkeypatch)

    with pytest.raises(SimError) as excinfo:
        sim.run_sim(str(request(tmp_path, options={"fail_on_diagnostic": [_CODE]})))

    assert excinfo.value.code == _CODE
    assert decks == []


def test_the_promoted_request_option_still_runs_when_nothing_is_excluded(
    tmp_path, monkeypatch
):
    store(tmp_path, monkeypatch)
    _capture_decks(monkeypatch)

    report = sim.run_sim(
        str(request(tmp_path, netlist=ONE_K, options={"fail_on_diagnostic": [_CODE]}))
    )

    assert report["corners"], "the request runs to a report"
    assert warnings(report) == []


def test_cli_promoted_warning_is_an_error_envelope_with_the_diagnostic(
    tmp_path, monkeypatch, capsys
):
    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    _capture_decks(monkeypatch)

    exit_code = main(
        [
            "sim",
            str(request(tmp_path)),
            "--backend",
            "local",
            "--fail-on-diagnostic",
            _CODE,
            "--format",
            "json",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == _CODE
    assert "ppolyf_u_2k_6p0" in error["message"]
    assert [d["code"] for d in error["diagnostics"]] == [_CODE]
    assert error["diagnostics"][0]["option"] == "poly_res"
    assert error["diagnostics"][0]["required"] == ["2k"]


def test_cli_dry_run_with_a_selected_emitted_code_fails_too(
    tmp_path, monkeypatch, capsys
):
    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    exit_code = main(
        ["sim", str(request(tmp_path)), "--dry-run", "--fail-on-diagnostic", _CODE]
    )

    assert exit_code == 1
    assert "model_option_excluded" in capsys.readouterr().err


def test_a_request_without_a_pdk_variant_is_not_checked(tmp_path, monkeypatch):
    """No ``models.pdk`` means no resolved variant: nothing is asserted."""
    _capture_decks(monkeypatch)
    path = request(tmp_path, models={"lib": "models.lib.spice"})
    (tmp_path / "models.lib.spice").write_text(".lib tt\n.endl tt\n")

    report = sim.run_sim(str(path), dry_run=True)

    assert report["status"] == "valid"
    assert warnings(report) == []


def test_an_unresolvable_variant_is_not_inferred_from_another_install(
    tmp_path, monkeypatch
):
    """The request names a variant this host cannot resolve: the check does
    not borrow another installation's runset to judge the netlist, and the
    report makes no claim about it either way."""
    store(tmp_path, monkeypatch)  # a gf180mcuD install *is* present
    _capture_decks(monkeypatch)
    path = request(
        tmp_path,
        models={"pdk": "gf180mcuZ"},
        corners={"supply_v": {"v1": [1.0]}},
    )

    report = sim.run_sim(str(path), dry_run=True)

    assert report["status"] == "valid"
    assert warnings(report) == []
    assert "model_option" not in json.dumps(report)


def test_batch_set_preflight_refuses_a_promoted_member_before_any_submission(
    tmp_path, monkeypatch
):
    """Each ``--batch-set`` member goes through the same request preparation,
    so a selected, emitted code fails the all-or-nothing preflight and no
    member is submitted."""
    from klayout_tools import sim_set
    from test_sim_batch_set_forwarding import _patch_set_run

    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    dispatched = []
    _patch_set_run(monkeypatch, lambda path, **kw: dispatched.append(path))
    members = [
        batch_request(tmp_path, name="a.json"),
        batch_request(tmp_path, name="b.json"),
    ]

    with pytest.raises(SimError) as excinfo:
        sim_set.run_sim_set(
            members,
            outdir=str(tmp_path / "out"),
            preflight=sim_set.preflight_batch_request,
            fail_on_diagnostic=[_CODE],
        )

    assert excinfo.value.code == sim_set.SET_PREFLIGHT_CODE
    message = str(excinfo.value)
    assert _CODE in message and "a.json" in message and "b.json" in message
    assert dispatched == []
