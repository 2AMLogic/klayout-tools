"""``klt yield --check``: re-hash a committed yield report's recorded inputs
(issue #10807).

Two tiers, split as in ``tests/test_yield.py``:

- The **check** tier needs no `klt_yield_native` build and always runs:
  ``klt yield --check REPORT`` re-hashes the files the report names and
  compares them with the digests it recorded -- no statistics run. Its
  reports are committed by hand, from the digests ``hashlib`` computes here,
  so the checker is never tested against its own arithmetic.
- The **recording** tier asserts the payload ``run_yield`` writes; it needs
  the statistics core and is skipped (with a reason) where the extension is
  not built. ``test_writer_and_checker_round_trip`` ties the two together:
  the hand-committed shape is the writer's own.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import os
import shlex
import sys
from pathlib import Path

import pytest

from klayout_tools import yield_analysis
from klayout_tools.cli import main
from klayout_tools.yield_analysis import YieldError, run_yield
from klayout_tools.yield_report_check import check_yield_report

requires_native = pytest.mark.skipif(
    importlib.util.find_spec("klt_yield_native") is None,
    reason=(
        "klt_yield_native is not built -- run `maturin develop --release` in "
        "native/yield/ (or `uv sync --group yield`); see "
        "docs/cli/yield.md#building-the-native-extension"
    ),
)

_SAMPLES = {
    "measurements": [
        {
            "name": "vref",
            "unit": "V",
            "samples": [1.0, 1.1, 0.9, 1.2],
            "limits": {"min": 0.5, "max": 1.5},
        }
    ]
}
_LIMITS = {"measurements": {"vref": {"min": 0.5, "max": 1.5}}}


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _inputs(tmp_path: Path, *, gzipped=False, with_limits=True) -> tuple[Path, Path]:
    """Write the samples (and limits) documents; return ``(samples, limits)``
    -- ``limits`` is ``None`` without ``with_limits``."""
    raw = json.dumps(_SAMPLES).encode()
    samples = tmp_path / "samples.json"
    samples.write_bytes(gzip.compress(raw) if gzipped else raw)
    limits = None
    if with_limits:
        limits = tmp_path / "limits.json"
        limits.write_text(json.dumps(_LIMITS))
    return samples, limits


def _commit(
    path: Path,
    samples: Path,
    limits: Path | None,
    *,
    recorded=("samples_sha256", "limits_sha256"),
) -> str:
    """Write a yield report shaped like ``klt yield``'s and return its path.

    ``recorded`` names the input digests the report carries: by default both
    (a report's limits digest when it has a limits file); ``()`` is every
    report written before #10807."""
    report = {
        "schema_version": 1,
        "samples": str(samples),
        "limits": str(limits) if limits is not None else None,
        "source": {"kind": "sample-set", "sample_count": 4},
        "status": "pass",
        "measurement_count": 1,
        "measurements": [],
    }
    if "samples_sha256" in recorded:
        report["samples_sha256"] = _digest(samples.read_bytes())
    if limits is not None and "limits_sha256" in recorded:
        report["limits_sha256"] = _digest(limits.read_bytes())
    path.write_text(json.dumps(report))
    return str(path)


def _rewrite(path: str, **fields) -> None:
    report = json.loads(Path(path).read_text())
    report.update(fields)
    Path(path).write_text(json.dumps(report))


def _check_json(capsys, *argv):
    """``klt yield --check ... --format json`` as ``(exit code, payload)``."""
    code = main(["yield", "--check", *argv, "--format", "json"])
    captured = capsys.readouterr()
    assert captured.err == ""
    return code, json.loads(captured.out)


def _failed(result: dict) -> dict:
    (check,) = [c for c in result["checks"] if not c["match"]]
    return check


# --------------------------------------------------------------------------- #
# Recording: the payload carries the digest of the exact bytes parsed
# --------------------------------------------------------------------------- #


@requires_native
@pytest.mark.parametrize("gzipped", [False, True])
@pytest.mark.parametrize("with_limits", [False, True])
def test_report_records_the_digest_of_the_bytes_it_parsed(
    tmp_path, gzipped, with_limits
):
    samples, limits = _inputs(tmp_path, gzipped=gzipped, with_limits=with_limits)
    payload = run_yield(str(samples), limits_path=str(limits) if limits else None)
    # The digest is of the file as stored: a gzip input is hashed compressed,
    # the same bytes `--check` and `klt signoff` re-hash.
    assert payload["samples_sha256"] == _digest(samples.read_bytes())
    if gzipped:
        assert payload["samples_sha256"] != _digest(json.dumps(_SAMPLES).encode())
    expected = _digest(limits.read_bytes()) if limits else None
    assert payload["limits_sha256"] == expected


@requires_native
def test_writer_and_checker_round_trip(tmp_path):
    """The hand-committed shape above is the writer's own: a report `klt
    yield` writes re-hashes clean, with and without `--limits`."""
    samples, limits = _inputs(tmp_path)
    for limits_path in (str(limits), None):
        payload = run_yield(str(samples), limits_path=limits_path)
        assert payload["limits_sha256"] == (
            _digest(limits.read_bytes()) if limits_path else None
        )
        report = tmp_path / "yield.json"
        report.write_text(json.dumps(payload))
        assert check_yield_report(str(report))["status"] == "match"


# --------------------------------------------------------------------------- #
# --check: intact, gzip-transparent, read-only, no native extension
# --------------------------------------------------------------------------- #


def test_check_intact_report_matches(tmp_path, capsys):
    samples, limits = _inputs(tmp_path)
    report = _commit(tmp_path / "yield.json", samples, limits)
    code, result = _check_json(capsys, report)
    assert code == 0
    assert (result["schema_version"], result["mode"], result["status"]) == (
        1,
        "check",
        "match",
    )
    assert result["report"] == report
    assert [c["field"] for c in result["checks"]] == [
        "samples_sha256",
        "limits_sha256",
    ]
    assert all(c["match"] for c in result["checks"])
    assert all(c["expected"] == c["actual"] for c in result["checks"])


def test_check_of_a_report_with_no_limits_has_no_limits_row(tmp_path, capsys):
    """Also a `klt yield-campaign` report: `limits` is `null` there."""
    samples, _ = _inputs(tmp_path, with_limits=False)
    report = _commit(tmp_path / "yield.json", samples, None)
    code, result = _check_json(capsys, report)
    assert code == 0
    assert [c["field"] for c in result["checks"]] == ["samples_sha256"]


def test_check_reads_a_gzipped_report(tmp_path, capsys):
    samples, limits = _inputs(tmp_path)
    report = _commit(tmp_path / "yield.json", samples, limits)
    gzipped = tmp_path / "yield.json.gz"
    gzipped.write_bytes(gzip.compress(Path(report).read_bytes()))
    os.remove(report)
    assert _check_json(capsys, str(gzipped))[0] == 0


def test_check_runs_without_the_native_extension(tmp_path, capsys, monkeypatch):
    samples, limits = _inputs(tmp_path)
    report = _commit(tmp_path / "yield.json", samples, limits)
    monkeypatch.setitem(sys.modules, "klt_yield_native", None)
    monkeypatch.setattr(
        yield_analysis,
        "_load_native",
        lambda: pytest.fail("--check loaded the statistics core"),
    )
    assert _check_json(capsys, report)[0] == 0


def test_check_writes_nothing(tmp_path, capsys, monkeypatch):
    samples, limits = _inputs(tmp_path)
    _commit(tmp_path / "yield.json", samples, limits)
    before = {p.name: p.stat().st_mtime_ns for p in tmp_path.iterdir()}
    monkeypatch.chdir(tmp_path)
    assert _check_json(capsys, "yield.json")[0] == 0
    assert {p.name: p.stat().st_mtime_ns for p in tmp_path.iterdir()} == before


def test_campaign_report_covers_its_sample_set_not_the_campaign_spec(tmp_path, capsys):
    """The documented limit: a campaign report's `samples` is the generated
    sample-set file; the spec that launched the campaign is not re-hashed."""
    samples, _ = _inputs(tmp_path, with_limits=False)
    spec = tmp_path / "spec.json"
    spec.write_text('{"netlist": "tb.spice"}')
    report = _commit(tmp_path / "yield.json", samples, None)
    _rewrite(report, campaign={"spec": str(spec)})
    spec.write_text('{"netlist": "other.spice"}')
    assert _check_json(capsys, report)[0] == 0


# --------------------------------------------------------------------------- #
# --check: drifted -- an edited, missing or unrecorded input, named
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("edited", ["samples", "limits"])
def test_edited_input_drifts_naming_the_file(tmp_path, capsys, edited):
    samples, limits = _inputs(tmp_path)
    report = _commit(tmp_path / "yield.json", samples, limits)
    target = samples if edited == "samples" else limits
    # Same statistics, different bytes: an edit no reported number shows.
    target.write_text(target.read_text() + "\n")

    code, result = _check_json(capsys, report)
    assert code == 3
    assert result["status"] == "drifted"
    failed = _failed(result)
    assert failed["field"] == f"{edited}_sha256"
    assert failed["expected"] == _digest(
        json.dumps(_SAMPLES if edited == "samples" else _LIMITS).encode()
    )
    assert failed["actual"] == _digest(target.read_bytes())

    assert main(["yield", "--check", report]) == 3
    out = capsys.readouterr().out
    assert f"[DRIFTED] {edited}_sha256" in out
    assert str(target) in out


@pytest.mark.parametrize("missing", ["samples", "limits"])
def test_missing_input_drifts_naming_the_file(tmp_path, capsys, missing):
    samples, limits = _inputs(tmp_path)
    report = _commit(tmp_path / "yield.json", samples, limits)
    target = samples if missing == "samples" else limits
    os.remove(target)

    code, result = _check_json(capsys, report)
    assert code == 3
    failed = _failed(result)
    assert failed["field"] == f"{missing}_sha256"
    assert failed["actual"] is None
    assert failed["input_not_found"]["path"] == str(target)
    assert main(["yield", "--check", report]) == 3
    assert f"input not found: {target}" in capsys.readouterr().out


def test_unreadable_input_is_drift_not_a_traceback(tmp_path, capsys, monkeypatch):
    from klayout_tools import yield_report_check

    samples, limits = _inputs(tmp_path)
    report = _commit(tmp_path / "yield.json", samples, limits)
    readable = yield_report_check.content_hash

    def denied(path):
        if path == str(samples):
            raise PermissionError(13, "Permission denied", path)
        return readable(path)

    monkeypatch.setattr(yield_report_check, "content_hash", denied)
    code, result = _check_json(capsys, report)
    assert code == 3
    failed = _failed(result)
    assert failed["field"] == "samples_sha256"
    assert failed["actual"] is None
    assert "Permission denied" in failed["error"]
    assert str(samples) in failed["error"]


def test_legacy_report_is_a_non_match_that_says_so(tmp_path, capsys):
    """Every report written before the digests existed: nothing recorded, so
    nothing was compared -- `drifted`, never an assumed `match`."""
    samples, limits = _inputs(tmp_path)
    report = _commit(tmp_path / "yield.json", samples, limits, recorded=())

    code, result = _check_json(capsys, report)
    assert code == 3
    assert result["status"] == "drifted"
    assert [c["field"] for c in result["checks"]] == [
        "samples_sha256",
        "limits_sha256",
    ]
    for check in result["checks"]:
        assert check["expected"] is None
        assert check["match"] is False
        assert check["status"] == "not_recorded"
        assert f"records no {check['field']}" in check["error"]
    assert "re-run" in result["note"]

    assert main(["yield", "--check", report]) == 3
    out = capsys.readouterr().out
    assert "[NOT RECORDED] samples_sha256" in out
    assert "status: drifted" in out
    assert "note:" in out


def test_limits_path_with_no_recorded_limits_digest_is_a_non_match(tmp_path, capsys):
    samples, limits = _inputs(tmp_path)
    report = _commit(
        tmp_path / "yield.json", samples, limits, recorded=("samples_sha256",)
    )
    code, result = _check_json(capsys, report)
    assert code == 3
    assert [c["match"] for c in result["checks"]] == [True, False]
    assert result["checks"][1]["status"] == "not_recorded"


def test_limits_digest_with_no_limits_path_is_a_non_match(tmp_path, capsys):
    """`limits: null` with no limits digest is a valid report; a digest over
    nothing names an input the check cannot locate."""
    samples, limits = _inputs(tmp_path)
    report = _commit(tmp_path / "yield.json", samples, limits)
    _rewrite(report, limits=None)
    code, result = _check_json(capsys, report)
    assert code == 3
    failed = _failed(result)
    assert failed["field"] == "limits_sha256"
    assert "no limits path" in failed["error"]


def test_report_naming_no_samples_never_matches(tmp_path, capsys):
    report = tmp_path / "not-a-yield-report.json"
    report.write_text(json.dumps({"schema_version": 1, "violations": []}))
    code, result = _check_json(capsys, str(report))
    assert code == 3
    (check,) = result["checks"]
    assert check["field"] == "samples_sha256"
    assert "records no samples path" in check["error"]


def test_a_recorded_path_that_resolves_nowhere_is_a_non_match(tmp_path, capsys):
    """A ``{path, scope}`` echo a report may carry in place of a plain path
    is resolved as ``klt drc --check`` resolves one; a scope that names no
    path locates nothing to hash."""
    samples, _ = _inputs(tmp_path, with_limits=False)
    report = _commit(tmp_path / "yield.json", samples, None)
    _rewrite(report, samples={"path": None, "scope": "external"})
    code, result = _check_json(capsys, report)
    assert code == 3
    (check,) = result["checks"]
    assert check["actual"] is None
    assert "resolves to no file here" in check["error"]


def test_relative_recorded_paths_anchor_to_the_working_directory(
    tmp_path, capsys, monkeypatch
):
    """As `klt drc --check` resolves them: a relative echo is looked for from
    the current directory, not beside the report, and the miss says where the
    file actually is."""
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    samples, limits = _inputs(evidence)
    report = _commit(evidence / "yield.json", samples, limits)
    _rewrite(report, samples="samples.json", limits="limits.json")

    monkeypatch.chdir(tmp_path)
    code, result = _check_json(capsys, report)
    assert code == 3
    (failed,) = [c for c in result["checks"] if c["field"] == "samples_sha256"]
    assert failed["match"] is False
    found = failed["input_not_found"]["found_relative_to_report"]
    assert found == str(samples)

    monkeypatch.chdir(evidence)
    assert _check_json(capsys, "yield.json")[0] == 0


def test_unreadable_report_is_an_error_not_a_verdict(tmp_path, capsys):
    with pytest.raises(YieldError):
        check_yield_report(str(tmp_path / "nope.json"))
    assert main(["yield", "--check", str(tmp_path / "nope.json")]) == 1
    assert "file not found" in capsys.readouterr().err

    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert main(["yield", "--check", str(bad), "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "yield"
    assert str(bad) in error["message"]


# --------------------------------------------------------------------------- #
# Usage
# --------------------------------------------------------------------------- #


def test_neither_samples_nor_check_is_a_usage_error(capsys):
    assert main(["yield", "--format", "json"]) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "yield"
    assert "--check" in error["message"]


@pytest.mark.parametrize(
    "argv",
    [
        ["samples.json", "--check", "report.json"],
        ["--check", "report.json", "samples.json"],
    ],
)
def test_check_cannot_be_combined_with_the_samples_argument(capsys, argv):
    with pytest.raises(SystemExit) as exc:
        main(["yield", *argv])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "flag",
    [
        "--limits limits.json",
        "--confidence 0.9",
        "--target-ci-halfwidth 0.02",
        "--min-samples 5",
        "--measurement vref",
    ],
)
def test_check_cannot_be_combined_with_an_analysis_flag(tmp_path, capsys, flag):
    samples, _ = _inputs(tmp_path, with_limits=False)
    report = _commit(tmp_path / "yield.json", samples, None)
    argv = ["yield", "--check", report, *shlex.split(flag), "--format", "json"]
    assert main(argv) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert flag.split()[0] in error["message"]
