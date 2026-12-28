"""`klt sim --check-models <netlist.spice> --pdk <variant>`: the netlist-only
form of the option-exclusion check (issue #10314).

The same check `klt sim` runs while preparing a corner-grid request, without
a request document, an engine or a backend: the payload (`clean` / `findings`
/ `not_checked`), its exit codes, the `--fail-on-diagnostic` promotion and
the usage errors. The sweep itself is `tests/test_sim_pdk_option_check.py`.
"""

from __future__ import annotations

import json

import pytest

from helpers.pdk_option_fixtures import (
    GATED_METAL_RESISTORS,
    MIMCAP_EXTRACTION,
    RES_EXTRACTION,
    VARIANT,
    make_option_pdk,
    runner_with,
)
from helpers.pdk_option_sim_fixtures import (
    ONE_K,
    TWO_K,
    body,
    request,
    store,
    write_body,
)
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
)
from test_sim import _isolate_pdk_search

_CODE = MODEL_OPTION_EXCLUDED_CODE

# --------------------------------------------------------------------------- #
# The netlist-only entry point: `klt sim --check-models`
# --------------------------------------------------------------------------- #


def test_check_netlist_reports_findings(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)

    report = check_netlist(write_body(tmp_path, TWO_K), pdk=info)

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
    info = store(tmp_path, monkeypatch)

    report = check_netlist(write_body(tmp_path, ONE_K), pdk=info)

    assert report["status"] == "clean"
    assert report["diagnostics"] == []
    assert report["capability"]["status"] == "known"


def test_check_netlist_reports_not_checked_for_an_unknown_capability(
    tmp_path, monkeypatch
):
    info = store(tmp_path, monkeypatch, runner=None, deck=None, rule_decks=None)

    report = check_netlist(write_body(tmp_path, TWO_K), pdk=info)

    assert report["status"] == "not_checked"
    assert report["diagnostics"] == []
    assert report["capability"]["status"] == "unknown"
    assert report["capability"]["reason"] == "no_klayout_asset"


def test_check_netlist_promotes_a_selected_code(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)

    with pytest.raises(SimError) as excinfo:
        check_netlist(write_body(tmp_path, TWO_K), pdk=info, fail_on_diagnostic=[_CODE])

    assert excinfo.value.code == _CODE


def test_cli_check_models_text_and_exit_codes(tmp_path, monkeypatch, capsys):
    store(tmp_path, monkeypatch)
    excluded = write_body(tmp_path, TWO_K, "excluded.spice")
    selected = write_body(tmp_path, ONE_K, "selected.spice")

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
    store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            body(tmp_path, ONE_K),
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
    excluded = write_body(tmp_path, TWO_K, "excluded.spice")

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
            write_body(tmp_path, TWO_K),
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


def test_cli_check_models_every_option_unresolved_is_not_checked(
    tmp_path, monkeypatch, capsys
):
    """A runset whose every option is unreadable must not read as ``clean``."""
    store(tmp_path, monkeypatch, runner=runner_with(poly_res="4k", mim_cap="9"))

    exit_code = main(
        [
            "sim",
            "--check-models",
            body(tmp_path),
            "--pdk",
            VARIANT,
            "--format",
            "json",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 4
    assert payload["status"] == "not_checked"
    assert payload["capability"]["reason"] == "no_resolved_option"
    assert payload["diagnostics"] == []


# --------------------------------------------------------------------------- #
# `if`/`unless`-gated extraction (issue #10341): gf180mcuA's `rm3`/`rm4`
# --------------------------------------------------------------------------- #

_RES_DECK = "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"


def _gated(tmp_path, monkeypatch, res_deck, **runner):
    """The fixture install with variant D bound to ``runner_with(**runner)``
    and ``res_deck`` as its resistor deck."""
    return store(
        tmp_path,
        monkeypatch,
        runner=runner_with(**runner),
        rule_decks={
            "res_extraction.lvs": res_deck,
            "mimcap_extraction.lvs": MIMCAP_EXTRACTION,
        },
    )


def _probe(tmp_path, *models, name="probe.spice"):
    """A netlist instantiating each of ``models`` once, as the issue's probes do."""
    cards = "".join(f"XR{i} a 0 {model}\n" for i, model in enumerate(models, 1))
    return write_body(tmp_path, f"t\n{cards}.end\n", name)


def test_cli_check_models_warns_on_an_unless_gated_model(tmp_path, monkeypatch, capsys):
    """gf180mcuA's probe: ``metal_level=3LM`` builds neither ``rm3`` nor
    ``rm4``, which ``sm141064.ngspice`` defines for every variant."""
    _gated(
        tmp_path, monkeypatch, RES_EXTRACTION + GATED_METAL_RESISTORS, metal_level="3LM"
    )
    netlist = _probe(tmp_path, "rm1", "rm4", "rm3")

    exit_code = main(["sim", "--check-models", netlist, "--pdk", VARIANT])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "klt sim --check-models: findings (pdk gf180mcuD" in out
    assert "capability: known -- metal_level=3LM" in out
    assert "instantiates 'rm4', which PDK variant gf180mcuD does not build" in out
    assert "selects metal_level=3LM, and the variant's rule decks extract 'rm4'" in out
    assert out.count("diagnostic: warning model_option_excluded") == 2

    exit_code = main(
        ["sim", "--check-models", netlist, "--pdk", VARIANT, "--format", "json"]
    )
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "findings"
    assert [
        (d["model"], d["option"], d["selected"], d["required"])
        for d in report["diagnostics"]
    ] == [
        ("rm4", "metal_level", "3LM", ["5LM", "6LM"]),
        ("rm3", "metal_level", "3LM", ["4LM", "5LM", "6LM"]),
    ]
    assert [d["evidence"] for d in report["diagnostics"]] == [
        ["libs.tech/klayout/tech/lvs/run_lvs.py", _RES_DECK]
    ] * 2
    assert report["unjudged"] == []


def test_cli_check_models_keeps_a_gated_model_the_variant_builds_clean(
    tmp_path, monkeypatch, capsys
):
    """gf180mcuD's probe: at ``metal_level=5LM`` every gated resistor but
    ``rm5`` is built, and the unconditional ``rm1`` never warns."""
    _gated(tmp_path, monkeypatch, RES_EXTRACTION + GATED_METAL_RESISTORS)
    netlist = _probe(tmp_path, "rm1", "rm3", "rm4")

    exit_code = main(
        ["sim", "--check-models", netlist, "--pdk", VARIANT, "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "clean"
    assert report["diagnostics"] == [] and report["unjudged"] == []
    (metal,) = [
        o for o in report["capability"]["options"] if o["option"] == "metal_level"
    ]
    assert metal["selected"] == "5LM"
    assert {"rm1", "rm3", "rm4"}.isdisjoint(metal["excluded"])


def test_cli_check_models_keeps_a_model_behind_an_unbound_gate_clean(
    tmp_path, monkeypatch, capsys
):
    """``CONSIDER_DN_DW_FEATURES`` is no runner option, so ``nplus_u`` keeps
    its ``clean`` verdict on every variant."""
    gate = (
        "if CONSIDER_DN_DW_FEATURES\n"
        "  extract_devices(resistor_with_bulk('nplus_u_dw', 60, BResistor),\n"
        "                  { 'R' => nplus_u_dw_layer, 'C' => nplus_cont })\n"
        "else\n"
        "  extract_devices(resistor_with_bulk('nplus_u', 60, BResistor),\n"
        "                  { 'R' => nplus_u_layer, 'C' => nplus_cont })\n"
        "end\n"
    )
    info = _gated(tmp_path, monkeypatch, RES_EXTRACTION + gate)

    report = check_netlist(_probe(tmp_path, "nplus_u", "rm1"), pdk=info)

    assert report["status"] == "clean"
    assert report["diagnostics"] == [] and report["unjudged"] == []


def test_cli_check_models_lists_a_model_behind_an_unread_gate_as_unjudged(
    tmp_path, monkeypatch, capsys
):
    """A gate on an option whose condition is not read is disclosed, never
    passed as ``clean``."""
    gate = (
        "if METAL_LEVEL == '5LM' && CONSIDER_DN_DW_FEATURES\n"
        "  extract_devices(resistor('rm5', 0.09, NResistor), { 'R' => r })\n"
        "end\n"
    )
    _gated(tmp_path, monkeypatch, RES_EXTRACTION + gate)
    netlist = _probe(tmp_path, "rm5")

    exit_code = main(
        ["sim", "--check-models", netlist, "--pdk", VARIANT, "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 4
    assert report["status"] == "not_checked"
    assert report["diagnostics"] == []
    assert [(e["model"], e["option"], e["reason"]) for e in report["unjudged"]] == [
        ("rm5", "metal_level", "option_unknown")
    ]


@pytest.mark.parametrize("ambient", [None, ""])
def test_cli_check_models_needs_a_named_variant(tmp_path, monkeypatch, capsys, ambient):
    """With neither ``--pdk`` nor ``$PDK`` an installed variant is never
    picked for the caller: usage error, nothing judged."""
    store(tmp_path, monkeypatch)
    if ambient is not None:
        monkeypatch.setenv("PDK", ambient)

    exit_code = main(["sim", "--check-models", body(tmp_path), "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "--pdk" in message and "$PDK" in message


def test_cli_check_models_takes_the_variant_from_the_environment(
    tmp_path, monkeypatch, capsys
):
    store(tmp_path, monkeypatch)
    monkeypatch.setenv("PDK", VARIANT)

    exit_code = main(["sim", "--check-models", body(tmp_path), "--format", "json"])

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["status"] == "findings"
    assert payload["capability"]["variant"] == VARIANT


def test_cli_check_models_refuses_closure_ignored_paths(tmp_path, monkeypatch, capsys):
    store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            body(tmp_path),
            "--pdk",
            VARIANT,
            "--closure-ignored-paths",
        ]
    )

    assert exit_code == 2
    assert "cannot be combined with --check-models" in capsys.readouterr().err


def test_cli_check_models_text_escapes_netlist_strings(tmp_path, monkeypatch, capsys):
    """An instance name is the netlist's string: an escape code in it is shown,
    never sent to the terminal (issue #10741)."""
    store(tmp_path, monkeypatch)
    hostile = body(tmp_path, TWO_K.replace("Xr ", "Xr\x1b[2K "))

    assert main(["sim", "--check-models", hostile, "--pdk", VARIANT]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "Xr\\x1b[2K" in out

    argv = ["sim", "--check-models", hostile, "--pdk", VARIANT]
    assert main([*argv, "--fail-on-diagnostic", _CODE]) == 1
    err = capsys.readouterr().err
    assert "\x1b" not in err and "Xr\\x1b[2K" in err


def test_cli_check_models_promoted_warning_is_an_error_envelope(
    tmp_path, monkeypatch, capsys
):
    store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            body(tmp_path),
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
    store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            write_body(tmp_path, ONE_K, "selected.spice"),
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
    store(tmp_path, monkeypatch)

    exit_code = main(
        [
            "sim",
            "--check-models",
            body(tmp_path),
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
        ["--attach-deck", "deck-1"],
    ],
)
def test_cli_check_models_cannot_be_combined_with_other_modes(
    tmp_path, monkeypatch, capsys, extra
):
    store(tmp_path, monkeypatch)

    exit_code = main(
        ["sim", "--check-models", body(tmp_path), "--pdk", VARIANT, *extra]
    )

    assert exit_code == 2
    assert "--check-models cannot be combined with" in capsys.readouterr().err


def test_cli_check_models_refuses_a_submit_token(tmp_path, monkeypatch, capsys):
    """The mode submits no job, so a `--submit-token` (issue #10745) is refused
    by name rather than accepted and dropped."""
    store(tmp_path, monkeypatch)

    exit_code = main(
        ["sim", "--check-models", body(tmp_path), "--pdk", VARIANT]
        + ["--submit-token", "mine"]
    )

    assert exit_code == 2
    assert (
        "--submit-token cannot be combined with --check-models"
        in capsys.readouterr().err
    )


def test_cli_check_models_refuses_a_positional_request(tmp_path, monkeypatch, capsys):
    store(tmp_path, monkeypatch)
    path = request(tmp_path)

    exit_code = main(["sim", str(path), "--check-models", body(tmp_path)])

    assert exit_code == 2
    assert "cannot be combined with a positional request" in capsys.readouterr().err


def test_cli_pdk_flag_is_only_for_check_models(tmp_path, monkeypatch, capsys):
    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    exit_code = main(["sim", str(request(tmp_path)), "--pdk", VARIANT, "--dry-run"])

    assert exit_code == 2
    assert "--pdk only applies with --check-models" in capsys.readouterr().err


def test_cli_pdk_flag_is_refused_with_batch_set(tmp_path, monkeypatch, capsys):
    store(tmp_path, monkeypatch)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)

    exit_code = main(["sim", "--batch-set", str(request(tmp_path)), "--pdk", VARIANT])

    assert exit_code == 2
    assert "--batch-set cannot be combined with --pdk" in capsys.readouterr().err


def test_cli_check_models_missing_netlist_is_an_error(tmp_path, monkeypatch, capsys):
    store(tmp_path, monkeypatch)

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
            write_body(tmp_path, TWO_K),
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
