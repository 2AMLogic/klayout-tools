"""Batch staged-model capture and comparison regressions."""

import json

from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _capture,
    _local_pdk,
    _run_capture_program,
    _worker_env,
    _worker_report,
)


def _staged_capture(model_inputs, closure=None, variant="sky130A"):
    doc = json.loads(_capture())
    doc["pdk"]["models_staged"] = True
    doc["pdk"]["variant"] = variant
    doc["model_inputs"] = model_inputs
    doc["model_inputs_closure"] = closure
    return json.dumps(doc)


def _staged_comparison(
    tmp_path, monkeypatch, model_inputs, client_inputs, request=None, **capture
):
    env = _worker_env(
        tmp_path,
        monkeypatch,
        {"worker_environment.json": _staged_capture(model_inputs, **capture)},
        request=request,
    )
    sb.attach_staged_model_comparison(env, client_inputs, request)
    return env["worker_environment"]


def test_staged_models_stamp_scope_and_digest_match(tmp_path, monkeypatch):
    request = _local_pdk(tmp_path, monkeypatch)
    worker = [{"name": "top.lib", "sha256": "1" * 64}]
    client = [{"name": "top.lib", "sha256": "1" * 64, "field": "lib"}]
    env = _staged_comparison(tmp_path, monkeypatch, worker, client, request)
    assert env["pdk"]["stamp_scope"] == "image"
    comparison = env["pdk_stamp_comparison"]
    assert comparison["status"] == "match"
    assert comparison["basis"] == "staged_model_inputs"
    assert comparison["client_stamp"]["stamp_scheme"] == "sources-sha256"


def test_staged_models_digest_mismatch_and_missing_warn(tmp_path, monkeypatch):
    client = [
        {"name": "a.lib", "sha256": "1" * 64},
        {"name": "b.lib", "sha256": "2" * 64},
    ]
    worker = [{"name": "a.lib", "sha256": "9" * 64}]
    comparison = _staged_comparison(tmp_path, monkeypatch, worker, client)[
        "pdk_stamp_comparison"
    ]
    assert comparison["status"] == "mismatch"
    assert comparison["differing"] == ["a.lib", "b.lib"]
    assert "warning" in comparison and "client_stamp" not in comparison


def test_staged_models_not_comparable_reasons(tmp_path, monkeypatch):
    client = [{"name": "a.lib", "sha256": "1" * 64}]
    no_worker = _staged_comparison(tmp_path, monkeypatch, None, client)
    assert no_worker["pdk_stamp_comparison"] == {
        "basis": "staged_model_inputs",
        "status": "not_comparable",
        "reason": "worker_model_inputs_unavailable",
    }
    for empty in (None, []):
        no_client = _staged_comparison(
            tmp_path, monkeypatch, [{"name": "a.lib", "sha256": "1" * 64}], empty
        )
        assert no_client["pdk_stamp_comparison"]["reason"] == (
            "client_staged_inputs_unavailable"
        )
    # A capture written by an older client: no closure digest, a 64-entry
    # sample, so more staged files than that cannot reach a verdict.
    many = [{"name": f"m{i}.lib", "sha256": "1" * 64} for i in range(65)]
    truncated = _staged_comparison(tmp_path, monkeypatch, [], many)
    assert truncated["pdk_stamp_comparison"]["reason"] == (
        "worker_model_inputs_truncated"
    )


def _sky130_closure(tmp_path, count=319):
    """``(names, client entries, input dir)`` for a staged closure of
    ``count`` model files written under ``tmp_path`` (issue #10090)."""
    import hashlib

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    names, client = [], []
    for index in range(count):
        name = f"sky130_fd_pr__nfet_01v8__tt.corner{index}.spice"
        payload = f"model {index}\n".encode()
        (inputs / name).write_bytes(payload)
        names.append(name)
        client.append(
            {
                "name": name,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "field": "lib",
                "kind": "dependency",
                "rewritten": False,
                "source_sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    return names, client, inputs


def test_staged_models_sky130_closure_reaches_match_through_capture(
    tmp_path, monkeypatch
):
    """Issue #10090: sky130's model closure is 319 files, five times the old
    64-entry worker capture, so the comparison could never reach a verdict.
    The worker now digests every staged file up to the stager's own cap and
    reports a closure digest the client recomputes; the per-file sample and
    the capture file stay bounded."""
    request = _local_pdk(tmp_path, monkeypatch)
    from klayout_tools import sim_staging

    assert sb.WORKER_CAPTURE_MODEL_INPUTS_MAX == sim_staging.MAX_STAGED_MODEL_FILES
    names, client, inputs = _sky130_closure(tmp_path)
    (tmp_path / "capture").mkdir()
    doc = _run_capture_program(
        tmp_path / "capture",
        ngspice_script=None,
        args=("", "sky130A", "1", *names),
        env={"EDA_INPUT_DIR": str(inputs)},
    )
    assert len(doc["model_inputs"]) == sb.WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX
    assert doc["model_inputs_closure"]["count"] == len(names)
    assert doc["model_inputs_closure"]["sha256"] == sb.model_inputs_closure_digest(
        (entry["name"], entry["sha256"]) for entry in client
    )
    capture_file = json.dumps(doc)
    assert len(capture_file) < sb.WORKER_CAPTURE_FILE_MAX
    assert (
        len(
            sb._worker_capture_command({"options": {"stage_model_inputs": True}}, names)
        )
        < 128 * 1024
    )

    env = _worker_env(
        tmp_path,
        monkeypatch,
        {"worker_environment.json": capture_file},
        request=request,
    )
    assert env["worker_environment"]["model_inputs_closure"]["count"] == len(names)
    assert env["runner_model_inputs"] == doc["model_inputs"]
    sb.attach_staged_model_comparison(env, client, request)
    assert env["worker_environment"]["pdk_stamp_comparison"]["status"] == "match"


def test_staged_models_closure_digest_is_order_independent():
    pairs = [("b.lib", "2" * 64), ("a.lib", "1" * 64)]
    assert sb.model_inputs_closure_digest(pairs) == sb.model_inputs_closure_digest(
        reversed(pairs)
    )
    assert sb.model_inputs_closure_digest(pairs) != sb.model_inputs_closure_digest(
        [("b.lib", "3" * 64), ("a.lib", "1" * 64)]
    )


def test_staged_models_closure_mismatch_beyond_the_sample_warns(tmp_path, monkeypatch):
    """A differing file outside the 64-entry sample is still a ``mismatch``:
    the closure digest covers it, and the report says so rather than
    naming a file the sample cannot."""
    client = [{"name": f"m{i}.lib", "sha256": "1" * 64} for i in range(100)]
    sample = [{"name": f"m{i}.lib", "sha256": "1" * 64} for i in range(64)]
    closure = {
        "count": 100,
        "sha256": sb.model_inputs_closure_digest(
            (f"m{i}.lib", "9" * 64 if i == 99 else "1" * 64) for i in range(100)
        ),
    }
    comparison = _staged_comparison(
        tmp_path, monkeypatch, sample, client, closure=closure
    )["pdk_stamp_comparison"]
    assert comparison["status"] == "mismatch"
    assert comparison["worker_file_count"] == 100
    assert "differing" not in comparison and "sample agrees" in comparison["warning"]


def test_staged_models_incomplete_client_evidence_is_not_comparable(
    tmp_path, monkeypatch
):
    """Issue #10090: a client entry without a digest used to be dropped
    before comparing, so ``[{a, sha}, {b, null}]`` against ``[{a, sha}]``
    read ``match``. Missing evidence is ``not_comparable``."""
    worker = [{"name": "a.lib", "sha256": "1" * 64}]
    closure = {
        "count": 1,
        "sha256": sb.model_inputs_closure_digest([("a.lib", "1" * 64)]),
    }
    for incomplete in (
        {"name": "b.lib", "sha256": None},
        {"name": "b.lib"},
        {"sha256": "2" * 64},
        "junk",
    ):
        client = [{"name": "a.lib", "sha256": "1" * 64}, incomplete]
        for capture in ({}, {"closure": closure}):
            comparison = _staged_comparison(
                tmp_path, monkeypatch, worker, client, **capture
            )["pdk_stamp_comparison"]
            assert comparison == {
                "basis": "staged_model_inputs",
                "status": "not_comparable",
                "reason": "client_staged_inputs_incomplete",
            }


def test_staged_models_worker_variant_differs_is_not_comparable(tmp_path, monkeypatch):
    """Issue #10090: the digest basis is bound to the job's variant like the
    stamp basis is -- a worker that ran another PDK variant never reads
    ``match``, whatever its digests say."""
    request = _local_pdk(tmp_path, monkeypatch)
    client = [{"name": "a.lib", "sha256": "1" * 64}]
    worker = [{"name": "a.lib", "sha256": "1" * 64}]
    closure = {
        "count": 1,
        "sha256": sb.model_inputs_closure_digest([("a.lib", "1" * 64)]),
    }
    for capture in ({}, {"closure": closure}):
        comparison = _staged_comparison(
            tmp_path, monkeypatch, worker, client, request, variant="sky130B", **capture
        )["pdk_stamp_comparison"]
        assert comparison["status"] == "not_comparable"
        assert comparison["reason"] == "variant_differs"
    same = _staged_comparison(
        tmp_path, monkeypatch, worker, client, request, closure=closure
    )["pdk_stamp_comparison"]
    assert same["status"] == "match"


def test_staged_models_worker_null_digest_stays_mismatch(tmp_path, monkeypatch):
    """A worker entry whose digest is missing is a ``mismatch`` by name, with
    or without a closure digest beside it."""
    client = [{"name": "a.lib", "sha256": "1" * 64}]
    agreeing = {
        "count": 1,
        "sha256": sb.model_inputs_closure_digest([("a.lib", "1" * 64)]),
    }
    for capture in ({}, {"closure": agreeing}):
        comparison = _staged_comparison(
            tmp_path,
            monkeypatch,
            [{"name": "a.lib", "sha256": None}],
            client,
            **capture,
        )["pdk_stamp_comparison"]
        assert comparison["status"] == "mismatch"
        assert comparison["differing"] == ["a.lib"]


def test_non_staged_comparison_unchanged_by_staged_attach(tmp_path, monkeypatch):
    env = _worker_env(tmp_path, monkeypatch, {"worker_environment.json": _capture()})
    before = json.loads(json.dumps(env["worker_environment"]["pdk_stamp_comparison"]))
    sb.attach_staged_model_comparison(env, [{"name": "a", "sha256": "1" * 64}], None)
    assert env["worker_environment"]["pdk_stamp_comparison"] == before
    assert env["worker_environment"]["pdk"]["stamp_scope"] == "executed"


def test_text_summary_prints_pdk_stamp_basis(capsys):
    from klayout_tools.cli.sim_cmd import _print_worker_pdk

    _print_worker_pdk(
        _worker_report({"status": "match", "basis": "staged_model_inputs"}, True)
    )
    assert capsys.readouterr().out.splitlines()[0] == (
        "pdk_stamp: match [basis: staged_model_inputs]"
    )
