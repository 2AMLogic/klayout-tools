"""`klt characterize` forwards `options.stage_model_inputs` to every `klt sim`
request it generates (issue #12538).

The option was accepted and dropped, so an off-host run that asked for its own
model files ran with the runner's. No fleet job is submitted here: the
generated requests are read back as `klt sim` receives them, and `klt sim`'s
own stager says what each one would upload.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import characterize, characterize_leg, sim, sim_staging
from klayout_tools.characterize_sim_options import resolve_sim_options
from test_characterize import _batch_request, _inverter_request, _write_request
from test_characterize_sim_options import (
    _build_request,
    _record_sim_requests,
    _resume_leg,
)
from test_characterize_split import _stub_run_sim
from test_sim_osdi_pdk_relative import ENTRY, VARIANT, _install

_MODELS = ".model nfet_demo nmos level=1\n.model pfet_demo pmos level=1\n"


def _with_models(tmp_path: Path, request: dict, options: dict) -> dict:
    """`request` with a model library of its own beside it, named relative to
    the request file as a caller would."""
    (tmp_path / "models.lib").write_text(_MODELS)
    request["models"] = {"lib": "models.lib"}
    request["options"] = options
    return request


def _generated(calls: list) -> list[tuple[str, dict]]:
    """`(path, request)` of every sim request the stubbed `run_sim` was given."""
    return [(path, json.loads(Path(path).read_text())) for path, _ in calls]


def _staged_model_names(
    path: str, sim_request: dict, backend: str = "batch"
) -> list[str]:
    """The model files `klt sim` would upload for this generated request on an
    off-host backend, by its own stager."""
    job = sim_staging.stage_sim_job(
        sim_request,
        sim_request["netlist"],
        request_dir=os.path.dirname(path),
        netlist_staged_name="netlist.cir",
        backend=backend,
    )
    return [staged.staged_name for staged in job.model_files]


# --------------------------------------------------------------------------- #
# Validation: `klt sim`'s own boolean rule, up front
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "options, expected",
    [
        ({"stage_model_inputs": True}, {"stage_model_inputs": True}),
        # `false` is `klt sim`'s default: no key, so the request is unchanged.
        ({"stage_model_inputs": False}, {}),
        ({}, {}),
    ],
)
def test_resolve_forwards_only_true(options, expected):
    assert resolve_sim_options(options) == expected


@pytest.mark.parametrize("value", ["true", "false", 1, 0, None, [True]])
def test_non_boolean_is_refused_naming_the_option(value):
    with pytest.raises(characterize.CharacterizeError) as caught:
        resolve_sim_options({"stage_model_inputs": value})
    assert str(caught.value) == (
        f"request.options.stage_model_inputs must be a boolean (got {value!r})"
    )
    assert isinstance(caught.value.__cause__, sim.SimError)


@pytest.mark.parametrize(
    "batch, backend, extra",
    [
        (False, None, {}),
        (True, "batch", {}),
        # The OSDI resolver reads the switch for a `pdk_relative` entry on an
        # off-host backend; the refusal still has to be this command's own.
        (False, "batch", {"osdi_preload": [{"pdk_relative": "psp103.osdi"}]}),
        (False, "remote", {"osdi_preload": [{"pdk_relative": "psp103.osdi"}]}),
    ],
)
def test_non_boolean_is_refused_before_any_io_or_simulation(
    tmp_path, monkeypatch, batch, backend, extra
):
    seen = _record_sim_requests(monkeypatch)
    request = _batch_request(tmp_path) if batch else _inverter_request(tmp_path)
    request["options"] = {"stage_model_inputs": "true", **extra}
    path = _write_request(tmp_path, request)
    outdir = tmp_path / "o"
    with pytest.raises(
        characterize.CharacterizeError,
        match=r"request\.options\.stage_model_inputs must be a boolean \(got 'true'\)",
    ):
        characterize.run_characterize(
            str(path), outdir=str(outdir), backend=backend, keep_going=batch
        )
    assert not seen and not outdir.exists()


# --------------------------------------------------------------------------- #
# Every generated `klt sim` request carries it
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_true_reaches_every_split_leg_of_every_cell(tmp_path, monkeypatch, backend):
    """Two cells, each split into two legs: four sim requests, and `klt sim`
    would upload the caller's model library with each of them. The options
    that were already supported keep their values beside it."""
    calls: list = []
    monkeypatch.setattr(sim, "run_sim", _stub_run_sim(calls))
    options = {
        "stage_model_inputs": True,
        "split_grid": 2,
        "timeout_s": 30,
        "ngspice_options": {"itl1": 400},
    }
    request = _with_models(tmp_path, _batch_request(tmp_path), options)
    path = _write_request(tmp_path, request)
    outdir = tmp_path / "o"

    characterize.run_characterize(str(path), outdir=str(outdir), backend=backend)

    generated = _generated(calls)
    assert [os.path.relpath(sim_path, outdir) for sim_path, _ in generated] == [
        os.path.join("cells", cell, leg, "sim-request.json")
        for cell in ("inv_demo", "nand2_demo")
        for leg in ("grid-1", "grid-2")
    ]
    assert {kwargs["backend"] for _, kwargs in calls} == {backend}
    for sim_path, sim_request in generated:
        assert sim_request["options"] == {
            "timeout_s": 30.0,
            "keep_artifacts": False,
            "ngspice_options": {"itl1": 400},
            "stage_model_inputs": True,
        }
        assert _staged_model_names(sim_path, sim_request, backend) == ["models.lib"]


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("with_runner_paths", [False, True])
def test_stages_pdk_relative_osdi_with_pinned_root(
    tmp_path, monkeypatch, backend, with_runner_paths
):
    """A variant object requests the submitter's binary even when its absolute
    path would tell the stager to use the runner's copy."""
    calls: list = []
    monkeypatch.setattr(sim, "run_sim", _stub_run_sim(calls))
    root = tmp_path / "pdk"
    device = _install(root)
    (root / VARIANT / "models.lib").write_text(_MODELS)
    local = tmp_path / "local.osdi"
    local.write_bytes(b"request binary")
    runner = (
        ["$PDK_ROOT/image.osdi", str(root / "baked.osdi")] if with_runner_paths else []
    )
    request = _inverter_request(
        tmp_path,
        models={"lib": "models.lib", "pdk": VARIANT, "pdk_root": str(root)},
        options={
            "stage_model_inputs": True,
            "osdi_preload": [ENTRY, *runner, local.name],
        },
    )
    path = _write_request(tmp_path, request)

    characterize.run_characterize(
        str(path), outdir=str(tmp_path / "o"), backend=backend
    )

    ((sim_path, sim_request),) = _generated(calls)
    assert _staged_model_names(sim_path, sim_request, backend) == [
        "models.lib",
        device.name,
        local.name,
    ]
    assert sim_request["options"]["osdi_preload"] == [ENTRY, *runner, str(local)]


def test_batch_checks_for_missing_variant_binary_only_when_staging(
    tmp_path, monkeypatch
):
    calls: list = []
    monkeypatch.setattr(sim, "run_sim", _stub_run_sim(calls))
    root = tmp_path / "pdk"
    (root / VARIANT / "libs.tech").mkdir(parents=True)
    request = _inverter_request(
        tmp_path,
        models={"pdk": VARIANT, "pdk_root": str(root)},
        options={"osdi_preload": [ENTRY], "stage_model_inputs": True},
    )
    outdir = tmp_path / "o"
    path = _write_request(tmp_path, request)
    with pytest.raises(
        characterize.CharacterizeError, match=r"osdi_preload\[0\].*file not found"
    ):
        characterize.run_characterize(str(path), outdir=str(outdir), backend="batch")
    assert not calls and not outdir.exists()

    request["options"]["stage_model_inputs"] = False
    path = _write_request(tmp_path, request)
    characterize.run_characterize(str(path), outdir=str(outdir), backend="batch")
    ((sim_path, sim_request),) = _generated(calls)
    assert sim_request["options"]["osdi_preload"] == [ENTRY]
    assert _staged_model_names(sim_path, sim_request) == []


@pytest.mark.parametrize("options", [{}, {"stage_model_inputs": False}])
def test_absent_or_false_leaves_staging_off(tmp_path, monkeypatch, options):
    """The default, and an explicit `false`: the generated request is the one
    generated before the option was forwarded, and nothing model-related
    would be uploaded."""
    calls: list = []
    monkeypatch.setattr(sim, "run_sim", _stub_run_sim(calls))
    request = _with_models(tmp_path, _inverter_request(tmp_path), dict(options))
    path = _write_request(tmp_path, request)

    characterize.run_characterize(
        str(path), outdir=str(tmp_path / "o"), backend="batch"
    )

    ((sim_path, sim_request),) = _generated(calls)
    assert sim_request["options"] == {
        "timeout_s": characterize.DEFAULT_TIMEOUT_S,
        "keep_artifacts": False,
    }
    assert _staged_model_names(sim_path, sim_request) == []


def test_true_reaches_a_constraint_deck(tmp_path, monkeypatch):
    """`make_deck_runner` is how every constraint (bisection) deck is run;
    its request comes from the same `_build_sim_request` as the timing leg."""
    seen = _record_sim_requests(monkeypatch)
    request = _with_models(
        tmp_path, _inverter_request(tmp_path), {"stage_model_inputs": True}
    )
    build_request, window = _build_request(tmp_path, request)
    run_deck = characterize_leg.make_deck_runner(
        work_dir=str(tmp_path / "w"),
        window=window,
        build_request=build_request,
        extract=characterize._extract_measurements,
        error_cls=characterize.CharacterizeError,
        backend="batch",
        resume=False,
        batch_shard=None,
    )
    with pytest.raises(
        characterize.CharacterizeError, match="constraint simulation failed"
    ):
        run_deck("* probe deck\n", [{"name": "c0_d", "unit": "s"}], "iter0", 1.0)
    (sim_request,) = seen
    deck = Path(sim_request["netlist"])
    assert deck.parent == tmp_path / "w" / "constraints" / "iter0"
    assert sim_request["options"]["stage_model_inputs"] is True
    assert _staged_model_names(str(deck.parent / "sim-request.json"), sim_request) == [
        "models.lib"
    ]


def test_completed_leg_is_not_reused_across_a_staging_change(tmp_path, monkeypatch):
    """`--resume` reuses a leg only for a byte-identical sim request, so a
    result measured with the runner's models is not served for a request
    that now ships its own."""
    seen: list[dict] = []

    def _run_sim(path, **kwargs):
        seen.append(json.loads(Path(path).read_text())["options"])
        return {"corners": [{"status": "pass"}]}

    monkeypatch.setattr(sim, "run_sim", _run_sim)
    staged = {"timeout_s": 10, "stage_model_inputs": True}

    _resume_leg(tmp_path, {"timeout_s": 10})
    _resume_leg(tmp_path, {"timeout_s": 10})
    assert len(seen) == 1
    _resume_leg(tmp_path, staged)
    _resume_leg(tmp_path, staged)
    assert seen == [{"timeout_s": 10}, staged]


@_SKIP_NO_NGSPICE
def test_true_reaches_every_deck_through_the_real_engine(tmp_path, monkeypatch):
    """A DFF with a constrained pin runs the timing deck and then one deck
    per bisection iteration; each request carries the switch. On the `local`
    backend `klt sim` accepts it and stages nothing, so the run is the same
    one it was."""
    example = Path(__file__).parent.parent / "examples" / "characterize"
    request = json.loads((example / "request-dff-constraints.json").read_text())
    request["grid"] = {"input_transition_ns": [0.08], "output_load_pf": [0.01]}
    request["cell"]["netlist"] = str(example / "dff.spice")
    request["models"]["lib"] = str(example / "models.lib")
    request["options"] = {"timeout_s": 600, "stage_model_inputs": True}
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    seen = _record_sim_requests(monkeypatch, fail=False)

    report = characterize.run_characterize(
        str(path), outdir=str(tmp_path / "out"), backend="local"
    )

    decks = [Path(sim_request["netlist"]) for sim_request in seen]
    assert sum("constraints" in deck.parts for deck in decks) > 1
    assert sum("constraints" not in deck.parts for deck in decks) == 1
    for sim_request in seen:
        assert sim_request["options"]["stage_model_inputs"] is True
    cell = report["cells"][0] if "cells" in report else report
    assert len(cell["constraints"]) == 4
    sim_reports = list((tmp_path / "out").rglob("sim-report.json"))
    assert len(sim_reports) == len(seen)
    for sim_report in sim_reports:
        environment = json.loads(sim_report.read_text())["environment"]
        assert "staged_model_inputs" not in environment
