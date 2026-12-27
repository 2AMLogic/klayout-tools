"""``klt lvs --backend batch`` refusals and failures (issue #10076).

Split from ``tests/test_lvs_batch.py``, whose executing ``repo`` / ``fake``
fixtures this shares, so that file stays under the 500-line ratchet: what is
refused before any S3 write, the backend selection, the caller-side knobs,
and the failures that come back from the fleet -- never a local run.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import lvs_batch as lb
from klayout_tools import sim_batch
from klayout_tools.lvs_base import LvsError
from test_lvs_batch import _batch, _doc, _local, _run
from test_lvs_batch import fake as fake
from test_lvs_batch import repo as repo


def _doc_with(repo, **changes) -> str:
    """A request document beside the ``pads`` one (so its relative paths
    resolve the same way) with ``changes`` merged into it; ``layout`` /
    ``reference`` / ``options`` merge one level deep, a ``None`` value
    removes the key."""
    body = json.loads(_doc(repo).read_text())
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(body.get(key), dict):
            body[key] = {
                k: v for k, v in {**body[key], **value}.items() if v is not None
            }
        elif value is None:
            body.pop(key, None)
        else:
            body[key] = value
    return json.dumps(body)


def _batch_inline(body: str, *extra: str) -> list[str]:
    return ["lvs", body, "--backend", "batch", "--format", "json", *extra]


def _variant(repo, **changes) -> str:
    """``_doc_with`` written to ``repo / lvs-variant.json``, since an inline
    document would resolve its relative paths against the cwd instead."""
    path = repo / "lvs-variant.json"
    path.write_text(_doc_with(repo, **changes))
    return str(path)


# --------------------------------------------------------------------------- #
# Backend selection
# --------------------------------------------------------------------------- #


def test_env_selects_batch_and_flag_overrides(repo, fake, capsys, monkeypatch) -> None:
    monkeypatch.setenv(lb.BACKEND_ENV, "batch")
    rc, report = _run(capsys, _local(repo))
    assert rc == 0 and "remote" in report["environment"]
    fake.calls.clear()
    rc, report = _run(capsys, [*_local(repo), "--backend", "local"])
    assert rc == 0 and "remote" not in report["environment"]
    assert fake.calls == []


def test_unknown_backend_value_is_refused(repo, fake, capsys, monkeypatch) -> None:
    monkeypatch.setenv(lb.BACKEND_ENV, "fleet")
    rc, error = _run(capsys, _local(repo))
    assert rc == 1
    assert (
        f"${lb.BACKEND_ENV} must be one of local, batch (got 'fleet')"
        in error["error"]["message"]
    )
    assert fake.calls == []


# --------------------------------------------------------------------------- #
# Refused before any S3 write
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"layout": {"netlist": "layout/pads.gds", "file": None}}, "layout.netlist"),
        ({"reference": {"form": "plain-element"}}, "reference.form 'plain-element'"),
        ({"engine": "netgen"}, "engine 'netgen'"),
        ({"engine": "klayout-runset"}, "engine 'klayout-runset'"),
        ({"reference": {"pdk_root": "/opt/pdk"}}, "reference.pdk_root"),
        ({"options": {"keep_extracted": True}}, "options.keep_extracted"),
        ({"reference": {"library": "mylib"}}, "reference.pdk"),
        ({"reference": {"pin_order_files": ["untracked.spice"]}}, "not tracked"),
        ({"layout": {"abstract_cell_lef": "untracked.lef"}}, "not tracked"),
        ({"bogus": 1}, "bogus"),
        ({"batch": {"hosts": 2}}, "hosts"),
        ({"omit_mismatches": "yes"}, "omit_mismatches must be a boolean"),
        (
            {"omit_net_correspondence": "yes"},
            "omit_net_correspondence must be a boolean",
        ),
        ({"portable_paths": "yes"}, "portable_paths must be a boolean"),
    ],
)
def test_unsupported_request_refused_before_any_s3_write(
    repo, fake, capsys, changes, named
) -> None:
    """Each is refused on this host (so no ``no local fallback`` job error
    and no transport call), naming the field."""
    rc, error = _run(capsys, _batch_inline(_variant(repo, **changes)))
    assert rc == 1, error
    assert named in error["error"]["message"], error["error"]["message"]
    assert "no local fallback" not in error["error"]["message"]
    assert fake.calls == []


@pytest.mark.parametrize("extra", [(), ("--omit-net-correspondence",)])
def test_null_omit_net_correspondence_refused(repo, fake, capsys, extra) -> None:
    """An explicit ``null`` is a supplied non-boolean, flag or no flag.
    (Written directly: ``_doc_with`` reads ``None`` as "remove the key".)"""
    path = repo / "lvs-variant.json"
    body = json.loads(_doc(repo).read_text())
    path.write_text(json.dumps({**body, "omit_net_correspondence": None}))
    rc, error = _run(capsys, _batch_inline(str(path), *extra))
    assert rc == 1, error
    assert "omit_net_correspondence must be a boolean" in error["error"]["message"]
    assert fake.calls == []


def test_untracked_layout_refused(repo, fake, capsys) -> None:
    rc, error = _run(
        capsys, _batch_inline(_variant(repo, layout={"file": "layout/scratch.gds"}))
    )
    assert rc == 1
    assert "not tracked by git" in error["error"]["message"]
    assert fake.calls == []


def test_input_left_out_of_the_upload_refused(repo, fake, capsys) -> None:
    rc, error = _run(capsys, _batch(repo, "--batch-exclude", "mylib.spice"))
    assert rc == 1
    assert "left out of the upload" in error["error"]["message"]
    assert fake.calls == []


def test_pdk_is_required_only_with_a_library(repo, fake, capsys, monkeypatch) -> None:
    """``reference.pdk`` selects the runner image's PDK; a pin-order library
    tracked in the checkout needs no PDK at all, and an unpublished variant
    is refused by the shared batch-config validation."""
    rc, report = _run(capsys, _batch(repo))
    assert rc == 0 and report["provenance"]["pdk"] is None
    assert "pdk_variant" not in fake.job_json
    calls = len(fake.calls)
    rc, error = _run(
        capsys, _batch_inline(_variant(repo, reference={"pdk": "no_such_pdk"}))
    )
    assert rc == 1
    assert (
        "unsupported PDK 'no_such_pdk' for the batch backend"
        in error["error"]["message"]
    )
    assert len(fake.calls) == calls


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--wait-for-capacity", "60"], "--wait-for-capacity requires --backend batch"),
        (["--batch-timeout-s", "60"], "--batch-timeout-s requires --backend batch"),
        (["--batch-root", "/tmp"], "--batch-root requires --backend batch"),
        (["--batch-include", "x"], "--batch-include requires --backend batch"),
        (["--batch-exclude", "x"], "--batch-exclude requires --backend batch"),
    ],
)
def test_batch_only_flag_refused_on_local(repo, fake, capsys, extra, message) -> None:
    rc, error = _run(capsys, [*_local(repo), *extra])
    assert rc == 1
    assert error["error"]["message"] == message


def test_check_with_explicit_batch_refused(repo, fake, capsys, tmp_path) -> None:
    report = tmp_path / "r.json"
    report.write_text("{}", encoding="utf-8")
    rc, error = _run(
        capsys,
        ["lvs", "--check", str(report), "--backend", "batch", "--format", "json"],
    )
    assert rc == 1 and "--check" in error["error"]["message"]
    assert fake.calls == []


def test_rerun_with_batch_refused_as_locally(repo, fake, capsys) -> None:
    rc, error = _run(capsys, _batch(repo, "--rerun"))
    assert rc == 1
    assert error["error"]["message"] == "--rerun requires --check <report>"
    assert fake.calls == []


@pytest.mark.parametrize("extra", [["--deck-file", "x.lylvs"], ["--deck-var", "A=1"]])
def test_runset_flags_refused_on_batch(repo, fake, capsys, extra) -> None:
    rc, error = _run(capsys, _batch(repo, *extra))
    assert rc == 1
    assert "klayout-runset" in error["error"]["message"]
    assert fake.calls == []


def test_deck_flag_fills_the_layout_deck_like_a_local_run(repo, fake, capsys) -> None:
    rc, report = _run(
        capsys, _batch_inline(_variant(repo, layout={"deck": None}), "--deck", "sky130")
    )
    assert rc == 0, report
    assert fake.runner_requests[-1]["layout"]["deck"] == "sky130"
    assert report["provenance"]["deck"]["name"] == "sky130"

    rc, error = _run(capsys, _batch(repo, "--deck", "sky130"))
    assert rc == 1
    assert "--deck conflicts with request.layout.deck" in error["error"]["message"]


def test_timeout_above_ceiling_is_refused(repo, fake, capsys) -> None:
    rc, error = _run(capsys, _batch(repo, "--batch-timeout-s", "7000"))
    assert rc == 1
    assert error["error"]["code"] == sim_batch.BATCH_JOB_CEILING_CODE
    assert error["error"]["message"].startswith(
        "backend 'batch' refused before submission: lvs job bound 7120s "
        "(--batch-timeout-s 7000 + 120s overhead) exceeds the fleet's "
        "whole-job ceiling of 3600s"
    )
    assert fake.uploads == {}
    assert fake.runner_requests == []


# --------------------------------------------------------------------------- #
# Caller-side knobs
# --------------------------------------------------------------------------- #


def test_batch_section_stripped_and_capacity_wait_reaches_launch(
    repo, fake, capsys, monkeypatch
) -> None:
    seen: list[float] = []
    real_launch = sim_batch.launch_job

    def _spy(config, job_id, **kwargs):
        seen.append(config.capacity_wait_s)
        return real_launch(config, job_id, **kwargs)

    monkeypatch.setattr(sim_batch, "launch_job", _spy)
    rc, _ = _run(
        capsys,
        _batch_inline(
            _variant(repo, batch={"capacity_wait_s": 90}), "--wait-for-capacity", "30"
        ),
    )
    assert rc == 0
    assert seen == [30.0]
    assert "batch" not in fake.runner_requests[-1]


def test_omit_mismatches_flag_travels(repo, fake, capsys) -> None:
    rc, report = _run(capsys, _batch(repo, "--omit-mismatches", stream="pads-swap-y"))
    assert rc == 3
    assert fake.runner_requests[-1]["omit_mismatches"] is True
    assert report["mismatches_omitted"] is True
    assert report["mismatches"] == []
    assert report["mismatch_count"] > 0


def test_omit_net_correspondence_flag_travels(repo, fake, capsys) -> None:
    """Issue #11147: the flag is sent as the request field, and the collected
    report's own echo is bound to it on the way back."""
    rc, report = _run(capsys, _batch(repo))
    assert rc == 0 and report["net_correspondence"]
    rows = report["net_correspondence_count"]

    rc, report = _run(capsys, _batch(repo, "--omit-net-correspondence"))
    assert rc == 0
    assert fake.runner_requests[-1]["omit_net_correspondence"] is True
    assert report["net_correspondence_omitted"] is True
    assert report["net_correspondence"] == []
    assert report["net_correspondence_count"] == rows
    assert report["mismatches_omitted"] is False


def test_false_omit_net_correspondence_is_not_sent(repo, fake, capsys) -> None:
    """A runner predating the field refuses it as unknown, and ``false`` asks
    for nothing that runner does not already do."""
    doc = _variant(repo, omit_net_correspondence=False)
    rc, report = _run(capsys, _batch_inline(doc))
    assert rc == 0, report
    assert "omit_net_correspondence" not in fake.runner_requests[-1]
    assert report["net_correspondence_omitted"] is False


def test_library_batch_normalizes_explicit_default(repo, fake) -> None:
    """The direct Python entry point must also send a legacy-compatible request."""
    request = json.loads(_doc_with(repo, omit_net_correspondence=False))
    report = lb.run_lvs_batch(request, str(repo))
    assert report["status"] == "match"
    assert report["net_correspondence"]
    assert report["net_correspondence_omitted"] is False
    assert "omit_net_correspondence" not in fake.runner_requests[-1]
    assert request["omit_net_correspondence"] is False


@pytest.mark.parametrize("value", [None, 0, "false"])
def test_library_batch_refuses_nonboolean_compaction(repo, fake, value) -> None:
    request = json.loads(_doc_with(repo))
    request["omit_net_correspondence"] = value
    with pytest.raises(LvsError, match="omit_net_correspondence must be a boolean"):
        lb.run_lvs_batch(request, str(repo))
    assert fake.calls == []


def test_deck_pin_mismatch_fails_not_clean(repo, fake, capsys) -> None:
    _, local = _run(capsys, _local(repo))
    rc, error = _run(capsys, _batch(repo, "--expect-deck-hash", "sha256:" + "0" * 64))
    assert rc == 1
    message = error["error"]["message"]
    assert "deck-hash assertion failed" in message
    assert local["provenance"]["deck"]["content_hash"] in message
    assert error["error"]["job_id"].startswith("klt-lvs-")


# --------------------------------------------------------------------------- #
# Failures from the fleet: errors, never a local run
# --------------------------------------------------------------------------- #


class _Killed(BaseException):
    """The runner's ``timeout`` killing ``klt lvs``: nothing after it runs."""


def test_launch_refusal_is_batch_error_never_local(
    repo, fake, capsys, monkeypatch
) -> None:
    def _no_local(*args, **kwargs):
        raise AssertionError("run_lvs called on the batch path")

    monkeypatch.setattr("klayout_tools.cli.lvs_cmd.run_lvs", _no_local)
    fake.failures["launch"] = fake_completed(returncode=75, stderr="no capacity")
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert error["error"]["code"] == "batch_no_capacity"
    assert "no local fallback" in error["error"]["message"]
    assert error["error"]["job_id"].startswith("klt-lvs-")


def test_runner_timeout_is_the_job_failure(
    repo, fake, capsys, monkeypatch, tmp_path
) -> None:
    out = tmp_path / "report.json"

    def _killed(*args, **kwargs):
        raise _Killed

    monkeypatch.setattr("klayout_tools.cli.lvs_cmd.run_lvs", _killed)
    fake.killed_by = (_Killed,)
    rc, error = _run(capsys, _batch(repo, "-o", str(out)))
    assert rc == 1
    assert error["error"]["code"] == "batch_job_failed"
    assert error["error"]["remote_exit_code"] == 124
    assert "no local fallback" in error["error"]["message"]
    assert not out.exists()


def test_runner_error_surfaces_as_the_job_failure(
    repo, fake, capsys, monkeypatch
) -> None:
    def _bad_deck(*args, **kwargs):
        raise LvsError("unknown extraction deck 'nope'")

    monkeypatch.setattr("klayout_tools.cli.lvs_cmd.run_lvs", _bad_deck)
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert error["error"]["code"] == "batch_job_failed"
    assert (
        "the runner's klt reported: unknown extraction deck 'nope'"
        in error["error"]["message"]
    )
    assert "no local fallback" in error["error"]["message"]


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (
            fake_completed(returncode=1, stderr="bucket unreachable"),
            "bucket unreachable",
        ),
        (OSError("no aws"), "could not be spawned: no aws"),
    ],
)
def test_transport_failure_is_an_error_naming_the_job(
    repo, fake, capsys, failure, text
) -> None:
    fake.failures["/inputs --recursive"] = failure
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert text in error["error"]["message"]
    assert "no local fallback" in error["error"]["message"]
    assert error["error"]["job_id"].startswith("klt-lvs-")


def test_text_format_keeps_the_plain_error_line(repo, fake, capsys) -> None:
    fake.failures["launch"] = fake_completed(returncode=75, stderr="no capacity")
    rc = _main_text(capsys, [str(_doc(repo)), "--backend", "batch"])
    assert rc == 1
    line = capsys.readouterr().err.strip().splitlines()[-1]
    assert line.startswith("klt lvs: batch job klt-lvs-")
    assert "no capacity" in line


def _main_text(capsys, argv: list[str]) -> int:
    from klayout_tools.cli import main

    return main(["lvs", *argv])
