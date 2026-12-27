"""``klt sim --dry-run`` of an ihp-sg13g2 ``monte_carlo.instances`` request on
an off-host backend (issue #11404).

Instance-parameter mode is local-only: a real run on ``remote``/``batch`` is
refused (``test_sim_mismatch_gate_sg13g2`` pins that). A dry run forwards
nothing, so its verdict must not depend on the backend the host happens to
configure: it validates and expands the request as a local run would, exits 0,
and says in ``diagnostics[]`` that a real run would be refused.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim, sim_staging
from klayout_tools import sim_mismatch_gate as gate
from klayout_tools.cli import main
from test_sim_mismatch_gate_sg13g2 import SG13_NETLIST, _sg13g2_pdk

REFUSAL = "request.monte_carlo.instances is only supported on local backends"


def _request(
    tmp_path, monkeypatch, netlist=SG13_NETLIST, samples: int = 2, **instances
) -> str:
    """The sg13g2 fixture of ``test_sim_mismatch_gate_sg13g2``, with its PDK
    found through ``$PDK_ROOT`` rather than ``models.pdk_root``: a host
    ``pdk_root`` is itself refused for ``batch`` (a separate preflight, see
    ``test_batch_dry_run_preflights_still_run``)."""
    monkeypatch.setenv("PDK_ROOT", str(_sg13g2_pdk(tmp_path)))
    monkeypatch.delenv("KLT_SIM_BACKEND", raising=False)
    (tmp_path / "body.spice").write_text(netlist)
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "models": {
                    "pdk": "ihp-sg13g2",
                    "lib": "libs.tech/ngspice/models/cornerMOSlv.lib",
                },
                "corners": {"process": ["mos_tt_mismatch"]},
                "monte_carlo": {
                    "n": samples,
                    "seed": 1,
                    "vary": "mismatch",
                    "instances": instances,
                },
                "analysis": {"kind": "op"},
            }
        )
    )
    return str(path)


def _refusals(report: dict) -> list[dict]:
    return [
        d
        for d in report.get("diagnostics", ())
        if d["code"] == gate.OFFHOST_REFUSAL_CODE
    ]


def test_env_batch_dry_run_expands_as_local_does_and_reports_the_refusal(
    tmp_path, monkeypatch
):
    request = _request(tmp_path, monkeypatch, exclude=["xm1"])

    monkeypatch.setenv("KLT_SIM_BACKEND", "local")
    local = sim.run_sim(request, dry_run=True)
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")
    batch = sim.run_sim(request, dry_run=True)

    assert (batch["status"], batch["backend"], batch["dry_run"]) == (
        "valid",
        "batch",
        True,
    )
    # the same corner/seed expansion and the same gating report as locally
    assert batch["units"] == local["units"] and len(batch["units"]) == 2
    assert batch["monte_carlo"] == local["monte_carlo"]
    assert batch["monte_carlo"]["instance_mismatch"]["switch"] == "mm_ok"
    assert _refusals(local) == []
    (refusal,) = _refusals(batch)
    assert refusal["severity"] == "warning"
    assert refusal["backend"] == "batch"
    # the message carries the refusal a real run raises, verbatim
    assert (
        REFUSAL in refusal["message"] and "(got backend 'batch')" in refusal["message"]
    )


def test_batch_dry_run_gates_with_the_resolved_pdk_root(tmp_path, monkeypatch):
    from unittest.mock import patch

    from klayout_tools import sim_mismatch_closure
    from test_sim import _isolate_pdk_search

    request = _request(tmp_path, monkeypatch, exclude=["xm1"])
    root = tmp_path / "pdk"
    _isolate_pdk_search(monkeypatch, [root])
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "other"))

    with patch.object(
        sim_mismatch_closure, "flatten", wraps=sim_mismatch_closure.flatten
    ) as flatten:
        report = sim.run_sim(request, dry_run=True, backend="batch")

    flatten.assert_called_once()
    assert flatten.call_args.kwargs["pdk_root"] == str(root)
    assert flatten.call_args.kwargs["offhost"] is False
    assert _refusals(report)[0]["backend"] == "batch"


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_explicit_offhost_backend_dry_runs_like_the_env_sourced_one(
    tmp_path, monkeypatch, backend
):
    """An explicit ``--backend batch|remote --dry-run`` is treated the same
    way: nothing is forwarded either way (documented choice)."""
    request = _request(tmp_path, monkeypatch, exclude=["xm1"])

    report = sim.run_sim(request, dry_run=True, backend=backend)

    assert report["backend"] == backend
    (refusal,) = _refusals(report)
    assert refusal["backend"] == backend
    assert f"(got backend {backend!r})" in refusal["message"]


def test_local_and_wrapper_mode_dry_runs_carry_no_refusal(tmp_path, monkeypatch):
    request = _request(tmp_path, monkeypatch, exclude=["xm1"])
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")

    local = sim.run_sim(request, dry_run=True, backend="local")
    assert _refusals(local) == [] and local["backend"] == "local"

    # wrapper mode (sky130) really does ship, so batch has nothing to refuse
    with open(request) as handle:
        wrapper = dict(json.load(handle), models={"pdk": "sky130A"})
    del wrapper["corners"]  # no process section, so no model library to resolve
    (tmp_path / "wrapper.json").write_text(json.dumps(wrapper))
    report = sim.run_sim(str(tmp_path / "wrapper.json"), dry_run=True)
    assert report["backend"] == "batch"
    assert _refusals(report) == []


def test_text_dry_run_prints_the_refusal(tmp_path, monkeypatch, capsys):
    request = _request(tmp_path, monkeypatch, exclude=["xm1"])
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")

    assert main(["sim", request, "--dry-run", "--format", "text"]) == 0

    rows = capsys.readouterr().out.rstrip("\n").split("\n")
    assert (
        rows[0] == "klt sim --dry-run: valid (2 unit(s), engine=ngspice, backend=batch)"
    )
    (diagnostic,) = (row for row in rows if "monte_carlo_instances_offhost" in row)
    assert diagnostic.startswith(
        "  diagnostic: warning monte_carlo_instances_offhost - "
    )
    assert REFUSAL in diagnostic


def test_one_unit_dry_run_still_reports_the_refusal_the_real_run_raises(
    tmp_path, monkeypatch
):
    """The single-unit rule moves a one-unit run under a host default onto
    this host, so the plan's ``backend`` reads ``local``; the real run's gate
    resolved before that rule and is refused anyway, as before."""
    request = _request(tmp_path, monkeypatch, samples=1, exclude=["xm1"])
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")

    report = sim.run_sim(request, dry_run=True)

    assert (report["backend"], report["unit_count"]) == ("local", 1)
    (refusal,) = _refusals(report)
    assert refusal["backend"] == "batch"
    with pytest.raises(sim.SimError, match="only supported on local backends"):
        sim.run_sim(request)


@pytest.mark.parametrize(
    ("env", "backend"),
    [("batch", None), (None, "batch"), (None, "remote")],
)
def test_real_runs_are_still_refused_before_anything_is_staged(
    tmp_path, monkeypatch, env, backend
):
    request = _request(tmp_path, monkeypatch, exclude=["xm1"])
    if env:
        monkeypatch.setenv("KLT_SIM_BACKEND", env)

    def unexpected_stage(*args, **kwargs):
        raise AssertionError("the refusal must precede staging")

    monkeypatch.setattr(sim_staging, "stage_sim_job", unexpected_stage)
    with pytest.raises(sim.SimError, match="only supported on local backends"):
        sim.run_sim(request, backend=backend)


_REQUEST_ERRORS = {
    "glob-matching-nothing": (
        SG13_NETLIST,
        {"exclude": ["xq*"]},
        "matches no top-level X instance",
    ),
    "unselected-instance-without-mm_ok": (
        SG13_NETLIST.replace(
            ".end\n",
            "XU1 d 0 userblk\n.subckt userblk a b foo=1\nR1 a b 1k\n.ends\n.end\n",
        ),
        {"include": ["xm1"]},
        "'userblk' declares no such parameter",
    ),
}


@pytest.mark.parametrize("request_error", tuple(_REQUEST_ERRORS))
def test_request_errors_still_fail_the_batch_dry_run_as_they_do_locally(
    tmp_path, monkeypatch, request_error
):
    netlist, instances, message = _REQUEST_ERRORS[request_error]
    request = _request(tmp_path, monkeypatch, netlist=netlist, **instances)

    with pytest.raises(sim.SimError, match=message) as local:
        sim.run_sim(request, dry_run=True)
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")
    with pytest.raises(sim.SimError, match=message) as batch:
        sim.run_sim(request, dry_run=True)

    assert str(batch.value) == str(local.value)


def test_batch_dry_run_preflights_still_run(tmp_path, monkeypatch):
    """The deferral lifts only the gate's own refusal: the batch dry run
    still stages the closure (``models.pdk_root`` on the submitting host is
    refused) and still assesses the job ceiling."""
    from test_sim_mismatch_gate_sg13g2 import _sg13g2_request

    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")
    assessed = []
    monkeypatch.setattr(
        sim, "dry_run_job_ceiling", lambda *a, **kw: assessed.append(a) or (None, None)
    )
    request = _sg13g2_request(tmp_path, instances={"exclude": ["xm1"]})

    with pytest.raises(sim.SimError, match="models.pdk_root") as refused:
        sim.run_sim(request, dry_run=True)

    assert refused.value.code == "models_pdk_root_host_path"
    assert len(assessed) == 1


def test_batch_set_dry_run_still_refuses_the_member(tmp_path, monkeypatch, capsys):
    """``--batch-set`` is the all-or-nothing submit preflight: a member the
    batch submit would refuse fails its dry run, as before."""
    from test_sim_mismatch_gate_sg13g2 import _sg13g2_request

    request = str(_sg13g2_request(tmp_path, instances={"exclude": ["xm1"]}))

    code = main(
        [
            "sim",
            "--batch-set",
            request,
            "--dry-run",
            "-o",
            str(tmp_path / "out"),
            "--format",
            "json",
        ]
    )

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "batch_set_preflight_failed"
    assert REFUSAL in error["message"]


# --- the gate module's own contract --------------------------------------------


def test_resolve_gate_dry_run_defers_the_offhost_refusal():
    assert gate.resolve_gate(
        "ihp-sg13g2", backend="batch", offhost=True, explicit_points=False, dry_run=True
    ) == (None, "mm_ok")
    # a shard's worker request is refused either way: it never reaches a dry run
    with pytest.raises(gate.GateError, match="only supported on local backends"):
        gate.resolve_gate(
            "ihp-sg13g2",
            backend="local-parallel",
            offhost=False,
            explicit_points=True,
            dry_run=True,
        )


def test_deferred_refusal_is_only_instance_parameter_mode_offhost():
    refusal = gate.deferred_refusal("mm_ok", backend="remote", offhost=True)

    assert refusal == {
        "severity": "warning",
        "code": "monte_carlo_instances_offhost",
        "message": (
            "a real run would be refused before anything is uploaded: "
            + gate.local_only_refusal("remote")
            + ". This --dry-run validated and gated the request as a local run "
            "would (nothing is forwarded); run it with --backend local to simulate"
        ),
        "backend": "remote",
    }
    assert gate.local_only_refusal("remote").startswith(REFUSAL)
    assert gate.deferred_refusal("mm_ok", backend="local", offhost=False) is None
    # wrapper mode resolves no instance parameter, on or off host
    assert gate.deferred_refusal(None, backend="batch", offhost=True) is None
