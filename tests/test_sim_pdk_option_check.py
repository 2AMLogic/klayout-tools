"""`klt sim` warns when a netlist instantiates a model the resolved PDK
variant's LVS option selection does not build (issue #10314).

The variant-owned evidence (runner bindings + option-controlled extraction
declarations) is read by ``klayout_tools.pdk_option_devices`` and tested in
``tests/test_pdk_option_devices.py``; this module covers the netlist scan,
the report-level diagnostic on every backend, the ``fail_on_diagnostic``
promotion and the netlist-only ``klt sim --check-models`` entry point. The
fixtures are ``helpers.pdk_option_fixtures`` (a trimmed gf180mcuD shape).
"""

from __future__ import annotations

import json

import pytest

from helpers.pdk_option_fixtures import VARIANT, make_option_pdk
from klayout_tools import pdk, sim
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
    exclusion_diagnostics,
    instance_models,
    preflight,
)
from test_sim import _isolate_pdk_search, _write_request
from test_sim_save_mode import _capture_decks

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_CODE = MODEL_OPTION_EXCLUDED_CODE
_LIB = "libs.tech/ngspice/sm141064.ngspice"
_RUNNER = "libs.tech/klayout/tech/lvs/run_lvs.py"
_RES_DECK = "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"
_MIM_DECK = "libs.tech/klayout/tech/lvs/rule_decks/mimcap_extraction.lvs"

_TWO_K = "V1 in 0 1\nXr in 0 0 ppolyf_u_2k_6p0 r_length=10u r_width=2u\n"
_ONE_K = "V1 in 0 1\nXr in 0 0 ppolyf_u_1k_6p0 r_length=10u r_width=2u\n"


def _store(tmp_path, monkeypatch, **kwargs):
    """A fixture install the ambient resolver finds, and its ``find_pdk``
    payload (what ``klt sim`` resolves for ``models.pdk``)."""
    store = make_option_pdk(tmp_path / "store", **kwargs)
    _isolate_pdk_search(monkeypatch, [store])
    return pdk.find_pdk(variant=VARIANT)


def _write_body(tmp_path, text, name="body.spice"):
    (tmp_path / name).write_text(text, encoding="utf-8")
    return str(tmp_path / name)


def _body(tmp_path, text=_TWO_K):
    """``_write_body`` with the excluded 2k resistor as the default body."""
    return _write_body(tmp_path, text)


def _request(tmp_path, body=_TWO_K, **overrides):
    _write_body(tmp_path, body)
    request = {
        "netlist": "body.spice",
        "models": {"pdk": VARIANT, "lib": _LIB},
        "corners": {"process": ["res_typical"]},
        "analysis": {"kind": "op", "args": ""},
        "measurements": [{"name": "current", "expr": "i(v1)"}],
        "options": {"keep_artifacts": False},
    }
    request.update(overrides)
    return _write_request(tmp_path, request)


def _batch_request(tmp_path, body=_TWO_K, name="request.json", **overrides):
    _write_body(tmp_path, body)
    request = {
        "netlist": "body.spice",
        "models": {"pdk": VARIANT, "lib": _LIB},
        "backend": "batch",
        "corners": {"process": ["res_typical"]},
        "analysis": {"kind": "op", "args": ""},
        "measurements": [{"name": "current", "expr": "i(v1)"}],
    }
    request.update(overrides)
    return _write_request(tmp_path, request, name=name)


def _warnings(report):
    return [d for d in report.get("diagnostics", []) if d["code"] == _CODE]


def _install_fake_batch(monkeypatch):
    """Replace the batch dispatch with a fake that runs nothing and reports
    every corner as passed; returns the dispatch counter."""
    dispatched = []

    def fake(*, corner_points, **kwargs):
        dispatched.append([point.corner_id for point in corner_points])
        corners = [
            {
                "corner_id": point.corner_id,
                "status": "pass",
                "measurements": [],
                "diagnostics": [],
            }
            for point in corner_points
        ]
        return corners, "46", {"provider": "aws-batch-fleet"}

    monkeypatch.setitem(sim._BACKENDS, "batch", fake)
    return dispatched


# --------------------------------------------------------------------------- #
# The netlist scan: instance cards and their model position
# --------------------------------------------------------------------------- #


def test_instance_models_reads_subcircuit_and_primitive_model_positions():
    text = "\n".join(
        [
            "XR1 a b c ppolyf_u_2k_6p0 r_length=10u r_width=2u",
            "XDUT vdd out in pfet_03v3 W = 1 L=0.15",
            "M1 d g s b nfet_03v3 w=1 l=0.15",
            "D1 a c diode_model",
            "Q1 c b e bjt_model",
            "R1 a b ppolyf_u_1k 1k",
            "V1 in 0 1",
            "R2 in out 1k",
            "C1 out 0 1p",
        ]
    )

    assert instance_models(text) == [
        ("XR1", "ppolyf_u_2k_6p0"),
        ("XDUT", "pfet_03v3"),
        ("M1", "nfet_03v3"),
        ("D1", "diode_model"),
        ("Q1", "bjt_model"),
        ("R1", "ppolyf_u_1k"),
    ]


def test_instance_models_joins_continuations_and_strips_inline_comments():
    text = (
        "* a full-line comment naming ppolyf_u_2k_6p0\n"
        "XR1 a b c ppolyf_u_2k_6p0 ; trailing comment\n"
        "X2 a b c ppolyf_u_2k_6p0 $ another comment\n"
        "X3 a b c\n"
        "+ ppolyf_u_1k_6p0\n"
        "+ r_length=10u\n"
        "X4 a b c ppolyf_u_2k_6p0 w='1u \n"
        "+ 2u'\n"
    )

    assert instance_models(text) == [
        ("XR1", "ppolyf_u_2k_6p0"),
        ("X2", "ppolyf_u_2k_6p0"),
        ("X3", "ppolyf_u_1k_6p0"),
        ("X4", "ppolyf_u_2k_6p0"),
    ]


def test_instance_models_handles_parameters_around_the_model_name():
    text = "\n".join(
        [
            "X2 a b c ppolyf_u_2k_6p0 params: w=1 l=2",
            "X3 a b c ppolyf_u_2k_6p0 l = 1u w = {2 * 1u}",
        ]
    )

    assert instance_models(text) == [
        ("X2", "ppolyf_u_2k_6p0"),
        ("X3", "ppolyf_u_2k_6p0"),
    ]


def test_instance_models_skips_declarations_control_cards_and_control_blocks():
    text = "\n".join(
        [
            ".subckt ppolyf_u_2k_6p0 1 2 3",
            ".model ppolyf_u_2k_6p0 r",
            ".param model=ppolyf_u_2k_6p0",
            ".control",
            "echo ppolyf_u_2k_6p0",
            ".endc",
            ".include ppolyf_u_2k_6p0.spice",
        ]
    )

    assert instance_models(text) == []


def test_instance_models_reads_cards_inside_a_subcircuit_definition():
    text = "\n".join(
        [
            ".subckt divider in out",
            "XR1 in mid 0 ppolyf_u_2k_6p0 r_length=10u",
            "XR2 mid out 0 ppolyf_u_1k_6p0 r_length=10u",
            ".ends divider",
            "X1 vin vout 0 divider",
        ]
    )

    assert instance_models(text) == [
        ("XR1", "ppolyf_u_2k_6p0"),
        ("XR2", "ppolyf_u_1k_6p0"),
        ("X1", "divider"),
    ]


def test_instance_models_judges_only_the_model_position_never_a_node():
    """A node named like an excluded model is not an instantiation, and a
    bare passive's value token is not read as a model."""
    text = "\n".join(
        [
            "X1 ppolyf_u_2k_6p0 0 0 divider",
            "M1 ppolyf_u_2k_6p0 g s b nfet_03v3",
            "R1 ppolyf_u_2k_6p0 0 1k",
        ]
    )

    assert instance_models(text) == [("X1", "divider"), ("M1", "nfet_03v3")]


# --------------------------------------------------------------------------- #
# The diagnostic
# --------------------------------------------------------------------------- #


def test_exclusion_diagnostic_names_variant_model_option_values_and_evidence(
    tmp_path, monkeypatch
):
    info = _store(tmp_path, monkeypatch)
    path = _write_body(tmp_path, _TWO_K + "X2 in 0 0 PPOLYF_U_2K_6P0\n")

    (warning,) = exclusion_diagnostics(path, info)

    assert warning["severity"] == "warning"
    assert warning["code"] == _CODE
    assert warning["variant"] == VARIANT
    assert warning["model"] == "ppolyf_u_2k_6p0"
    assert warning["instances"] == ["Xr", "X2"]
    assert warning["option"] == "poly_res"
    assert warning["selected"] == "1k"
    assert warning["required"] == ["2k"]
    assert warning["evidence"] == [_RUNNER, _RES_DECK]
    assert warning["source"] == "pdk_lvs_runset"
    message = warning["message"]
    assert "ppolyf_u_2k_6p0" in message
    assert "gf180mcuD" in message
    assert "poly_res=1k" in message and "poly_res=2k" in message
    assert _RUNNER in message and _RES_DECK in message
    assert "Xr" in message and "X2" in message


def test_one_diagnostic_per_excluded_model_in_netlist_order(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)
    body = (
        "XC1 a b cap_mim_1f0fF c_length=10u c_width=10u\n"
        "XR1 in 0 0 ppolyf_u_2k_6p0 r_length=10u\n"
        "XC2 a b cap_mim_2f0fF c_length=10u c_width=10u\n"
    )
    path = _write_body(tmp_path, body)

    warnings = exclusion_diagnostics(path, info)

    assert [(w["model"], w["option"], w["required"]) for w in warnings] == [
        ("cap_mim_1f0fF", "mim_cap", ["1"]),
        ("ppolyf_u_2k_6p0", "poly_res", ["2k"]),
    ]
    assert warnings[0]["evidence"] == [_RUNNER, _MIM_DECK]


def test_the_selected_options_own_model_is_never_warned(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)

    assert exclusion_diagnostics(_write_body(tmp_path, _ONE_K), info) == []


def test_a_model_under_a_comment_or_declaration_only_is_never_warned(
    tmp_path, monkeypatch
):
    """Negative control: the excluded name occurs only where nothing is
    instantiated."""
    info = _store(tmp_path, monkeypatch)
    body = (
        "* Xr in 0 0 ppolyf_u_2k_6p0 r_length=10u\n"
        ".subckt ppolyf_u_2k_6p0 1 2 3\n"
        ".ends ppolyf_u_2k_6p0\n"
        "R1 in 0 1k $ was ppolyf_u_2k_6p0\n"
        "Xkeep in 0 0 ppolyf_u_1k_6p0\n"
    )

    assert exclusion_diagnostics(_write_body(tmp_path, body), info) == []


def test_an_unmatched_model_name_is_presumed_nothing(tmp_path, monkeypatch):
    """A model the deck never declares (the SPICE library's own MiM wrapper
    spelling) is not presumed excluded."""
    info = _store(tmp_path, monkeypatch)
    body = "XC1 a b cap_mim_1f0_m2m3_noshield c_length=10u\n"

    assert exclusion_diagnostics(_write_body(tmp_path, body), info) == []


def test_an_unknown_capability_emits_nothing(tmp_path, monkeypatch):
    """No readable runset means no claim either way -- and never a claim of
    compatibility."""
    info = _store(tmp_path, monkeypatch, runner=None, deck=None, rule_decks=None)

    assert exclusion_diagnostics(_write_body(tmp_path, _TWO_K), info) == []
    assert exclusion_diagnostics(_write_body(tmp_path, _TWO_K), None) == []


def test_an_unreadable_netlist_emits_nothing(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)
    (tmp_path / "body.spice").write_bytes(b"\xff\xfe\x00X\x00r\x00")

    assert exclusion_diagnostics(str(tmp_path / "body.spice"), info) == []


def test_the_evidence_names_the_deck_default_when_no_runner_selects(
    tmp_path, monkeypatch
):
    info = _store(tmp_path, monkeypatch, runner=None)

    (warning,) = exclusion_diagnostics(_write_body(tmp_path, _TWO_K), info)

    assert warning["evidence"] == [
        "libs.tech/klayout/tech/lvs/gf180mcu.lvs",
        _RES_DECK,
    ]
    assert "gf180mcu.lvs" in warning["message"]


# --------------------------------------------------------------------------- #
# fail_on_diagnostic: the promotion to a preflight error
# --------------------------------------------------------------------------- #


def test_preflight_returns_the_warnings_when_nothing_is_selected(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)

    warnings = preflight(_write_body(tmp_path, _TWO_K), info, ())

    assert [w["code"] for w in warnings] == [_CODE]


def test_preflight_fails_when_the_selected_code_is_emitted(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)

    with pytest.raises(SimError) as excinfo:
        preflight(_write_body(tmp_path, _TWO_K), info, (_CODE,))

    error = excinfo.value
    assert error.code == _CODE
    assert "ppolyf_u_2k_6p0" in str(error)
    assert [d["code"] for d in error.details["diagnostics"]] == [_CODE]
    assert error.details["diagnostics"][0]["instances"] == ["Xr"]


def test_a_selected_code_with_no_finding_is_a_no_op(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)

    assert preflight(_write_body(tmp_path, _ONE_K), info, (_CODE,)) == []


def test_another_selected_code_never_promotes_the_warning(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)

    warnings = preflight(_write_body(tmp_path, _TWO_K), info, ("singular_matrix",))

    assert [w["code"] for w in warnings] == [_CODE]


def test_the_code_is_selectable_and_never_a_grading_marker():
    assert _CODE in sim.DIAGNOSTIC_CODES
    assert _CODE not in sim._GRADING_MARKER_CODES
    assert sim._validate_fail_on_diagnostic([_CODE]) == (_CODE,)


# --------------------------------------------------------------------------- #
# The corner sweep: --dry-run and the real report on every backend
# --------------------------------------------------------------------------- #


def test_dry_run_report_carries_the_warning(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)

    report = sim.run_sim(str(_request(tmp_path)), dry_run=True)

    assert report["status"] == "valid"
    (warning,) = _warnings(report)
    assert warning["model"] == "ppolyf_u_2k_6p0"
    assert warning["instances"] == ["Xr"]


def test_dry_run_without_a_finding_has_no_warning(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)

    report = sim.run_sim(str(_request(tmp_path, body=_ONE_K)), dry_run=True)

    assert _warnings(report) == []


def test_dry_run_text_prints_the_diagnostic(tmp_path, monkeypatch, capsys):
    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    exit_code = main(["sim", str(_request(tmp_path)), "--dry-run"])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "diagnostic: warning model_option_excluded - " in out
    line = next(ln for ln in out.splitlines() if "model_option_excluded" in ln)
    assert "ppolyf_u_2k_6p0" in line and "poly_res=1k" in line


def test_local_run_report_carries_the_warning_at_the_top_level(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)
    _capture_decks(monkeypatch)

    report = sim.run_sim(str(_request(tmp_path)))

    assert report["corners"], "the request runs; the warning never refuses it"
    (warning,) = _warnings(report)
    assert warning["code"] == _CODE
    assert "ppolyf_u_2k_6p0" in warning["message"]
    # A report-level record: the corner itself is untouched.
    assert all(
        _CODE not in {d["code"] for d in c["diagnostics"]} for c in report["corners"]
    )


def test_batch_dry_run_report_carries_the_warning(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    report = sim.run_sim(str(_batch_request(tmp_path)), dry_run=True)

    assert report["backend"] == "batch"
    (warning,) = _warnings(report)
    assert warning["model"] == "ppolyf_u_2k_6p0"
    assert warning["evidence"] == [_RUNNER, _RES_DECK]


def test_batch_run_retains_the_warning_in_the_collected_report(tmp_path, monkeypatch):
    """The check runs where the request is prepared on the client, so the
    warning is in the report a batch run returns (no fleet needed)."""
    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    dispatched = _install_fake_batch(monkeypatch)

    report = sim.run_sim(
        str(_batch_request(tmp_path)), artifacts_dir=str(tmp_path / "artifacts")
    )

    assert dispatched and len(dispatched[0]) == 1
    (warning,) = _warnings(report)
    assert warning["code"] == _CODE
    assert warning["variant"] == VARIANT


def test_batch_run_does_not_dispatch_when_the_selected_code_is_emitted(
    tmp_path, monkeypatch
):
    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    dispatched = _install_fake_batch(monkeypatch)

    with pytest.raises(SimError) as excinfo:
        sim.run_sim(
            str(_batch_request(tmp_path)),
            fail_on_diagnostic=[_CODE],
            artifacts_dir=str(tmp_path / "artifacts"),
        )

    assert excinfo.value.code == _CODE
    assert dispatched == []


def test_local_run_fails_before_the_engine_when_the_selected_code_is_emitted(
    tmp_path, monkeypatch
):
    _store(tmp_path, monkeypatch)
    decks = _capture_decks(monkeypatch)

    with pytest.raises(SimError) as excinfo:
        sim.run_sim(str(_request(tmp_path)), fail_on_diagnostic=[_CODE])

    assert excinfo.value.code == _CODE
    assert decks == []


def test_the_request_option_promotes_like_the_flag(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)
    decks = _capture_decks(monkeypatch)

    with pytest.raises(SimError) as excinfo:
        sim.run_sim(str(_request(tmp_path, options={"fail_on_diagnostic": [_CODE]})))

    assert excinfo.value.code == _CODE
    assert decks == []


def test_the_promoted_request_option_still_runs_when_nothing_is_excluded(
    tmp_path, monkeypatch
):
    _store(tmp_path, monkeypatch)
    _capture_decks(monkeypatch)

    report = sim.run_sim(
        str(_request(tmp_path, body=_ONE_K, options={"fail_on_diagnostic": [_CODE]}))
    )

    assert report["corners"], "the request runs to a report"
    assert _warnings(report) == []


def test_cli_promoted_warning_is_an_error_envelope_with_the_diagnostic(
    tmp_path, monkeypatch, capsys
):
    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    _capture_decks(monkeypatch)

    exit_code = main(
        [
            "sim",
            str(_request(tmp_path)),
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
    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    exit_code = main(
        ["sim", str(_request(tmp_path)), "--dry-run", "--fail-on-diagnostic", _CODE]
    )

    assert exit_code == 1
    assert "model_option_excluded" in capsys.readouterr().err


def test_a_request_without_a_pdk_variant_is_not_checked(tmp_path, monkeypatch):
    """No ``models.pdk`` means no resolved variant: nothing is asserted."""
    _capture_decks(monkeypatch)
    request = _request(tmp_path, models={"lib": "models.lib.spice"})
    (tmp_path / "models.lib.spice").write_text(".lib tt\n.endl tt\n")

    report = sim.run_sim(str(request), dry_run=True)

    assert report["status"] == "valid"
    assert _warnings(report) == []


def test_an_unresolvable_variant_is_not_inferred_from_another_install(
    tmp_path, monkeypatch
):
    """The request names a variant this host cannot resolve: the check does
    not borrow another installation's runset to judge the netlist, and the
    report makes no claim about it either way."""
    _store(tmp_path, monkeypatch)  # a gf180mcuD install *is* present
    _capture_decks(monkeypatch)
    request = _request(
        tmp_path,
        models={"pdk": "gf180mcuZ"},
        corners={"supply_v": {"v1": [1.0]}},
    )

    report = sim.run_sim(str(request), dry_run=True)

    assert report["status"] == "valid"
    assert _warnings(report) == []
    assert "model_option" not in json.dumps(report)


def test_batch_set_preflight_refuses_a_promoted_member_before_any_submission(
    tmp_path, monkeypatch
):
    """Each ``--batch-set`` member goes through the same request preparation,
    so a selected, emitted code fails the all-or-nothing preflight and no
    member is submitted."""
    from klayout_tools import sim_set
    from test_sim_batch_set_forwarding import _patch_set_run

    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    dispatched = []
    _patch_set_run(monkeypatch, lambda path, **kw: dispatched.append(path))
    members = [
        _batch_request(tmp_path, name="a.json"),
        _batch_request(tmp_path, name="b.json"),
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


# --------------------------------------------------------------------------- #
# The netlist-only entry point: `klt sim --check-models`
# --------------------------------------------------------------------------- #


def test_check_netlist_reports_findings(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)

    report = check_netlist(_write_body(tmp_path, _TWO_K), pdk=info)

    assert report["schema_version"] == 1
    assert report["mode"] == "check_models"
    assert report["status"] == "findings"
    assert report["instance_count"] == 1
    assert (
        report["netlist"]["path"] is None and report["netlist"]["scope"] == "external"
    )
    assert report["provenance"]["pdk"]["name"] == VARIANT
    assert report["capability"]["status"] == "known"
    assert [d["code"] for d in report["diagnostics"]] == [_CODE]


def test_check_netlist_reports_clean(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)

    report = check_netlist(_write_body(tmp_path, _ONE_K), pdk=info)

    assert report["status"] == "clean"
    assert report["diagnostics"] == []
    assert report["capability"]["status"] == "known"


def test_check_netlist_reports_not_checked_for_an_unknown_capability(
    tmp_path, monkeypatch
):
    info = _store(tmp_path, monkeypatch, runner=None, deck=None, rule_decks=None)

    report = check_netlist(_write_body(tmp_path, _TWO_K), pdk=info)

    assert report["status"] == "not_checked"
    assert report["diagnostics"] == []
    assert report["capability"]["status"] == "unknown"
    assert report["capability"]["reason"] == "no_klayout_asset"


def test_check_netlist_promotes_a_selected_code(tmp_path, monkeypatch):
    info = _store(tmp_path, monkeypatch)

    with pytest.raises(SimError) as excinfo:
        check_netlist(
            _write_body(tmp_path, _TWO_K), pdk=info, fail_on_diagnostic=[_CODE]
        )

    assert excinfo.value.code == _CODE


def test_cli_check_models_text_and_exit_codes(tmp_path, monkeypatch, capsys):
    _store(tmp_path, monkeypatch)
    excluded = _write_body(tmp_path, _TWO_K, "excluded.spice")
    selected = _write_body(tmp_path, _ONE_K, "selected.spice")

    assert main(["sim", "--check-models", excluded, "--pdk", VARIANT]) == 0
    out = capsys.readouterr().out
    assert "klt sim --check-models: findings (pdk gf180mcuD" in out
    assert "diagnostic: warning model_option_excluded - " in out
    assert "ppolyf_u_2k_6p0" in out and "poly_res=1k" in out

    assert main(["sim", "--check-models", selected, "--pdk", VARIANT]) == 0
    out = capsys.readouterr().out
    assert "klt sim --check-models: clean (pdk gf180mcuD" in out
    assert "model_option_excluded" not in out


def test_cli_check_models_json(tmp_path, monkeypatch, capsys):
    _store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            _body(tmp_path, _ONE_K),
            "--pdk",
            VARIANT,
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "clean"
    assert report["capability"]["options"][0]["option"] == "mim_cap"
    assert report["diagnostics"] == []


def test_cli_check_models_pins_the_install_with_pdk_root(tmp_path, monkeypatch, capsys):
    """``--pdk-root`` pins the install exactly as on the graded path."""
    root = make_option_pdk(tmp_path / "pdks")
    excluded = _write_body(tmp_path, _TWO_K, "excluded.spice")

    exit_code = main(
        [
            "sim",
            "--check-models",
            excluded,
            "--pdk",
            VARIANT,
            "--pdk-root",
            str(root),
            "--format",
            "json",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "findings"
    assert report["provenance"]["pdk"]["name"] == VARIANT


def test_cli_check_models_not_checked_exits_4(tmp_path, monkeypatch, capsys):
    root = tmp_path / "pdks"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)

    exit_code = main(
        [
            "sim",
            "--check-models",
            _write_body(tmp_path, _TWO_K),
            "--pdk",
            "sky130A",
            "--pdk-root",
            str(root),
        ]
    )

    out = capsys.readouterr().out
    assert exit_code == 4
    assert "klt sim --check-models: not_checked" in out
    assert "unknown (no_klayout_asset)" in out


def test_cli_check_models_promoted_warning_is_an_error_envelope(
    tmp_path, monkeypatch, capsys
):
    _store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            _body(tmp_path),
            "--pdk",
            VARIANT,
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
    assert error["diagnostics"][0]["model"] == "ppolyf_u_2k_6p0"


def test_cli_check_models_selected_code_without_a_finding_is_clean(
    tmp_path, monkeypatch, capsys
):
    _store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            _write_body(tmp_path, _ONE_K, "selected.spice"),
            "--pdk",
            VARIANT,
            "--fail-on-diagnostic",
            _CODE,
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "clean"


def test_cli_check_models_rejects_an_unknown_selected_code(
    tmp_path, monkeypatch, capsys
):
    _store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            _body(tmp_path),
            "--pdk",
            VARIANT,
            "--fail-on-diagnostic",
            "model-option-excluded",
        ]
    )

    assert exit_code == 1
    assert "unknown diagnostic code" in capsys.readouterr().err


@pytest.mark.parametrize(
    "extra",
    [
        ["--check", "report.json"],
        ["--regrade", "report.json"],
        ["--batch-set", "a.json"],
        ["--op-lint"],
        ["--submit-only"],
        ["--list-jobs"],
        ["--job-status", "job-1"],
        ["--cancel", "job-1"],
        ["--attach", "job-1"],
    ],
)
def test_cli_check_models_cannot_be_combined_with_other_modes(
    tmp_path, monkeypatch, capsys, extra
):
    _store(tmp_path, monkeypatch)

    exit_code = main(
        ["sim", "--check-models", _body(tmp_path), "--pdk", VARIANT, *extra]
    )

    assert exit_code == 2
    assert "--check-models cannot be combined with" in capsys.readouterr().err


def test_cli_check_models_refuses_a_positional_request(tmp_path, monkeypatch, capsys):
    _store(tmp_path, monkeypatch)
    request = _request(tmp_path)

    exit_code = main(["sim", str(request), "--check-models", _body(tmp_path)])

    assert exit_code == 2
    assert "cannot be combined with a positional request" in capsys.readouterr().err


def test_cli_pdk_flag_is_only_for_check_models(tmp_path, monkeypatch, capsys):
    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    exit_code = main(["sim", str(_request(tmp_path)), "--pdk", VARIANT, "--dry-run"])

    assert exit_code == 2
    assert "--pdk only applies with --check-models" in capsys.readouterr().err


def test_cli_pdk_flag_is_refused_with_batch_set(tmp_path, monkeypatch, capsys):
    _store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    exit_code = main(["sim", "--batch-set", str(_request(tmp_path)), "--pdk", VARIANT])

    assert exit_code == 2
    assert "--batch-set cannot be combined with --pdk" in capsys.readouterr().err


def test_cli_check_models_missing_netlist_is_an_error(tmp_path, monkeypatch, capsys):
    _store(tmp_path, monkeypatch)

    exit_code = main(
        ["sim", "--check-models", str(tmp_path / "nope.spice"), "--pdk", VARIANT]
    )

    assert exit_code == 1
    assert "netlist not found" in capsys.readouterr().err


def test_cli_check_models_unresolvable_variant_is_an_error(
    tmp_path, monkeypatch, capsys
):
    _isolate_pdk_search(monkeypatch, [])

    exit_code = main(
        [
            "sim",
            "--check-models",
            _write_body(tmp_path, _TWO_K),
            "--pdk",
            "gf180mcuD",
            "--format",
            "json",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "gf180mcuD" in json.loads(captured.err)["error"]["message"]


def test_docs_name_the_netlist_only_entry_point():
    from pathlib import Path

    docs = Path(__file__).resolve().parents[1] / "docs" / "cli" / "sim.md"
    text = docs.read_text(encoding="utf-8")
    assert "klt sim --check-models" in text
    assert "model_option_excluded" in text
