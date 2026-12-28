"""``--submit-only`` / ``--attach`` carry the parasitic-free third leg
(``--device-only-leg``, issue #9558).

The leg used to be refused with ``pex_async_unsupported`` because it called
``run_sim`` directly, so a three-leg run had no collect-later form. It now
rides the same ``AsyncLegs`` router as the schematic and extracted legs: the
submit manifest records it as a third leg per testbench (``side:
"device-only"``) and ``--attach`` collects it into the same report a blocking
run builds.

Split out of ``test_pex.py`` to keep that file under its size ceiling
(``file-size-baseline.json``).
"""

# ruff: noqa: F811  (imported pytest fixture is used as a test argument)

from __future__ import annotations

import json
import os

import pytest

from klayout_tools.cli import main
from klayout_tools.pex import PexError, run_pex
from test_pex import (
    _async_inputs,
    _leg_report,
    _write_request,
    _write_schematic_dut,
    _write_testbench,
    resistor_layout,  # noqa: F401  (pytest fixture)
)

_SIDES = ("schematic", "extracted", "device-only")
#: Each leg's own measurement: device-only vs schematic is +25 %, extracted
#: vs device-only +60 %, and `(1.25 * 1.6 - 1) * 100` is the row's +100 %.
_VALUE = {"schematic": 1.0, "extracted": 2.0, "device-only": 1.25}
_MEASURED = ["schematic", "extracted"]
#: The one-testbench manifest's legs, in submission order, as
#: ``(testbench, side, job)``.
_THREE_LEGS = [
    ("00-request", "schematic", "job-schematic"),
    ("00-request", "extracted", "job-extracted"),
    ("00-request", "device-only", "job-device-only"),
]


def _two_testbenches(tmp_path):
    """Two testbench requests that ``.include`` one shared schematic DUT, in
    separate directories (``00-request`` and ``01-request``)."""
    second = tmp_path / "second"
    second.mkdir()
    dut = _write_schematic_dut(tmp_path / "schematic_dut.spice")
    return [
        str(
            _write_request(
                tmp_path / "request.json", _write_testbench(tmp_path / "tb.spice", dut)
            )
        ),
        str(
            _write_request(
                second / "request.json", _write_testbench(second / "tb.spice", dut)
            )
        ),
    ]


def _fake_leg_sim(
    monkeypatch, calls, *, fail_submit=frozenset(), fail_attach=frozenset()
):
    """A ``run_sim`` stub that tells the legs apart by the ``artifacts_dir``
    ``run_pex`` hands it (its basename is the leg's side) and records every
    call as ``(request file name, keyword arguments)``.

    The ``n``-th submit of a side named in ``fail_submit`` and any attach of
    a side in ``fail_attach`` raise ``SimError``; every other call submits
    (``job-<side>``) or returns the side's own one-corner report.
    """
    import klayout_tools.pex as pex_module
    from klayout_tools.sim import SimError

    submitted = {side: 0 for side in _SIDES}

    def _fake_run_sim(request_path, **kwargs):
        side = os.path.basename(kwargs["artifacts_dir"])
        calls.append((os.path.basename(request_path), kwargs))
        if kwargs.get("submit_only"):
            submitted[side] += 1
            if (side, submitted[side]) in fail_submit:
                raise SimError("submit cut off", code="batch_client_interrupted")
            return {"status": "submitted", "job_id": f"job-{side}", "unit_count": 1}
        if side in fail_attach and kwargs.get("attach_job_id"):
            raise SimError(f"{side} leg failed to collect", code="batch_job_failed")
        return _leg_report(_VALUE[side])

    monkeypatch.setattr(pex_module, "run_sim", _fake_run_sim)


def _sides(calls):
    """The sides ``run_sim`` was called for, in call order."""
    return [os.path.basename(kwargs["artifacts_dir"]) for _, kwargs in calls]


def _legs(report):
    return [(leg["testbench"], leg["side"], leg["attach"]) for leg in report["legs"]]


def _submit(tmp_path, resistor_layout, requests, **extra):
    """Submit ``requests`` (a list, or one path) into ``<tmp>/art``; the
    manifest's directory and the ``submitted`` payload."""
    outdir = tmp_path / "art"
    report = run_pex(
        resistor_layout,
        requests if isinstance(requests, list) else [requests],
        "sky130",
        artifacts_dir=str(outdir),
        backend="batch",
        submit_only=True,
        **extra,
    )
    return outdir, report


def _attach(resistor_layout, requests, manifest, **extra):
    return run_pex(
        resistor_layout,
        requests if isinstance(requests, list) else [requests],
        "sky130",
        artifacts_dir=str(manifest.parent),
        backend="batch",
        attach=str(manifest),
        **extra,
    )


def _cli_submit(tmp_path, resistor_layout, request, *extra):
    return main(
        [
            "pex",
            str(resistor_layout),
            request,
            "--deck",
            "sky130",
            "--backend",
            "batch",
            "--submit-only",
            "--outdir",
            str(tmp_path / "art"),
            "--format",
            "json",
            *extra,
        ]
    )


# --------------------------------------------------------------------------- #
# `--submit-only`
# --------------------------------------------------------------------------- #


def test_run_pex_submit_only_device_only_leg_submits_third_leg(
    tmp_path, resistor_layout, monkeypatch
):
    """Issue #9558: the parasitic-free leg is submitted like the two measured
    legs and recorded in the manifest with ``side: "device-only"``."""
    calls = []
    _fake_leg_sim(monkeypatch, calls)
    outdir, report = _submit(
        tmp_path, resistor_layout, _async_inputs(tmp_path), device_only_leg=True
    )

    assert report["status"] == "submitted"
    assert report["leg_count"] == 3
    assert _legs(report) == _THREE_LEGS
    assert _sides(calls) == list(_SIDES)
    assert all(kwargs["submit_only"] for _, kwargs in calls)
    assert calls[-1][0] == "00-request.device-only-request.json"
    manifest = json.loads((outdir / "pex-submit.json").read_text())
    assert manifest["legs"] == report["legs"]
    assert manifest["complete"] is True
    assert "delta" not in report


def test_run_pex_submit_only_without_device_only_leg_still_submits_two_legs(
    tmp_path, resistor_layout, monkeypatch
):
    """A run without the flag records the same two legs as before."""
    calls = []
    _fake_leg_sim(monkeypatch, calls)
    _, report = _submit(tmp_path, resistor_layout, _async_inputs(tmp_path))

    assert report["leg_count"] == 2
    assert [leg["side"] for leg in report["legs"]] == _MEASURED
    assert _sides(calls) == _MEASURED


def test_run_pex_submit_only_device_only_leg_submit_failure_is_fatal(
    tmp_path, resistor_layout, monkeypatch
):
    """A *submit* failure of the third leg is not swallowed the way a failed
    simulation is: no half-submitted run is reported as ``submitted``."""
    _fake_leg_sim(monkeypatch, [], fail_submit={("device-only", 1)})
    outdir = tmp_path / "art"
    with pytest.raises(PexError) as err:
        run_pex(
            resistor_layout,
            [_async_inputs(tmp_path)],
            "sky130",
            artifacts_dir=str(outdir),
            backend="batch",
            submit_only=True,
            device_only_leg=True,
        )
    assert err.value.code == "batch_client_interrupted"
    assert "device-only-side submit failed" in str(err.value)
    partial = json.loads((outdir / "pex-submit.json").read_text())
    assert partial["complete"] is False
    assert [leg["side"] for leg in partial["legs"]] == _MEASURED


# --------------------------------------------------------------------------- #
# Interrupted submit: replay (#4686) for the third leg
# --------------------------------------------------------------------------- #


def test_run_pex_submit_only_device_only_leg_resumes_only_the_missing_leg(
    tmp_path, resistor_layout, monkeypatch
):
    """A submit cut off before the device-only leg leaves the two measured
    legs recorded; the re-run submits only the device-only leg, and attach is
    refused by name until it is in."""
    calls = []
    _fake_leg_sim(monkeypatch, calls, fail_submit={("device-only", 1)})
    request = _async_inputs(tmp_path)
    kwargs = dict(device_only_leg=True)

    with pytest.raises(PexError):
        _submit(tmp_path, resistor_layout, request, **kwargs)
    outdir = tmp_path / "art"
    manifest = outdir / "pex-submit.json"
    partial = json.loads(manifest.read_text())
    assert partial["complete"] is False
    assert [leg["side"] for leg in partial["legs"]] == _MEASURED

    with pytest.raises(PexError) as err:
        _attach(resistor_layout, request, manifest, **kwargs)
    assert err.value.code == "pex_manifest_incomplete"
    assert "00-request/device-only" in str(err.value)

    calls.clear()
    report = _submit(tmp_path, resistor_layout, request, **kwargs)[1]
    assert _sides(calls) == ["device-only"]
    assert _legs(report) == _THREE_LEGS
    assert json.loads(manifest.read_text())["complete"] is True


def test_run_pex_submit_only_adds_device_only_leg_to_a_finished_two_leg_manifest(
    tmp_path, resistor_layout, monkeypatch
):
    """The recovery the refusal names: re-running ``--submit-only`` with
    ``--device-only-leg`` over a complete two-leg manifest keeps the two
    recorded jobs and submits only the device-only leg."""
    calls = []
    _fake_leg_sim(monkeypatch, calls)
    request = _async_inputs(tmp_path)
    outdir, _ = _submit(tmp_path, resistor_layout, request)
    calls.clear()

    report = _submit(tmp_path, resistor_layout, request, device_only_leg=True)[1]

    assert _sides(calls) == ["device-only"]
    assert _legs(report) == _THREE_LEGS
    assert json.loads((outdir / "pex-submit.json").read_text())["complete"] is True


def test_run_pex_submit_only_rerun_without_the_flag_refuses_a_three_leg_manifest(
    tmp_path, resistor_layout, monkeypatch
):
    """The reverse mismatch on a resume: an interrupted three-leg submit that
    already recorded a device-only leg is never finished as a two-leg run."""
    calls = []
    # Legs go testbench by testbench, so the second schematic submit is the
    # fourth: the first testbench's three legs are already on record.
    _fake_leg_sim(monkeypatch, calls, fail_submit={("schematic", 2)})
    requests = _two_testbenches(tmp_path)
    outdir = tmp_path / "art"
    kwargs = dict(artifacts_dir=str(outdir), backend="batch", submit_only=True)

    with pytest.raises(PexError):
        run_pex(resistor_layout, requests, "sky130", device_only_leg=True, **kwargs)
    partial = json.loads((outdir / "pex-submit.json").read_text())
    assert [leg["side"] for leg in partial["legs"]] == list(_SIDES)

    with pytest.raises(PexError) as err:
        run_pex(resistor_layout, requests, "sky130", **kwargs)
    assert err.value.code == "resume_fingerprint_mismatch"
    assert "--device-only-leg" in str(err.value)

    report = run_pex(
        resistor_layout, requests, "sky130", device_only_leg=True, **kwargs
    )
    assert [leg["side"] for leg in report["legs"]] == list(_SIDES) * 2
    assert json.loads((outdir / "pex-submit.json").read_text())["complete"] is True


# --------------------------------------------------------------------------- #
# `--attach`
# --------------------------------------------------------------------------- #


def test_run_pex_attach_device_only_leg_equals_synchronous_run(
    tmp_path, resistor_layout, monkeypatch
):
    """Issue #9558: attach collects the third leg and builds the report a
    blocking run builds, device-only split included."""
    calls = []
    _fake_leg_sim(monkeypatch, calls)
    request = _async_inputs(tmp_path)
    sync = run_pex(
        resistor_layout,
        [request],
        "sky130",
        artifacts_dir=str(tmp_path / "art"),
        device_only_leg=True,
    )
    outdir, _ = _submit(tmp_path, resistor_layout, request, device_only_leg=True)
    calls.clear()

    attached = _attach(
        resistor_layout, request, outdir / "pex-submit.json", device_only_leg=True
    )

    assert _sides(calls) == list(_SIDES)
    assert [kwargs["attach_job_id"] for _, kwargs in calls] == [
        job for _, _, job in _THREE_LEGS
    ]
    assert attached == sync
    (row,) = attached["delta"]
    assert row["device_only_value"] == 1.25
    assert row["representation_delta_pct"] == 25.0
    assert row["parasitic_delta_pct"] == 60.0
    assert row["device_only_status"] == "pass"
    assert row["delta_pct"] == 100.0
    assert attached["device_only_netlist_sha256"].startswith("sha256:")
    assert attached["device_cards_match"] is True


def test_run_pex_attach_with_device_only_leg_refuses_a_two_leg_manifest(
    tmp_path, resistor_layout, monkeypatch
):
    """A manifest submitted without the third leg cannot serve an attach that
    asks for it: refused by name, and nothing is simulated to fill the gap."""
    calls = []
    _fake_leg_sim(monkeypatch, calls)
    request = _async_inputs(tmp_path)
    outdir, _ = _submit(tmp_path, resistor_layout, request)
    calls.clear()

    with pytest.raises(PexError) as err:
        _attach(
            resistor_layout, request, outdir / "pex-submit.json", device_only_leg=True
        )

    assert err.value.code == "pex_manifest_incomplete"
    assert "00-request/device-only" in str(err.value)
    assert calls == []


def test_run_pex_attach_without_device_only_leg_refuses_a_three_leg_manifest(
    tmp_path, resistor_layout, monkeypatch
):
    """The reverse: an attach that drops ``--device-only-leg`` would silently
    collect two of three legs, so the flag mismatch is refused."""
    calls = []
    _fake_leg_sim(monkeypatch, calls)
    request = _async_inputs(tmp_path)
    outdir, _ = _submit(tmp_path, resistor_layout, request, device_only_leg=True)
    calls.clear()

    with pytest.raises(PexError) as err:
        _attach(resistor_layout, request, outdir / "pex-submit.json")

    assert err.value.code == "resume_fingerprint_mismatch"
    assert "--device-only-leg" in str(err.value)
    assert calls == []


def test_run_pex_attach_device_only_leg_failure_nulls_only_its_fields(
    tmp_path, resistor_layout, monkeypatch
):
    """A device-only leg that fails to collect on attach costs only the
    device-only fields, exactly as a failed simulation does in a blocking
    run, and is recorded the same way (issue #10787)."""
    calls = []
    _fake_leg_sim(monkeypatch, calls, fail_attach={"device-only"})
    request = _async_inputs(tmp_path)
    outdir, _ = _submit(tmp_path, resistor_layout, request, device_only_leg=True)

    report = _attach(
        resistor_layout, request, outdir / "pex-submit.json", device_only_leg=True
    )

    (row,) = report["delta"]
    assert row["device_only_value"] is None
    assert row["representation_delta_pct"] is None
    assert row["parasitic_delta_pct"] is None
    assert row["device_only_status"] == "error"
    assert (row["schematic_value"], row["extracted_value"]) == (1.0, 2.0)
    assert row["delta_pct"] == 100.0
    assert row["status"] == "pass"
    assert report["status"] == "pass"
    assert "device_only_netlist_sha256" in report
    assert report["backend_failure"]["side"] == "device-only"
    assert report["backend_failure"]["code"] == "batch_job_failed"
    assert report["testbenches"][0]["sides"]["device_only"] is None


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def test_cli_pex_submit_only_device_only_leg_emits_three_leg_payload(
    tmp_path, resistor_layout, monkeypatch, capsys
):
    _fake_leg_sim(monkeypatch, [])
    request = _async_inputs(tmp_path)

    code = _cli_submit(tmp_path, resistor_layout, request, "--device-only-leg")

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "submitted"
    assert payload["leg_count"] == 3
    assert [leg["side"] for leg in payload["legs"]] == list(_SIDES)


def test_cli_pex_bare_attach_collects_the_device_only_leg(
    tmp_path, resistor_layout, monkeypatch, capsys
):
    """A bare ``--attach`` takes ``device_only_leg`` from the recorded
    request, so the third leg is collected without repeating the flag."""
    calls = []
    _fake_leg_sim(monkeypatch, calls)
    request = _async_inputs(tmp_path)
    assert _cli_submit(tmp_path, resistor_layout, request, "--device-only-leg") == 0
    capsys.readouterr()
    manifest = tmp_path / "art" / "pex-submit.json"
    assert json.loads(manifest.read_text())["request"]["device_only_leg"] is True
    calls.clear()

    code = main(["pex", "--attach", str(manifest), "--format", "json"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert _sides(calls) == list(_SIDES)
    (row,) = report["delta"]
    assert row["device_only_value"] == 1.25
    assert row["parasitic_delta_pct"] == 60.0


def test_cli_pex_attach_device_only_leg_failure_exits_4(
    tmp_path, resistor_layout, monkeypatch, capsys
):
    """The failed third leg fails the run on the CLI too, naming its cause
    (issue #10787); `status` still grades the two measured legs."""
    _fake_leg_sim(monkeypatch, [], fail_attach={"device-only"})
    request = _async_inputs(tmp_path)
    assert _cli_submit(tmp_path, resistor_layout, request, "--device-only-leg") == 0
    capsys.readouterr()

    code = main(
        [
            "pex",
            str(resistor_layout),
            request,
            "--deck",
            "sky130",
            "--backend",
            "batch",
            "--attach",
            str(tmp_path / "art" / "pex-submit.json"),
            "--device-only-leg",
            "--outdir",
            str(tmp_path / "art"),
            "--format",
            "json",
        ]
    )

    assert code == 4
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["status"] == "pass"
    assert report["delta"][0]["device_only_status"] == "error"
    assert "device-only leg of testbench" in captured.err
    assert "batch_job_failed" in captured.err
